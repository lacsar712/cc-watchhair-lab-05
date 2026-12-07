# -*- coding: utf-8 -*-
"""复测链并发双请求脚本。

起两个线程同时打同一条已封/活链的复测写口，验证：
  - 只一路进正式（另一路按“已封”拒绝）
  - 正式条数只 +1
  - 链封档联查双写对账 ok

用法：
    PYTHONPATH=backend WATCHHAIR_DATA=/tmp/whrace python scripts/wh_chain_race_probe.py
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import threading

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "backend"))

BAL = "BAL-PROBE"
ROUNDS = 5


def _one_round(data_dir: str, idx: int) -> bool:
    os.environ["WATCHHAIR_DATA"] = data_dir
    for name in list(sys.modules):
        if name in {"db", "auth", "seed", "session_util", "http_core"} or name.startswith("services"):
            sys.modules.pop(name, None)
    from seed import seed_data

    seed_data()
    from services import positions_svc as pos

    first = pos.create_item(
        {"pos_no": f"P{idx}", "bal_no": BAL, "pos_delta": 1.0, "status": "未稳"},
        "dispatcher",
    )
    barrier = threading.Barrier(2, timeout=10)
    results: list[tuple[str, object]] = []
    lock = threading.Lock()

    def worker(n: int):
        try:
            barrier.wait()
            out = pos.create_retest(
                {
                    "pos_no": f"P{idx}-R{n}",
                    "bal_no": BAL,
                    "pos_delta": 0.5 + n,
                    "prev_chain": first["chain_no"],
                },
                "dispatcher",
            )
            with lock:
                results.append(("ok", out["chain_no"]))
        except Exception as exc:  # noqa: BLE001
            with lock:
                results.append(("err", str(exc)))

    threads = [threading.Thread(target=worker, args=(i,)) for i in (1, 2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=20)

    ok = [r for r in results if r[0] == "ok"]
    err = [r for r in results if r[0] == "err"]
    rec = pos.reconcile(BAL)
    chains = pos.list_chains(BAL)
    passed = (
        len(ok) == 1
        and len(err) == 1
        and "已封" in str(err[0][1])
        and rec["ok"]
        and rec["sealed"] == 1
        and rec["live"] == 1
        and rec["formal_rows"] == 2
        and len(chains) == 2
    )
    print(f"round {idx}: ok={len(ok)} err={len(err)} rec={rec} -> {'PASS' if passed else 'FAIL'}")
    return passed


def main() -> int:
    fails = 0
    for i in range(1, ROUNDS + 1):
        d = tempfile.mkdtemp(prefix="whrace-")
        try:
            if not _one_round(d, i):
                fails += 1
        finally:
            shutil.rmtree(d, ignore_errors=True)
    print(f"{ROUNDS - fails}/{ROUNDS} rounds passed")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
