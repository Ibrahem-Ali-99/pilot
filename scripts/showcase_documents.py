"""One-page supporting documents for the fictional suppliers of the showcase installation: PDF certificates with real text,
and PNG / JPEG pages drawn by the test browser. Every issuer and company named here is invented."""
from __future__ import annotations

import html
import os
import pathlib
import textwrap

ROOT = pathlib.Path(__file__).resolve().parents[1]
os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(ROOT / ".browsers"))

ISSUED = ["3 February 2025", "17 April 2025", "9 June 2025", "22 September 2025", "14 November 2025", "8 January 2026", "19 March 2026", "2 July 2026"]


def content(supplier: dict, doc_type: str) -> dict:
    """What each document says: an issuer, a title, labelled facts and a closing paragraph."""
    n = int(supplier["supplier_id"].rsplit("-", 1)[1])
    name, issued = supplier["legal_name"], ISSUED[n % len(ISSUED)]
    common = [("Company", name), ("Trading as", supplier["trading_name"]), ("Registered office", supplier["address"])]
    return {
        "registration_certificate": {
            "issuer": "Northfield Company Registry", "title": "Certificate of Registration", "reference": f"NCR-{n * 37 % 100000:05d}", "issued": issued,
            "facts": [*common, ("Company number", f"{8_000_000 + n * 613}"), ("Legal form", "Private company limited by shares")],
            "text": f"This is to certify that {name} is entered in the register as a private limited company and was in good standing on the date of issue."},
        "tax_certificate": {
            "issuer": "Northfield Revenue Office", "title": "Tax Registration Certificate", "reference": f"NRO-{n * 53 % 100000:05d}", "issued": issued,
            "facts": [*common, ("Tax number", supplier["tax_id"]), ("Registered for", "Value added tax and corporation tax")],
            "text": f"{name} is registered for tax under the number above. Invoices it issues must show this number."},
        "bank_letter": {
            "issuer": "Harbourside Mutual Bank", "title": "Confirmation of Account", "reference": f"HMB-{n * 71 % 100000:05d}", "issued": issued,
            "facts": [("Account holder", name), ("Address", supplier["address"]), ("Sort code", f"20-{n % 90 + 10}-{n * 3 % 90 + 10}"), ("Account number", f"****{n * 4177 % 10000:04d}"), ("Currency", "GBP")],
            "text": f"We confirm that {name} holds a business current account with us. The account is open and has been operated satisfactorily."},
        "insurance_certificate": {
            "issuer": "Meridian Mutual Insurance", "title": "Certificate of Insurance", "reference": f"MMI-{n * 89 % 100000:05d}", "issued": issued,
            "facts": [("Insured", name), ("Address", supplier["address"]), ("Cover", "Public and product liability"), ("Limit of indemnity", "GBP 5,000,000 any one claim"), ("Period", f"12 months from {issued}")],
            "text": "The policy described here is in force for the period shown, subject to its terms, conditions and exclusions."},
    }[doc_type]


def pdf(doc: dict, note: str = "") -> bytes:
    """A valid one-page A4 PDF using the built-in Helvetica faces; the page stream is left uncompressed."""
    def line(x: int, y: int, size: int, value: str, bold: bool = False, grey: float = 0.1) -> str:
        escaped = value.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        return f"BT /F{2 if bold else 1} {size} Tf {grey} g {x} {y} Td ({escaped}) Tj ET\n"

    page = "0.16 0.22 0.45 rg 0 812 595 30 re f\n" + line(56, 762, 13, doc["issuer"], True) + line(56, 716, 24, doc["title"], True)
    page += line(56, 694, 10, f"Reference {doc['reference']}    Issued {doc['issued']}", grey=0.4) + "0.8 G 56 678 m 539 678 l S\n"
    y = 646
    for label, value in doc["facts"]:
        page += line(56, y, 10, label, grey=0.4) + line(200, y, 11, value, True)
        y -= 26
    y -= 14
    for row in textwrap.wrap(doc["text"], 82):
        page += line(56, y, 11, row)
        y -= 17
    if note:
        page += line(56, y - 12, 11, note, True)
    page += "0.8 G 56 140 m 230 140 l S\n" + line(56, 124, 10, "Authorised signatory", grey=0.4) + line(56, 60, 8, f"{doc['issuer']}  |  {doc['reference']}  |  Page 1 of 1", grey=0.5)
    stream = page.encode("latin-1", "replace")
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R /Resources << /Font << /F1 5 0 R /F2 6 0 R >> >> >>",
               b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"endstream",
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>", b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>"]
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for i, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    start = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1) + b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, start)
    return bytes(out)


def markup(doc: dict, note: str = "") -> str:
    esc = html.escape
    facts = "".join(f"<tr><th>{esc(k)}</th><td>{esc(v)}</td></tr>" for k, v in doc["facts"])
    return f"""<!doctype html><meta charset="utf-8"><style>
body{{margin:0;width:700px;height:990px;background:#fdfcf8;color:#1c2130;font:16px/1.55 Georgia,serif;position:relative}}
header{{border-top:14px solid #24406e;padding:34px 56px 0;font:700 17px Arial}}
h1{{margin:44px 56px 4px;font-size:32px}} .meta{{margin:0 56px;padding-bottom:18px;border-bottom:1px solid #bbb;color:#666;font:13px Arial}}
table{{margin:26px 56px;border-collapse:collapse}} th{{text-align:left;font:13px Arial;color:#666;padding:8px 28px 8px 0;vertical-align:top;white-space:nowrap}} td{{font-weight:700;padding:8px 0}}
p{{margin:18px 56px}} .sign{{position:absolute;left:56px;bottom:120px;width:200px;border-top:1px solid #999;padding-top:6px;font:12px Arial;color:#666}}
.sign b{{position:absolute;bottom:30px;left:8px;font:italic 30px 'Segoe Script',cursive;color:#1f3a7a;transform:rotate(-4deg)}}
.seal{{position:absolute;right:70px;bottom:110px;width:108px;height:108px;border:3px double #24406e;border-radius:50%;color:#24406e;font:700 11px Arial;display:flex;align-items:center;justify-content:center;text-align:center;transform:rotate(-8deg);opacity:.75}}
footer{{position:absolute;bottom:40px;left:56px;font:11px Arial;color:#888}}
</style><header>{esc(doc['issuer'])}</header><h1>{esc(doc['title'])}</h1><div class="meta">Reference {esc(doc['reference'])} &nbsp; Issued {esc(doc['issued'])}</div>
<table>{facts}</table><p>{esc(doc['text'])}</p>{f'<p><b>{esc(note)}</b></p>' if note else ''}
<div class="sign"><b>R. Ellison</b>Authorised signatory</div><div class="seal">{esc(doc['issuer'])}</div><footer>{esc(doc['reference'])} &nbsp; Page 1 of 1</footer>"""


class Renderer:
    """Draws the image documents with one browser page."""

    def __enter__(self) -> "Renderer":
        from playwright.sync_api import sync_playwright
        self._p = sync_playwright().start()
        self._browser = self._p.chromium.launch()
        self._page = self._browser.new_page(viewport={"width": 700, "height": 990})
        return self

    def __exit__(self, *exc: object) -> None:
        self._browser.close()
        self._p.stop()

    def document(self, supplier: dict, doc_type: str, content_type: str, note: str = "") -> bytes:
        doc = content(supplier, doc_type)
        if content_type == "application/pdf":
            return pdf(doc, note)
        self._page.set_content(markup(doc, note))
        return self._page.screenshot(type="png") if content_type == "image/png" else self._page.screenshot(type="jpeg", quality=82)
