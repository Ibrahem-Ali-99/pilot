"""Synthetic sandbox data + shared plumbing. Everything is fictional. Secrets come from the environment only."""
from __future__ import annotations

import os
import random
import sqlite3
from pathlib import Path

DATA = Path(os.environ.get("SANDBOX_DATA", "/data"))
CRM_DB, PORTAL_DB, FAULTS_DB = DATA / "crm.db", DATA / "portal.db", DATA / "faults.db"
CATEGORIES = ["Retail", "Wholesale", "Enterprise", "Government"]

FIRST = ["Amara", "Bruno", "Chen", "Dalia", "Eero", "Fatima", "Gustavo", "Hana", "Ivan", "Jelena", "Kofi", "Lucia", "Mateo", "Nia", "Omar", "Priya", "Quentin", "Rosa", "Sven", "Tariq", "Uma", "Viktor", "Wanjiru", "Xin", "Yara", "Zoltan"]
LAST = ["Okonkwo", "Ferreira", "Wei", "Haddad", "Virtanen", "Zahra", "Rojas", "Sato", "Petrov", "Novak", "Mensah", "Bianchi", "Garcia", "Diallo", "Khalil", "Sharma", "Dubois", "Silva", "Lindqvist", "Aziz", "Patel", "Orlov", "Kamau", "Li", "Haddadi", "Kovacs"]
CO = ["Traders Ltd", "Logistics", "Components Co", "Pharmacy Group", "Timber Oy", "Textiles", "Agro SA", "Stationery", "City Services", "Freight", "Foods", "Marine"]
STREET = ["Harbour Road", "Rua das Flores", "Century Avenue", "Hamra Street", "Mannerheimintie", "Rue Ibn Battouta", "Av. Reforma", "Ginza", "Vitosha Blvd", "Marina Road"]


def synth_customer(n: int) -> dict:
    """Deterministic synthetic customer #n (SRC-0001..). Unique name/email/phone per n."""
    r = random.Random(1000 + n)
    f, l = FIRST[r.randrange(len(FIRST))], LAST[r.randrange(len(LAST))]
    return dict(source_id=f"SRC-{n:04d}", name=f"{f} {l}", email=f"{f}.{l}.{n}@example.test".lower(), phone=f"+44 20 7946 {n:04d}",
                company=f"{l} {CO[r.randrange(len(CO))]}", category=CATEGORIES[r.randrange(4)], address=f"{r.randrange(1, 200)} {STREET[r.randrange(len(STREET))]}, Testville {r.randrange(10000, 99999)}")


N_APPROVED = 260          # SRC-0001..SRC-0260 approved
N_PENDING = (261, 270)    # SRC-0261..0270 pending (must not be registered)


def connect(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(path, timeout=20, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=DELETE"); con.execute("PRAGMA busy_timeout=20000")
    return con


def open_ro(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=20)
    con.row_factory = sqlite3.Row
    return con


CRM_SCHEMA = """
CREATE TABLE IF NOT EXISTS customers(id INTEGER PRIMARY KEY, source_id TEXT UNIQUE NOT NULL, name TEXT, email TEXT, phone TEXT, company TEXT,
  category TEXT, address TEXT, approval_status TEXT NOT NULL, external_ref TEXT, ext_ref_updated_at TEXT);
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY, ts TEXT DEFAULT CURRENT_TIMESTAMP, source_id TEXT, old TEXT, new TEXT);
CREATE TABLE IF NOT EXISTS request_log(id INTEGER PRIMARY KEY, ts TEXT DEFAULT CURRENT_TIMESTAMP, method TEXT, path TEXT, status INTEGER);
"""
PORTAL_SCHEMA = """
CREATE TABLE IF NOT EXISTS customers(id INTEGER PRIMARY KEY, source_id TEXT UNIQUE NOT NULL, name TEXT NOT NULL, email TEXT NOT NULL, email_norm TEXT UNIQUE NOT NULL,
  phone TEXT NOT NULL, company TEXT NOT NULL, category TEXT NOT NULL, address TEXT NOT NULL, registration_id TEXT UNIQUE, active INTEGER NOT NULL DEFAULT 1,
  notes TEXT DEFAULT '', created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS submissions(id INTEGER PRIMARY KEY, ts TEXT DEFAULT CURRENT_TIMESTAMP, source_id TEXT, outcome TEXT);
CREATE TABLE IF NOT EXISTS request_log(id INTEGER PRIMARY KEY, ts TEXT DEFAULT CURRENT_TIMESTAMP, method TEXT, path TEXT, status INTEGER);
CREATE TABLE IF NOT EXISTS variant_state(id INTEGER PRIMARY KEY CHECK (id=1), case_id TEXT NOT NULL, variant TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS variant_events(id INTEGER PRIMARY KEY, ts TEXT DEFAULT CURRENT_TIMESTAMP, case_id TEXT, logical TEXT);
"""
FAULTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS plan(target TEXT NOT NULL, key TEXT NOT NULL, fault TEXT NOT NULL, remaining INTEGER NOT NULL, PRIMARY KEY(target,key,fault));
"""


def init_all() -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    for p, s in ((CRM_DB, CRM_SCHEMA), (PORTAL_DB, PORTAL_SCHEMA), (FAULTS_DB, FAULTS_SCHEMA)):
        c = connect(p); c.executescript(s); c.close()


def has_fault(target: str, key: str) -> str | None:
    """A planned fault that describes a lasting condition (an interface change, a missing feature): read, never consumed."""
    c = connect(FAULTS_DB)
    try:
        r = c.execute("SELECT fault FROM plan WHERE target=? AND key=? AND remaining>0 ORDER BY fault LIMIT 1", (target, key)).fetchone()
        return r["fault"] if r else None
    finally:
        c.close()


def take_fault(target: str, key: str) -> str | None:
    """Atomically consume one planned fault for (target,key). Faults are planned by the privileged harness."""
    c = connect(FAULTS_DB)
    try:
        c.execute("BEGIN IMMEDIATE")
        r = c.execute("SELECT fault, remaining FROM plan WHERE target=? AND key=? AND remaining>0 ORDER BY fault LIMIT 1", (target, key)).fetchone()
        if not r: c.execute("COMMIT"); return None
        c.execute("UPDATE plan SET remaining=remaining-1 WHERE target=? AND key=? AND fault=?", (target, key, r["fault"])); c.execute("COMMIT")
        return r["fault"]
    finally:
        c.close()
