# -*- coding: utf-8 -*-
"""位差复测链 · 乙案（意图账册物化包；升正才进正式，温补只读已封链）挂红用例。

复现口径：当前实现没有意图账册、没有链封档，直接 insert 正式行；
温补也没有“已封链集合”概念，未封链复测会被当成可温补 —— 以下断言先红。
"""
import pytest


BAL = "BAL-BETA"
POS = "POS-BETA"


def _new_pos(svc, bal=BAL, pos=POS, delta=1.0):
    return svc.positions.create_item(
        {"pos_no": pos, "bal_no": bal, "pos_delta": delta, "status": "未稳", "note": "beta"},
        "dispatcher",
    )


def test_intent_pack_leaves_formal_untouched(svc):
    first = _new_pos(svc)
    before_total = svc.positions.summarize()["total"]
    before_chains = list(svc.positions.list_chains())

    intent = svc.positions.create_retest_intent(
        {
            "pos_no": "POS-BETA-2",
            "bal_no": BAL,
            "pos_delta": 0.5,
            "prev_chain": first["chain_no"],
            "note": "intent",
        },
        "dispatcher",
    )
    assert intent["outcome"] == "意图"
    assert intent["state"] == "待升正"
    assert intent["prev_chain"] == first["chain_no"]

    # 正式零改：条数、链、正式行都不动；前次链仍活
    assert svc.positions.summarize()["total"] == before_total
    assert [(c["chain_no"], c["state"], c["sealed_at"]) for c in svc.positions.list_chains()] == [
        (c["chain_no"], c["state"], c["sealed_at"]) for c in before_chains
    ]
    assert not [r for r in svc.positions.list_items(500) if r.get("pos_no") == "POS-BETA-2"]
    assert svc.positions.reconcile()["ok"] is True
    # 等时页仍认为该机芯可复测
    assert svc.isochrons.retest_state(BAL)["retestable"] is True


def test_unsealed_retest_intent_is_not_temp_comp_ready(svc):
    """失败测乙：temps 不得把未封链复测刷成可温补。"""
    first = _new_pos(svc)
    svc.positions.create_retest_intent(
        {"pos_no": "POS-BETA-2", "bal_no": BAL, "pos_delta": 0.5, "prev_chain": first["chain_no"]},
        "dispatcher",
    )

    assert svc.temps.sealed_chain_set() == []
    assert svc.temps.list_pending() == []
    assert svc.temps.summary_lamp()["lamp"] == "red"
    # 未封链不能作为温补读链来源
    with pytest.raises(ValueError, match="未封"):
        svc.temps.create_item(
            {
                "temp_no": "TEMP-BETA-OPEN",
                "bal_no": BAL,
                "comp_ppm": 1.0,
                "chain_no": first["chain_no"],
                "status": "未齐",
            },
            "dispatcher",
        )


def test_promotion_seals_prev_and_feeds_temp_from_sealed_set(svc):
    first = _new_pos(svc)
    before_total = svc.positions.summarize()["total"]
    intent = svc.positions.create_retest_intent(
        {"pos_no": "POS-BETA-2", "bal_no": BAL, "pos_delta": 0.5, "prev_chain": first["chain_no"]},
        "dispatcher",
    )

    promoted = svc.positions.promote_retest_intent(intent["id"], "dispatcher")
    assert promoted["chain_no"] and promoted["chain_no"] != first["chain_no"]
    assert svc.positions.summarize()["total"] == before_total + 1

    chains = {c["chain_no"]: c for c in svc.positions.list_chains()}
    assert chains[first["chain_no"]]["state"] == "已封"
    assert chains[first["chain_no"]]["sealed_at"]
    assert chains[promoted["chain_no"]]["state"] == "活链"
    # 活链（前次链）沉入只读归档层
    archived = {c["chain_no"]: c for c in svc.positions.archived_chains()}
    assert first["chain_no"] in archived and archived[first["chain_no"]]["read_only"] is True

    # 升正后温补改读已封链集合
    assert svc.temps.sealed_chain_set() == [first["chain_no"]]
    pending = svc.temps.list_pending()
    assert pending and pending[0]["chain_no"] == first["chain_no"]
    assert svc.temps.summary_lamp()["lamp"] == "green"
    # 已封链可用于温补
    temp = svc.temps.create_item(
        {
            "temp_no": "TEMP-BETA-1",
            "bal_no": BAL,
            "comp_ppm": 1.5,
            "chain_no": first["chain_no"],
            "status": "未齐",
        },
        "dispatcher",
    )
    assert temp["chain_no"] == first["chain_no"]

    assert svc.positions.reconcile()["ok"] is True
    # 升正后同机芯不再显示“可复测”
    assert svc.isochrons.retest_state(BAL)["retestable"] is False

    # 已封前次链不能再被复测
    with pytest.raises(ValueError, match="已封"):
        svc.positions.create_retest(
            {"pos_no": "POS-BETA-3", "bal_no": BAL, "pos_delta": 0.2, "prev_chain": first["chain_no"]},
            "dispatcher",
        )


def test_promotion_seal_failure_keeps_formal_zero_delta(svc, monkeypatch):
    first = _new_pos(svc)
    before_total = svc.positions.summarize()["total"]
    before_chains = list(svc.positions.list_chains())
    intent = svc.positions.create_retest_intent(
        {"pos_no": "POS-BETA-2", "bal_no": BAL, "pos_delta": 0.5, "prev_chain": first["chain_no"]},
        "dispatcher",
    )

    monkeypatch.setattr(svc.positions, "_seal_chain_in_tx", lambda *a, **k: None)
    with pytest.raises(ValueError, match="前次链未封"):
        svc.positions.promote_retest_intent(intent["id"], "dispatcher")

    # 禁止“前次可写却新链已进正式”：升正失败整笔回滚
    assert svc.positions.summarize()["total"] == before_total
    chains = svc.positions.list_chains()
    assert len(chains) == len(before_chains)
    assert chains[0]["state"] == "活链" and not chains[0]["sealed_at"]
    # 温补仍红，且未把未封链刷成待办
    assert svc.temps.sealed_chain_set() == []
    assert svc.temps.list_pending() == []
    assert svc.temps.summary_lamp()["lamp"] == "red"
    assert svc.positions.reconcile()["ok"] is True
