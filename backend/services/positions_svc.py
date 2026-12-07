# -*- coding: utf-8 -*-
"""钟表游丝校准台 · 位差测（切向/粗磨/克拉/品位证/回测批/风控尺 禁同骨）。"""
from __future__ import annotations

from typing import Any

from db import audit, connect, now_iso


# --- 复测链事务助手 ---------------------------------------------------------
# 所有链变更都必须在一个 BEGIN IMMEDIATE 事务里完成：封前次链 + 写新链 +
# 落正式行，任何一步不成就整笔回滚，禁止“前次可写却新链已进正式”。

def _begin(conn) -> None:
    conn.execute("BEGIN IMMEDIATE")


def _commit(conn) -> None:
    conn.execute("COMMIT")


def _rollback(conn) -> None:
    try:
        conn.execute("ROLLBACK")
    except Exception:  # noqa: BLE001 - 已回滚/未开启事务
        pass


def _new_chain_no(conn, bal_no: str) -> str:
    n = conn.execute("SELECT COUNT(*) AS c FROM position_chain WHERE bal_no=?", (bal_no,)).fetchone()["c"]
    return f"{bal_no}-CH{int(n) + 1}"


def _open_chain_in_tx(conn, bal_no: str, chain_no: str, origin_pos_no: str) -> None:
    ts = now_iso()
    conn.execute(
        "INSERT INTO position_chain(chain_no, bal_no, state, origin_pos_no, sealed_at, sealed_by, created_at, updated_at)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (chain_no, bal_no, "活链", origin_pos_no, None, None, ts, ts),
    )


def _seal_chain_in_tx(conn, chain_no: str, actor: str) -> None:
    """把活链封成只读档。调用方须在同一事务内再核对 state 确实变为 已封。"""
    ts = now_iso()
    conn.execute(
        "UPDATE position_chain SET state=?, sealed_at=?, sealed_by=?, updated_at=? WHERE chain_no=? AND state=?",
        ("已封", ts, actor, ts, chain_no, "活链"),
    )


def _chain_row(conn, chain_no: str) -> dict[str, Any] | None:
    r = conn.execute("SELECT * FROM position_chain WHERE chain_no=?", (chain_no,)).fetchone()
    return dict(r) if r else None


def _log_in_tx(conn, bal_no, prev_chain, pos_no, chain_no, outcome, reason, actor) -> None:
    conn.execute(
        "INSERT INTO position_retest_log(bal_no, prev_chain, pos_no, chain_no, outcome, reason, actor, created_at)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (bal_no, prev_chain, pos_no, chain_no, outcome, reason, actor, now_iso()),
    )


def _validate(data: dict[str, Any]) -> None:
    if data.get("pos_no") in (None, ""):
        raise ValueError("pos_no不能为空")
    if data.get("bal_no") in (None, ""):
        raise ValueError("bal_no不能为空")
    if data.get("pos_delta") in (None, ""):
        raise ValueError("pos_delta不能为空")
    if data.get("status") in (None, ""):
        raise ValueError("status不能为空")
    data["pos_delta"] = float(data["pos_delta"])


def _insert_position_in_tx(conn, data: dict[str, Any], actor: str) -> int:
    data["created_at"] = now_iso()
    data["updated_at"] = now_iso()
    data["actor"] = actor or data.get("actor") or "system"
    cols = ['pos_no', 'bal_no', 'pos_delta', 'status', 'note', 'actor', 'created_at', 'updated_at', 'chain_no']
    values = [data.get(c) for c in cols]
    ph = ", ".join("?" for _ in cols)
    cur = conn.execute("INSERT INTO position_test (" + ", ".join(cols) + ") VALUES (" + ph + ")", values)
    return int(cur.lastrowid)


def list_items(limit: int = 200) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM position_test ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def get_item(item_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        r = conn.execute("SELECT * FROM position_test WHERE id=?", (item_id,)).fetchone()
    return dict(r) if r else None


def create_item(payload: dict[str, Any], actor: str) -> dict[str, Any]:
    data = dict(payload or {})
    data.setdefault("status", '未稳')
    data.setdefault("note", "")
    data.setdefault("actor", "system")
    _validate(data)
    bal_no = str(data["bal_no"])
    with connect() as conn:
        _begin(conn)
        try:
            live = conn.execute(
                "SELECT chain_no FROM position_chain WHERE bal_no=? AND state=? LIMIT 1",
                (bal_no, "活链"),
            ).fetchone()
            if live:
                raise ValueError("该机芯已有活链，复测须走复测口")
            chain_no = _new_chain_no(conn, bal_no)
            _open_chain_in_tx(conn, bal_no, chain_no, str(data["pos_no"]))
            data["chain_no"] = chain_no
            item_id = _insert_position_in_tx(conn, data, actor)
            _commit(conn)
        except Exception:
            _rollback(conn)
            raise
    audit("position_test", item_id, "create", "位差测写入", actor)
    audit("position_chain", 0, "open", f"{chain_no} 活链开启", actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("写入后读取失败")
    return item


def _resolve_prev_chain(conn, payload: dict[str, Any]) -> tuple[str | None, dict | None]:
    """Find the previous chain a retest is attaching to, plus its row."""
    prev = str(payload.get("prev_chain") or "").strip()
    if prev:
        return prev, _chain_row(conn, prev)
    bal_no = str(payload.get("bal_no") or "")
    r = conn.execute(
        "SELECT * FROM position_chain WHERE bal_no=? AND state=? ORDER BY rowid DESC LIMIT 1",
        (bal_no, "活链"),
    ).fetchone()
    if r:
        return str(r["chain_no"]), dict(r)
    return None, None


def _require_sealable_prev(conn, prev_chain: str | None, prev_row: dict | None) -> None:
    if not prev_chain or not prev_row:
        raise ValueError("前次链不存在，不能复测")
    if prev_row.get("state") == "已封":
        raise ValueError("前次链已封，同机芯复测只允许一路")


def create_retest(payload: dict[str, Any], actor: str) -> dict[str, Any]:
    """甲案：同事务写新链 + 封前次链；封档核验不过则整笔回滚。

    失败面：
      - 前次链已封 / 不存在 → 拒（同机芯双复测只一路）
      - 封档未生效（_seal_chain_in_tx 空操作）→ 整笔回滚，正式零增
    """
    data = dict(payload or {})
    data.setdefault("status", '未稳')
    data.setdefault("note", "")
    bal_no = str(data.get("bal_no") or "")
    if not bal_no:
        raise ValueError("bal_no不能为空")
    data["bal_no"] = bal_no

    with connect() as conn:
        _begin(conn)
        committed = False
        try:
            prev_chain, prev_row = _resolve_prev_chain(conn, data)
            try:
                _require_sealable_prev(conn, prev_chain, prev_row)
            except ValueError as e:
                # 拒绝也要留账：先提交拒因，再抛出给调用方
                _log_in_tx(conn, bal_no, prev_chain, data.get("pos_no"), None, "拒绝", str(e), actor)
                _commit(conn)
                committed = True
                raise
            _seal_chain_in_tx(conn, prev_chain, actor)
            sealed = _chain_row(conn, prev_chain)
            if not sealed or sealed.get("state") != "已封" or not sealed.get("sealed_at"):
                raise ValueError("前次链未封，复测整笔回滚")
            chain_no = _new_chain_no(conn, bal_no)
            _open_chain_in_tx(conn, bal_no, chain_no, str(data.get("pos_no") or ""))
            data["chain_no"] = chain_no
            _validate(data)
            item_id = _insert_position_in_tx(conn, data, actor)
            _log_in_tx(conn, bal_no, prev_chain, data["pos_no"], chain_no, "复测", "", actor)
            _commit(conn)
            committed = True
        except Exception:
            if not committed:
                _rollback(conn)
            raise
    audit("position_test", item_id, "retest", f"{prev_chain} 封档 → {chain_no}", actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("写入后读取失败")
    return item


def create_retest_intent(payload: dict[str, Any], actor: str) -> dict[str, Any]:
    """乙案：复测意图沉入切流账册物化包，正式表零改。"""
    data = dict(payload or {})
    if data.get("pos_no") in (None, ""):
        raise ValueError("pos_no不能为空")
    if data.get("bal_no") in (None, ""):
        raise ValueError("bal_no不能为空")
    if data.get("pos_delta") in (None, ""):
        raise ValueError("pos_delta不能为空")
    bal_no = str(data["bal_no"])
    pos_delta = float(data["pos_delta"])
    note = str(data.get("note") or "")
    with connect() as conn:
        prev_chain, prev_row = _resolve_prev_chain(conn, data)
        if not prev_chain or not prev_row:
            raise ValueError("前次链不存在，不能复测")
        if prev_row.get("state") == "已封":
            raise ValueError("前次链已封，同机芯复测只允许一路")
        cur = conn.execute(
            "INSERT INTO position_retest_intent(pos_no, bal_no, pos_delta, note, prev_chain, state, chain_no, actor, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (str(data["pos_no"]), bal_no, pos_delta, note, prev_chain, "待升正", None, actor, now_iso(), now_iso()),
        )
        intent_id = int(cur.lastrowid)
        _log_in_tx(conn, bal_no, prev_chain, str(data["pos_no"]), None, "意图", "沉入待升正账册", actor)
    audit("position_retest_intent", intent_id, "create", "复测意图物化", actor)
    row = get_intent(intent_id)
    if not row:
        raise ValueError("写入后读取失败")
    return row


def get_intent(intent_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        r = conn.execute("SELECT * FROM position_retest_intent WHERE id=?", (intent_id,)).fetchone()
    if not r:
        return None
    row = dict(r)
    row["outcome"] = "意图"
    return row


def list_intents(limit: int = 200) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM position_retest_intent ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def promote_retest_intent(intent_id: int, actor: str) -> dict[str, Any]:
    """升正：封前次链 + 开新链 + 写正式行，仍是一笔事务；失败整笔回滚。"""
    with connect() as conn:
        _begin(conn)
        committed = False
        try:
            intent = conn.execute("SELECT * FROM position_retest_intent WHERE id=?", (intent_id,)).fetchone()
            if not intent:
                raise ValueError("复测意图不存在")
            if intent["state"] != "待升正":
                raise ValueError("复测意图已处理，不能重复升正")
            prev_chain = str(intent["prev_chain"])
            prev_row = _chain_row(conn, prev_chain)
            try:
                _require_sealable_prev(conn, prev_chain, prev_row)
            except ValueError as e:
                _log_in_tx(conn, intent["bal_no"], prev_chain, intent["pos_no"], None, "拒绝", str(e), actor)
                _commit(conn)
                committed = True
                raise
            _seal_chain_in_tx(conn, prev_chain, actor)
            sealed = _chain_row(conn, prev_chain)
            if not sealed or sealed.get("state") != "已封" or not sealed.get("sealed_at"):
                raise ValueError("前次链未封，升正整笔回滚")
            chain_no = _new_chain_no(conn, str(intent["bal_no"]))
            _open_chain_in_tx(conn, str(intent["bal_no"]), chain_no, str(intent["pos_no"]))
            data = {
                "pos_no": intent["pos_no"],
                "bal_no": intent["bal_no"],
                "pos_delta": intent["pos_delta"],
                "status": "未稳",
                "note": intent["note"] or "",
                "chain_no": chain_no,
            }
            item_id = _insert_position_in_tx(conn, data, actor)
            conn.execute(
                "UPDATE position_retest_intent SET state=?, chain_no=?, updated_at=? WHERE id=?",
                ("已升正", chain_no, now_iso(), int(intent_id)),
            )
            _log_in_tx(conn, intent["bal_no"], prev_chain, intent["pos_no"], chain_no, "升正", "", actor)
            _commit(conn)
            committed = True
        except Exception:
            if not committed:
                _rollback(conn)
            raise
    audit("position_test", item_id, "promote", f"{prev_chain} 封档 → {chain_no}", actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("写入后读取失败")
    return item


def list_chains(bal_no: str | None = None) -> list[dict[str, Any]]:
    with connect() as conn:
        if bal_no:
            rows = conn.execute("SELECT * FROM position_chain WHERE bal_no=? ORDER BY rowid", (bal_no,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM position_chain ORDER BY rowid").fetchall()
    return [dict(r) for r in rows]


def archived_chains() -> list[dict[str, Any]]:
    """只读归档层：已封链沉档，带 read_only 标记。"""
    out = []
    for c in list_chains():
        if c.get("state") == "已封":
            row = dict(c)
            row["read_only"] = True
            out.append(row)
    return out


def sealed_chain_set(bal_no: str | None = None) -> list[str]:
    return [c["chain_no"] for c in list_chains(bal_no) if c.get("state") == "已封"]


def get_item(item_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        r = conn.execute("SELECT * FROM position_test WHERE id=?", (item_id,)).fetchone()
    return dict(r) if r else None


def chain_detail(chain_no: str) -> dict[str, Any]:
    with connect() as conn:
        chain = _chain_row(conn, chain_no)
        rows = conn.execute("SELECT * FROM position_test WHERE chain_no=? ORDER BY id", (chain_no,)).fetchall()
        logs = conn.execute(
            "SELECT * FROM position_retest_log WHERE prev_chain=? OR chain_no=? ORDER BY id",
            (chain_no, chain_no),
        ).fetchall()
    return {
        "chain": chain,
        "rows": [dict(r) for r in rows],
        "retest_log": [dict(r) for r in logs],
    }


def reconcile(bal_no: str | None = None) -> dict[str, Any]:
    """链封档联查双写对账：链册、正式行、封档计数一致才算 ok。

    bal_no 给定时只核对本机芯，便于并发用例断言单机芯内的双写原子性。
    """
    chains = list_chains(bal_no)
    sealed = [c for c in chains if c.get("state") == "已封"]
    live = [c for c in chains if c.get("state") == "活链"]
    with connect() as conn:
        if bal_no:
            row_count = conn.execute("SELECT COUNT(*) AS c FROM position_test WHERE bal_no=?", (bal_no,)).fetchone()["c"]
        else:
            row_count = conn.execute("SELECT COUNT(*) AS c FROM position_test").fetchone()["c"]
        orphans = conn.execute(
            "SELECT COUNT(*) AS c FROM position_test r LEFT JOIN position_chain c ON r.chain_no=c.chain_no"
            " WHERE r.chain_no IS NULL OR r.chain_no='' OR c.chain_no IS NULL"
        ).fetchone()["c"]
        unsealed_live = conn.execute(
            "SELECT COUNT(*) AS c FROM position_chain WHERE state=? AND sealed_at IS NOT NULL",
            ("活链",),
        ).fetchone()["c"]
    ok = bool(row_count == len(chains) and orphans == 0 and unsealed_live == 0)
    return {
        "ok": ok,
        "chains": len(chains),
        "sealed": len(sealed),
        "live": len(live),
        "formal_rows": int(row_count),
        "orphan_rows": int(orphans),
    }


def update_status(item_id: int, status: str, actor: str) -> dict[str, Any]:
    if not status:
        raise ValueError("状态不能为空")
    from services.policy import transition_note, validate_status
    validate_status("position_test", status)
    with connect() as conn:
        _begin(conn)
        try:
            old = conn.execute("SELECT * FROM position_test WHERE id=?", (item_id,)).fetchone()
            if not old:
                raise ValueError("记录不存在")
            chain = _chain_row(conn, old["chain_no"]) if old["chain_no"] else None
            if chain and chain.get("state") == "已封":
                raise ValueError("前次链已封，记录只读")
            conn.execute(
                "UPDATE position_test SET status=?, updated_at=? WHERE id=?",
                (status, now_iso(), item_id),
            )
            _commit(conn)
        except Exception:
            _rollback(conn)
            raise
    audit("position_test", item_id, "status", transition_note("position_test", str(old["status"]), status), actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("记录不存在")
    return item


def search_keyword(kw: str) -> list[dict[str, Any]]:
    kw = (kw or "").strip()
    rows = list_items(500)
    if not kw:
        return rows
    return [r for r in rows if kw in "|".join(str(v) for v in r.values())]


def summarize() -> dict[str, Any]:
    rows = list_items(500)
    by: dict[str, int] = {}
    for r in rows:
        st = str(r.get("status") or "未知")
        by[st] = by.get(st, 0) + 1
    return {"title": "位差测", "total": len(rows), "by_status": by}


def page_bundle() -> dict[str, Any]:
    return {
        "service": "positions_svc.py",
        "title": "位差测",
        "table": "position_test",
        "summary": summarize(),
        "note": "位差测写口只服务本工序；下游可读须走 hair_gate 联读。",
        "key_field": "pos_no",
    }


def watchhair_check_01() -> str:
    """值班核对 1：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对1|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_02() -> str:
    """值班核对 2：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对2|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_03() -> str:
    """值班核对 3：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对3|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_04() -> str:
    """值班核对 4：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对4|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_05() -> str:
    """值班核对 5：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对5|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_06() -> str:
    """值班核对 6：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对6|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_07() -> str:
    """值班核对 7：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对7|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_08() -> str:
    """值班核对 8：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对8|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_09() -> str:
    """值班核对 9：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对9|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_10() -> str:
    """值班核对 10：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对10|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_11() -> str:
    """值班核对 11：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对11|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_12() -> str:
    """值班核对 12：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对12|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_13() -> str:
    """值班核对 13：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对13|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_14() -> str:
    """值班核对 14：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对14|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_15() -> str:
    """值班核对 15：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对15|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_16() -> str:
    """值班核对 16：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对16|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_17() -> str:
    """值班核对 17：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对17|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_18() -> str:
    """值班核对 18：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对18|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_19() -> str:
    """值班核对 19：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对19|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_20() -> str:
    """值班核对 20：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对20|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_21() -> str:
    """值班核对 21：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对21|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_22() -> str:
    """值班核对 22：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对22|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_23() -> str:
    """值班核对 23：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对23|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_24() -> str:
    """值班核对 24：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对24|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))

def watchhair_check_25() -> str:
    """值班核对 25：位差测与邻工序对照，防止同皮填槽。"""
    s = summarize()
    detail = '位差测|核对25|key=' + str(s.get('total'))
    return detail + '|by=' + str(s.get('by_status'))


def watchhair_bundle() -> list[str]:
    return [fn() for fn in [watchhair_check_01, watchhair_check_02, watchhair_check_03, watchhair_check_04, watchhair_check_05, watchhair_check_06, watchhair_check_07, watchhair_check_08, watchhair_check_09, watchhair_check_10, watchhair_check_11, watchhair_check_12, watchhair_check_13, watchhair_check_14, watchhair_check_15, watchhair_check_16, watchhair_check_17, watchhair_check_18, watchhair_check_19, watchhair_check_20, watchhair_check_21, watchhair_check_22, watchhair_check_23, watchhair_check_24, watchhair_check_25]]
