"""SQLite persistence. One connection guarded by a lock (safe for the API + worker threads)."""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS images(
  id TEXT PRIMARY KEY, sha256 TEXT UNIQUE, original_name TEXT, rel_dir TEXT, path TEXT, size INTEGER,
  width INTEGER, height INTEGER, lat REAL, lon REAL, alt REAL, rel_alt REAL, captured_at TEXT,
  camera TEXT, focal35 REAL, zoom REAL, pitch REAL, roll REAL, yaw REAL, flight_yaw REAL,
  orientation INTEGER, phash TEXT, sharpness REAL, brightness REAL, corrupt TEXT,
  view TEXT, view_conf REAL, view_method TEXT, manual_view INTEGER DEFAULT 0,
  pole_id TEXT, manual_pole INTEGER DEFAULT 0, excluded INTEGER DEFAULT 0, duplicate_of TEXT,
  ambiguous INTEGER DEFAULT 0, role TEXT, processed_path TEXT, gps_status TEXT, assigned_lat REAL, assigned_lon REAL, uploaded_at TEXT);
CREATE TABLE IF NOT EXISTS poles(
  pole_id TEXT PRIMARY KEY, lat REAL, lon REAL, status TEXT, flags TEXT DEFAULT '[]',
  confirmed INTEGER DEFAULT 0, vlm_status TEXT DEFAULT 'pending', vlm_model TEXT, input_hash TEXT, error TEXT);
CREATE TABLE IF NOT EXISTS attributes(
  pole_id TEXT, name TEXT, value TEXT, confidence REAL, source_image TEXT, remarks TEXT,
  review INTEGER DEFAULT 0, origin TEXT, PRIMARY KEY(pole_id, name));
CREATE TABLE IF NOT EXISTS errors(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, stage TEXT, severity TEXT,
  image_id TEXT, pole_id TEXT, message TEXT);
CREATE TABLE IF NOT EXISTS state(key TEXT PRIMARY KEY, value TEXT);
CREATE INDEX IF NOT EXISTS ix_img_pole ON images(pole_id);
"""


class Database:
    def __init__(self, path: str | Path):
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False, timeout=30)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.executescript(SCHEMA)

    def execute(self, sql: str, params=()):
        with self._lock, self._conn:
            return self._conn.execute(sql, params).rowcount

    def query(self, sql: str, params=()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

    def one(self, sql: str, params=()) -> dict | None:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def upsert(self, table: str, row: dict, keys: tuple[str, ...]) -> None:
        cols = list(row)
        updates = ",".join(f"{c}=excluded.{c}" for c in cols if c not in keys)
        sql = (f"INSERT INTO {table}({','.join(cols)}) VALUES({','.join('?' * len(cols))}) "
               f"ON CONFLICT({','.join(keys)}) DO UPDATE SET {updates}")
        self.execute(sql, [row[c] for c in cols])

    def update(self, table: str, key: str, key_value, **values) -> int:
        sets = ",".join(f"{c}=?" for c in values)
        return self.execute(f"UPDATE {table} SET {sets} WHERE {key}=?", [*values.values(), key_value])

    def update_attr(self, pole_id: str, name: str, value: str) -> int:
        """A human correction: kept across later VLM runs."""
        return self.execute("UPDATE attributes SET value=?, origin='manual', review=0, confidence=1.0, "
                            "remarks='corrected by operator' WHERE pole_id=? AND name=?", (value, pole_id, name))

    # ---- errors / state ----
    def log_error(self, stage: str, message: str, *, image_id=None, pole_id=None, severity="error"):
        self.execute("INSERT INTO errors(ts,stage,severity,image_id,pole_id,message) VALUES(?,?,?,?,?,?)",
                     (datetime.now().isoformat(timespec="seconds"), stage, severity, image_id, pole_id, message))

    def clear_errors(self, *stages: str):
        for stage in stages:
            self.execute("DELETE FROM errors WHERE stage=?", (stage,))

    def set_state(self, key: str, value):
        self.upsert("state", {"key": key, "value": json.dumps(value)}, ("key",))

    def get_state(self, key: str, default=None):
        row = self.one("SELECT value FROM state WHERE key=?", (key,))
        return json.loads(row["value"]) if row else default
