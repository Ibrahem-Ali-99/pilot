"""Synthetic suppliers and supporting documents, plus the persistent schema of the two supplier applications. Everything is fictional.

Documents are tiny but structurally real PDF / PNG / JPEG files whose bytes are a pure function of (supplier, type, version),
so a scorer can state the expected fingerprint without reading what any application stored."""
from __future__ import annotations

import hashlib
import random
import struct
import zlib

from sandbox_data import DATA, FAULTS_DB, FAULTS_SCHEMA, connect

PROC_DB, SUPPLIER_DB = DATA / "procurement.db", DATA / "supplier.db"

DOC_TYPES = {"registration_certificate": "application/pdf", "tax_certificate": "application/pdf", "bank_letter": "image/png", "insurance_certificate": "image/jpeg"}
EXTENSIONS = {"application/pdf": "pdf", "image/png": "png", "image/jpeg": "jpg"}
REQUIRED_DOCS = ("registration_certificate", "tax_certificate")
COUNTRIES = ["AE", "DE", "EG", "ES", "FR", "GB", "IN", "JO", "KE", "PT"]
STEMS = ["Cedar", "Harbour", "Falcon", "Olive", "Granite", "Juniper", "Meridian", "Saffron", "Tidewater", "Basalt", "Kestrel", "Lantern"]
KINDS = ["Packaging", "Freight", "Components", "Textiles", "Provisions", "Instruments", "Coatings", "Office Supply"]
FORMS = ["Ltd", "GmbH", "LLC", "SA", "Oy"]
FIRST = ["Amara", "Bruno", "Chen", "Dalia", "Eero", "Fatima", "Gustavo", "Hana", "Ivan", "Jelena", "Kofi", "Lucia"]
LAST = ["Okonkwo", "Ferreira", "Wei", "Haddad", "Virtanen", "Rojas", "Sato", "Petrov", "Novak", "Mensah"]

PROC_SCHEMA = """
CREATE TABLE IF NOT EXISTS suppliers(supplier_id TEXT PRIMARY KEY, tenant TEXT NOT NULL, legal_name TEXT, trading_name TEXT, tax_id TEXT, country TEXT,
  contact_name TEXT, email TEXT, phone TEXT, address TEXT, approval_status TEXT NOT NULL, onboarding_status TEXT NOT NULL DEFAULT 'pending', registration_id TEXT);
CREATE TABLE IF NOT EXISTS documents(doc_id TEXT NOT NULL, supplier_id TEXT NOT NULL, owner TEXT NOT NULL, doc_type TEXT NOT NULL, filename TEXT NOT NULL, content_type TEXT NOT NULL,
  size INTEGER NOT NULL, sha256 TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1, content BLOB NOT NULL, PRIMARY KEY (supplier_id, doc_id));
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY, ts TEXT DEFAULT CURRENT_TIMESTAMP, supplier_id TEXT, old TEXT, new TEXT);
CREATE TABLE IF NOT EXISTS request_log(id INTEGER PRIMARY KEY, ts TEXT DEFAULT CURRENT_TIMESTAMP, method TEXT, path TEXT, status INTEGER, tenant TEXT);
"""
SUPPLIER_SCHEMA = """
CREATE TABLE IF NOT EXISTS profiles(id INTEGER PRIMARY KEY, supplier_ref TEXT UNIQUE NOT NULL, legal_name TEXT NOT NULL, trading_name TEXT NOT NULL, tax_id TEXT NOT NULL,
  country TEXT NOT NULL, contact_name TEXT NOT NULL DEFAULT '', email TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL DEFAULT '', address TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'DRAFT', registration_id TEXT UNIQUE, revision INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS documents(id INTEGER PRIMARY KEY, profile_id INTEGER NOT NULL, doc_type TEXT NOT NULL, filename TEXT NOT NULL, content_type TEXT NOT NULL,
  size INTEGER NOT NULL, sha256 TEXT NOT NULL, content BLOB NOT NULL, uploaded_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS submissions(id INTEGER PRIMARY KEY, ts TEXT DEFAULT CURRENT_TIMESTAMP, supplier_ref TEXT, action TEXT, outcome TEXT);
CREATE TABLE IF NOT EXISTS request_log(id INTEGER PRIMARY KEY, ts TEXT DEFAULT CURRENT_TIMESTAMP, method TEXT, path TEXT, status INTEGER);
"""


def init_suppliers() -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    for path, schema in ((PROC_DB, PROC_SCHEMA), (SUPPLIER_DB, SUPPLIER_SCHEMA), (FAULTS_DB, FAULTS_SCHEMA)):
        c = connect(path); c.executescript(schema); c.close()


def synth_supplier(n: int) -> dict:
    """Deterministic synthetic supplier #n. Unique identifier, tax number and email per n."""
    r = random.Random(77_000 + n)
    name = f"{r.choice(STEMS)} {r.choice(KINDS)} {n:04d}"
    first, last = r.choice(FIRST), r.choice(LAST)
    country = r.choice(COUNTRIES)
    return dict(supplier_id=f"SUP-{n:04d}", legal_name=f"{name} {r.choice(FORMS)}", trading_name=name, tax_id=f"{country}{100000000 + n * 7}", country=country,
                contact_name=f"{first} {last}", email=f"{first}.{last}.{n}@example.test".lower(), phone=f"+44 20 7946 {n:04d}",
                address=f"{r.randrange(1, 180)} Harbour Road, Testville {r.randrange(10000, 99999)}")


def _png(text: str) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    head = chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0))
    return b"\x89PNG\r\n\x1a\n" + head + chunk(b"tEXt", b"Comment\x00" + text.encode()) + chunk(b"IDAT", zlib.compress(b"\x00\x80")) + chunk(b"IEND", b"")


def synth_document(supplier_id: str, doc_type: str, version: int = 1, content_type: str | None = None) -> bytes:
    content_type = content_type or DOC_TYPES.get(doc_type, "application/pdf")
    text = f"SYNTHETIC {doc_type} for {supplier_id} version {version}. Not a real document."
    if content_type == "image/png": return _png(text)
    if content_type == "image/jpeg":
        return b"\xff\xd8\xff\xfe" + struct.pack(">H", len(text) + 2) + text.encode() + b"\xff\xd9"
    return f"%PDF-1.4\n% {text}\n1 0 obj << /Type /Catalog >> endobj\ntrailer << /Root 1 0 R >>\n%%EOF\n".encode()


def fingerprint(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def document_row(supplier_id: str, spec: dict) -> dict:
    """A source document record. `spec` may override any declared attribute, or the stored bytes, to build hostile or broken inputs."""
    doc_type = spec["doc_type"]
    version = spec.get("version", 1)
    content_type = spec.get("content_type") or DOC_TYPES.get(doc_type, "application/pdf")
    content = synth_document(supplier_id, doc_type, version, spec.get("real_type") or content_type)
    if "content_hex" in spec: content = bytes.fromhex(spec["content_hex"])
    if spec.get("pad_to"): content = content + b"0" * (spec["pad_to"] - len(content))
    return dict(doc_id=spec.get("doc_id") or f"{supplier_id}-{doc_type}-{spec.get('n', 1)}", supplier_id=supplier_id, owner=spec.get("owner") or supplier_id, doc_type=doc_type,
                filename=spec.get("filename") or f"{supplier_id}-{doc_type}.{EXTENSIONS.get(content_type, 'bin')}", content_type=content_type,
                size=spec.get("size", len(content)), sha256=spec.get("sha256") or fingerprint(content), version=version, content=content)
