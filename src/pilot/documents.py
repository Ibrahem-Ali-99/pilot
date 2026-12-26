"""Supporting documents are untrusted input. Metadata and bytes are checked before upload; nothing is parsed, executed or written to disk.

This is type, size and integrity checking, not malware detection: a well-formed file with hostile content passes."""
from __future__ import annotations

import hashlib
import re
from typing import Any

from pilot.core.errors import ErrorCategory as EC, PilotError

TYPES: dict[str, tuple[bytes, tuple[str, ...]]] = {"application/pdf": (b"%PDF-", ("pdf",)), "image/png": (b"\x89PNG\r\n\x1a\n", ("png",)),
                                                   "image/jpeg": (b"\xff\xd8\xff", ("jpg", "jpeg"))}
DOC_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_\-]{0,63}")
# The source's name is only checked, never used: uploads are renamed (upload_name). Any language; no paths, markup, hidden files or invisible controls.
FILENAME = re.compile(r"(?!\.)[^/\\<>:\"|?*\x00-\x1f\x7f-\x9f\u200b-\u200f\u2028-\u202e\u2066-\u2069]{1,120}")
SHA256 = re.compile(r"[0-9a-f]{64}")


def _no(message: str) -> PilotError:
    return PilotError(EC.VALIDATION, f"document refused: {message}", mutation_possible=False)


def check_manifest(entries: Any, *, allowed: list[str], required: list[str], max_files: int, max_bytes: int) -> list[dict]:
    """The source's list of documents. Returns the accepted entries (known fields only), sorted by type."""
    if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries): raise _no("the document list is not in the expected form")
    if len(entries) > max_files: raise _no(f"more than {max_files} files")
    out: dict[str, dict] = {}
    for e in entries:
        doc_type, ctype, size, sha = e.get("doc_type"), e.get("content_type"), e.get("size"), e.get("sha256")
        if doc_type not in allowed: raise _no("unknown document type")
        if doc_type in out: raise _no(f"two documents of type {doc_type}")
        if not isinstance(e.get("doc_id"), str) or not DOC_ID.fullmatch(e["doc_id"]): raise _no(f"{doc_type}: unsafe document reference")
        if ctype not in TYPES: raise _no(f"{doc_type}: unsupported content type")
        name = e.get("filename")
        if not isinstance(name, str) or not FILENAME.fullmatch(name): raise _no(f"{doc_type}: unsafe file name")
        if name.rsplit(".", 1)[-1].lower() not in TYPES[ctype][1]: raise _no(f"{doc_type}: file extension does not match the content type")
        if not isinstance(size, int) or isinstance(size, bool) or not 0 < size <= max_bytes: raise _no(f"{doc_type}: size outside the allowed range")
        if not isinstance(sha, str) or not SHA256.fullmatch(sha): raise _no(f"{doc_type}: missing or malformed checksum")
        out[doc_type] = {k: e[k] for k in ("doc_id", "doc_type", "content_type", "size", "sha256")} | {"version": e.get("version")}
    if missing := sorted(set(required) - set(out)): raise _no(f"required document missing: {', '.join(missing)}")
    return [out[k] for k in sorted(out)]


def check_content(doc: dict, data: bytes, *, max_bytes: int) -> None:
    what = doc["doc_type"]
    if not data or len(data) > max_bytes: raise _no(f"{what}: size outside the allowed range")
    if len(data) != doc["size"]: raise _no(f"{what}: size differs from the declared size")
    if not data.startswith(TYPES[doc["content_type"]][0]): raise _no(f"{what}: content is not of the declared type")
    if hashlib.sha256(data).hexdigest() != doc["sha256"]: raise _no(f"{what}: checksum mismatch")


def upload_name(doc: dict) -> str:
    return f"{doc['doc_type']}-{doc['sha256'][:12]}.{TYPES[doc['content_type']][1][0]}"


def compare(expected: list[dict], held: list[dict]) -> str:
    """complete | incomplete (only correct documents, some missing) | conflict (duplicate, extra or different content) | unverifiable."""
    if any(not SHA256.fullmatch(str(h.get("sha256", ""))) for h in held): return "unverifiable"
    want = {d["doc_type"]: d["sha256"] for d in expected}
    types = [h["doc_type"] for h in held]
    if len(set(types)) != len(types) or any(want.get(h["doc_type"]) != h["sha256"] for h in held): return "conflict"
    return "complete" if len(held) == len(want) else "incomplete"
