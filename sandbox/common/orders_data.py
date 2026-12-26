"""Persistent state of the synthetic order management system and warehouse portal (separate databases, separate applications)."""
from __future__ import annotations

from sandbox_data import DATA, FAULTS_DB, FAULTS_SCHEMA, connect

OMS_DB, WH_DB = DATA / "oms.db", DATA / "warehouse.db"

OMS_SCHEMA = """
CREATE TABLE IF NOT EXISTS orders(id INTEGER PRIMARY KEY, order_id TEXT UNIQUE NOT NULL, status TEXT NOT NULL, customer TEXT NOT NULL, lines TEXT NOT NULL,
  sync_status TEXT NOT NULL DEFAULT 'PENDING', shipment_ref TEXT, fulfilled TEXT NOT NULL DEFAULT '[]', version INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY, ts TEXT DEFAULT CURRENT_TIMESTAMP, order_id TEXT, old TEXT, new TEXT);
CREATE TABLE IF NOT EXISTS request_log(id INTEGER PRIMARY KEY, ts TEXT DEFAULT CURRENT_TIMESTAMP, method TEXT, path TEXT, status INTEGER);
"""
WH_SCHEMA = """
CREATE TABLE IF NOT EXISTS shipments(id INTEGER PRIMARY KEY, order_id TEXT NOT NULL, shipment_ref TEXT NOT NULL, status TEXT NOT NULL, lines TEXT NOT NULL,
  ack INTEGER NOT NULL DEFAULT 0, shown_order_id TEXT);
CREATE TABLE IF NOT EXISTS ack_log(id INTEGER PRIMARY KEY, ts TEXT DEFAULT CURRENT_TIMESTAMP, order_id TEXT, outcome TEXT);
CREATE TABLE IF NOT EXISTS variant(id INTEGER PRIMARY KEY CHECK (id=1), mode TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS request_log(id INTEGER PRIMARY KEY, ts TEXT DEFAULT CURRENT_TIMESTAMP, method TEXT, path TEXT, status INTEGER);
"""


def init_orders() -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    for path, schema in ((OMS_DB, OMS_SCHEMA), (WH_DB, WH_SCHEMA), (FAULTS_DB, FAULTS_SCHEMA)):
        c = connect(path); c.executescript(schema); c.close()
