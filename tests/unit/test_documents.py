"""Supplier documents are untrusted input: metadata and bytes are checked before anything may be uploaded."""
import hashlib

import pytest

from pilot import documents as D
from pilot.core.errors import PilotError

PDF = b"%PDF-1.4\nsynthetic\n%%EOF\n"
POLICY = dict(allowed=["registration_certificate", "tax_certificate"], required=["registration_certificate"], max_files=3, max_bytes=1000)


def entry(data=PDF, **kw):
    return {"doc_id": "SUP-0001-reg-1", "doc_type": "registration_certificate", "filename": "certificate.pdf", "content_type": "application/pdf",
            "size": len(data), "sha256": hashlib.sha256(data).hexdigest(), "version": 1, **kw}


@pytest.mark.parametrize("bad", [
    {"filename": "../../etc/passwd.pdf"}, {"filename": "C:\\x.pdf"}, {"filename": "a\nb.pdf"}, {"filename": "a" * 200 + ".pdf"}, {"filename": "certificate.png"},
    {"doc_id": "../../admin"}, {"doc_id": "%2e%2e%2fx"}, {"doc_id": ".."}, {"doc_type": "shell_script"}, {"content_type": "text/html"}, {"size": 0}, {"size": 1001},
    {"size": "12"}, {"sha256": "abc"}, {"sha256": None}])
def test_unsafe_metadata_is_refused(bad):
    with pytest.raises(PilotError) as e:
        D.check_manifest([entry(**bad)], **POLICY)
    assert str(e.value.category) == "VALIDATION" and not e.value.mutation_possible


def test_duplicate_types_too_many_files_and_missing_required_are_refused():
    for entries in ([entry(), entry(doc_id="other")], [entry(doc_id=f"d{i}") for i in range(4)], [entry(doc_type="tax_certificate")], "not a list", [1]):
        with pytest.raises(PilotError):
            D.check_manifest(entries, **POLICY)


def test_content_must_match_size_signature_and_fingerprint():
    D.check_content(entry(), PDF, max_bytes=1000)
    exe = b"MZ\x90\x00 not a pdf at all......."
    for declared, data in [(entry(), PDF + b"x"), (entry(exe), exe), (entry(), PDF.replace(b"synthetic", b"SYNTHETIC")), (entry(), b"")]:
        with pytest.raises(PilotError):
            D.check_content(declared, data, max_bytes=1000)


def test_upload_name_is_generated_never_taken_from_the_source():
    d = entry(filename="Supplier's own name.pdf")
    assert D.upload_name(d) == f"registration_certificate-{d['sha256'][:12]}.pdf"


def test_comparison_of_held_documents():
    a, b = entry(), entry(PDF + b"2", doc_type="tax_certificate")
    held = lambda *d, sha=None: [{"doc_type": x["doc_type"], "sha256": sha or x["sha256"]} for x in d]
    assert D.compare([a, b], held(a, b)) == "complete"
    assert D.compare([a, b], held(a)) == "incomplete"
    assert D.compare([a, b], []) == "incomplete"
    assert D.compare([a, b], held(a, a)) == "conflict"                      # duplicate attachment
    assert D.compare([a], held(a, b)) == "conflict"                         # something PILOT did not expect
    assert D.compare([a], held(a, sha="0" * 64)) == "conflict"              # same type, other content
    assert D.compare([a], held(a, sha="not available")) == "unverifiable"   # no fingerprint shown: never assumed correct


@pytest.mark.parametrize("name", ["Certificat d'immatriculation (société) 2026.pdf", "保险证明-SUP-3123.pdf", "Steuerbescheinigung-final v2.pdf"])
def test_ordinary_names_in_any_language_are_accepted(name):
    assert D.check_manifest([entry(filename=name)], **POLICY)


@pytest.mark.parametrize("name", ["<script>.pdf", "invoice‮fdp.pdf", "a\x07.pdf", ".hidden.pdf", "a/b.pdf", "a.pdf.exe"])
def test_dangerous_names_are_still_refused(name):
    with pytest.raises(PilotError):
        D.check_manifest([entry(filename=name)], **POLICY)
