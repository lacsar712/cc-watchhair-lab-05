# -*- coding: utf-8 -*-
"""位差复测链 · 争用用例：同机芯双复测并发，只许一路进正式。

夹具“抢写”已绑定：两线程同时打 create_retest，必须一路成功、一路按已封拒，
且正式只 +1、链封档联查对账一致。
"""
from __future__ import annotations

import threading

import pytest


BAL = "BAL-RACE"
POS = "POS-RACE"


def test_concurrent_double_retest_only_one_path_wins(svc):
    first = svc.positions.create_item(
        {"pos_no": POS, "bal_no": BAL, "pos_delta": 1.0, "status": "未稳"},
        "dispatcher",
    )
    before_total = svc.positions.summarize()["total"]

    barrier = threading.Barrier(2, timeout=10)
    results: list[object] = []
    lock = threading.Lock()

    def worker(idx: int):
        payload = {
            "pos_no": f"POS-RACE-{idx}",
            "bal_no": BAL,
            "pos_delta": 0.4 + idx,
            "prev_chain": first["chain_no"],
        }
        try:
            barrier.wait()
            out = svc.positions.create_retest(payload, "dispatcher")
            with lock:
                results.append(("ok", out))
        except Exception as exc:  # noqa: BLE001 - 需要捕获线程内 ValueError
            with lock:
                results.append(("err", str(exc)))

    threads = [threading.Thread(target=worker, args=(i,)) for i in (1, 2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=20)

    assert len(results) == 2
    ok = [r for r in results if r[0] == "ok"]
    err = [r for r in results if r[0] == "err"]
    # 收口四：同机芯双复测只一路
    assert len(ok) == 1, f"应只允许一路复测成功，实际 {results!r}"
    assert len(err) == 1, f"另一路应按已封拒绝，实际 {results!r}"
    assert "已封" in err[0][1]

    assert svc.positions.summarize()["total"] == before_total + 1

    chains = {c["chain_no"]: c for c in svc.positions.list_chains(BAL)}
    assert len(chains) == 2
    assert chains[first["chain_no"]]["state"] == "已封"
    assert chains[first["chain_no"]]["sealed_at"]
    winner_chain = ok[0][1]["chain_no"]
    assert chains[winner_chain]["state"] == "活链"

    # 链封档联查双写对账
    rec = svc.positions.reconcile(BAL)
    assert rec["ok"] is True
    assert rec["sealed"] == 1
    assert rec["live"] == 1
    assert rec["formal_rows"] == 2
    # 争用后温补读链集合只含已封链，灯可绿
    assert svc.temps.sealed_chain_set() == [first["chain_no"]]
    assert svc.temps.summary_lamp()["lamp"] == "green"


def test_concurrent_needs_snapshot_serialization(svc):
    """夹具自检：并发线程下链号不得重复、封档不得双写。"""
    first = svc.positions.create_item(
        {"pos_no": POS, "bal_no": BAL, "pos_delta": 1.0, "status": "未稳"},
        "dispatcher",
    )

    barrier = threading.Barrier(2, timeout=10)
    chains: list[str] = []
    lock = threading.Lock()

    def worker(idx: int):
        try:
            barrier.wait()
            out = svc.positions.create_retest(
                {"pos_no": f"POS-RACE-S{idx}", "bal_no": BAL, "pos_delta": 0.3, "prev_chain": first["chain_no"]},
                "dispatcher",
            )
            with lock:
                chains.append(out["chain_no"])
        except ValueError:
            pass

    threads = [threading.Thread(target=worker, args=(i,)) for i in (1, 2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=20)

    assert len(chains) == 1
    assert len(set(chains)) == len(chains)
    sealed = [c for c in svc.positions.list_chains() if c["state"] == "已封"]
    assert len(sealed) == 1
    assert svc.positions.reconcile()["ok"] is True
