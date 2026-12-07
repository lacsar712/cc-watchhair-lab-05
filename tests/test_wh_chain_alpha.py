# -*- coding: utf-8 -*-
"""位差复测链 · 甲案（同事务写新链 + 封前次；封不上则整笔回滚）挂红用例。

复现口径：当前实现只 insert position_test 行，不存在链与封档，
新链出现时前次链仍可写、温补可读未封链 —— 以下断言全部先红。
"""
import pytest


BAL = "BAL-ALPHA"
POS = "POS-ALPHA"


def _new_pos(svc, bal=BAL, pos=POS, delta=1.0):
    return svc.positions.create_item(
        {"pos_no": pos, "bal_no": bal, "pos_delta": delta, "status": "未稳", "note": "alpha"},
        "dispatcher",
    )


def _retest(svc, first, pos="POS-ALPHA-2", delta=0.5, prev_chain=None):
    return svc.positions.create_retest(
        {
            "pos_no": pos,
            "bal_no": first["bal_no"],
            "pos_delta": delta,
            "prev_chain": prev_chain or first["chain_no"],
        },
        "dispatcher",
    )


def test_retest_same_transaction_seals_previous_and_opens_new_chain(svc):
    first = _new_pos(svc)
    assert first.get("chain_no"), "首次位差写入应产生链号"
    before_total = svc.positions.summarize()["total"]

    new = _retest(svc, first)
    assert new.get("chain_no") and new["chain_no"] != first["chain_no"]

    chains = {c["chain_no"]: c for c in svc.positions.list_chains()}
    assert chains[first["chain_no"]]["state"] == "已封"
    assert chains[first["chain_no"]]["sealed_at"]
    assert chains[new["chain_no"]]["state"] == "活链"
    # 新链同事务落地：正式行 +1，而不是只插行不封档
    assert svc.positions.summarize()["total"] == before_total + 1
    assert svc.positions.reconcile()["ok"] is True


def test_sealed_previous_chain_is_read_only(svc):
    first = _new_pos(svc)
    old = svc.positions.get_item(first["id"])
    _retest(svc, first)

    with pytest.raises(ValueError, match="已封"):
        svc.positions.update_status(first["id"], "失败", "dispatcher")
    # 前次链封档后既不能改状态，也不能再被当成“可复测”二次开链
    now_row = svc.positions.get_item(first["id"])
    assert now_row["status"] == old["status"]
    assert now_row["updated_at"] == old["updated_at"]

    with pytest.raises(ValueError, match="已封"):
        _retest(svc, first, pos="POS-ALPHA-3")


def test_seal_failure_rolls_back_entire_retest(svc, monkeypatch):
    first = _new_pos(svc)
    before_total = svc.positions.summarize()["total"]
    before_chains = list(svc.positions.list_chains())

    # 模拟“只插新链、封档没生效”的半修
    monkeypatch.setattr(svc.positions, "_seal_chain_in_tx", lambda *a, **k: None)

    with pytest.raises(ValueError, match="前次链未封"):
        _retest(svc, first)

    # 收口一：复测条数不增
    assert svc.positions.summarize()["total"] == before_total
    # 收口三：前次链仍未封（不允许假封）
    chains = svc.positions.list_chains()
    assert len(chains) == len(before_chains)
    assert chains[0]["state"] == "活链"
    assert not chains[0]["sealed_at"]
    assert svc.positions.reconcile()["ok"] is True
    # 温补读链空，灯仍红
    assert svc.temps.sealed_chain_set() == []
    assert svc.temps.list_pending() == []
    assert svc.temps.summary_lamp()["lamp"] == "red"
    # 等时统计仍见可复测
    assert svc.isochrons.retest_state(BAL)["retestable"] is True


def test_retest_without_prev_chain_resolves_live_chain(svc):
    """prev_chain 缺省时按本机芯活链解析（仅一条活链）。"""
    first = _new_pos(svc)
    new = svc.positions.create_retest(
        {"pos_no": "POS-ALPHA-N", "bal_no": BAL, "pos_delta": 0.7},
        "dispatcher",
    )
    assert new["chain_no"] != first["chain_no"]
    chains = {c["chain_no"]: c for c in svc.positions.list_chains(BAL)}
    assert chains[first["chain_no"]]["state"] == "已封"
    assert chains[new["chain_no"]]["state"] == "活链"


def test_rejection_reason_surfaces_in_position_detail(svc):
    first = _new_pos(svc)
    _retest(svc, first)
    rows_before = [r for r in svc.positions.list_items(500) if r.get("bal_no") == BAL]

    # 收口四：同机芯对同一条已封链再次复测，只允许一路
    with pytest.raises(ValueError, match="已封"):
        _retest(svc, first, pos="POS-ALPHA-3")

    rows_after = [r for r in svc.positions.list_items(500) if r.get("bal_no") == BAL]
    assert len(rows_after) == len(rows_before), "被拒复测不得新增正式行"

    # 收口二：拒因落在位差详情（链详情里可读）
    detail = svc.positions.chain_detail(first["chain_no"])
    logs = detail.get("retest_log") or []
    assert logs, "被拒复测应沉淀到复测账册"
    assert logs[-1]["outcome"] == "拒绝"
    assert "已封" in logs[-1]["reason"]
    # 同一拒因也能在位差行详情上读到（下游同拒）
    assert detail["chain"]["state"] == "已封"
