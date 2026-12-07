# -*- coding: utf-8 -*-
from __future__ import annotations
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

DATA = Path(os.environ.get("WATCHHAIR_DATA") or "/data")
DB_PATH = DATA / "watchhair.sqlite3"

SCHEMA = """
CREATE TABLE IF NOT EXISTS movement_in(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  move_no TEXT NOT NULL,
  caliber TEXT NOT NULL,
  qty REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS hairspring_pick(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  hair_no TEXT NOT NULL,
  move_no TEXT NOT NULL,
  spring_code TEXT NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS balance_fit(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  bal_no TEXT NOT NULL,
  hair_no TEXT NOT NULL,
  amp_deg REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS isochron_test(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  iso_no TEXT NOT NULL,
  bal_no TEXT NOT NULL,
  delta_s REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS position_test(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  pos_no TEXT NOT NULL,
  bal_no TEXT NOT NULL,
  pos_delta REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT,
  chain_no TEXT
);
CREATE TABLE IF NOT EXISTS temp_comp(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  temp_no TEXT NOT NULL,
  bal_no TEXT NOT NULL,
  comp_ppm REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT,
  chain_no TEXT
);
CREATE TABLE IF NOT EXISTS rate_run(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  rate_no TEXT NOT NULL,
  bal_no TEXT NOT NULL,
  spd_s REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS final_cert(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  cert_no TEXT NOT NULL,
  rate_no TEXT NOT NULL,
  seal_code TEXT NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS position_chain(
  chain_no TEXT PRIMARY KEY,
  bal_no TEXT NOT NULL,
  state TEXT NOT NULL,
  origin_pos_no TEXT,
  sealed_at TEXT,
  sealed_by TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS position_retest_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  bal_no TEXT,
  prev_chain TEXT,
  pos_no TEXT,
  chain_no TEXT,
  outcome TEXT NOT NULL,
  reason TEXT,
  actor TEXT,
  created_at TEXT
);
CREATE TABLE IF NOT EXISTS position_retest_intent(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  pos_no TEXT NOT NULL,
  bal_no TEXT NOT NULL,
  pos_delta REAL NOT NULL,
  note TEXT,
  prev_chain TEXT NOT NULL,
  state TEXT NOT NULL,
  chain_no TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT UNIQUE NOT NULL,
  password TEXT NOT NULL,
  role TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  table_name TEXT, row_id INTEGER, action TEXT, detail TEXT, actor TEXT, created_at TEXT
);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    DATA.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def _migrate_columns(conn: sqlite3.Connection) -> None:
    """Add later-arrived columns on existing volumes (CREATE IF NOT EXISTS won't)."""
    wanted = {
        "position_test": {"chain_no": "TEXT"},
        "temp_comp": {"chain_no": "TEXT"},
    }
    for table, cols in wanted.items():
        have = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
        if not have:
            continue
        for col, decl in cols.items():
            if col not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")


def _adopt_legacy_position_rows(conn: sqlite3.Connection) -> None:
    """Pre-chain volumes: give every position_test row its own chain (活链) so
    链册与正式行一对一，联查对账不会把历史行当成孤儿。"""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='position_chain'").fetchone():
        return
    rows = conn.execute(
        "SELECT id, bal_no, pos_no, created_at FROM position_test"
        " WHERE chain_no IS NULL OR chain_no=''"
    ).fetchall()
    ts = now_iso()
    for row in rows:
        chain_no = f"{row['bal_no']}-CHLG{row['id']}"
        exists = conn.execute("SELECT 1 FROM position_chain WHERE chain_no=?", (chain_no,)).fetchone()
        if not exists:
            conn.execute(
                "INSERT INTO position_chain(chain_no, bal_no, state, origin_pos_no, sealed_at, sealed_by, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (chain_no, row["bal_no"], "活链", row["pos_no"], None, None, row["created_at"] or ts, ts),
            )
        conn.execute("UPDATE position_test SET chain_no=? WHERE id=?", (chain_no, row["id"]))


def ensure_db() -> None:
    with connect() as conn:
        conn.executescript(SCHEMA)
        _migrate_columns(conn)
        _adopt_legacy_position_rows(conn)


def audit(table: str, row_id: int, action: str, detail: str, actor: str) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO audit_log(table_name, row_id, action, detail, actor, created_at) VALUES (?,?,?,?,?,?)",
            (table, row_id, action, detail, actor, now_iso()),
        )
        conn.commit()
