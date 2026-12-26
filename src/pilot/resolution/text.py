"""Generic, domain-agnostic text matching. No fixture-specific vocabulary lives here."""
from __future__ import annotations

import re
import unicodedata

from rapidfuzz import fuzz

STOP = {"the", "a", "an", "of", "to", "your", "please", "new", "enter", "field", "input", "for", "and", "this", "that", "in", "on", "by", "with", "my", "our", "click", "press"}
_SUFFIX = ("ations", "ation", "ings", "ing", "ions", "ion", "ers", "er", "ed", "es", "s")
# Generic high-consequence verbs. A candidate carrying one of these that the workflow author did NOT authorise is never auto-selected.
DANGER = {"delete", "remov", "discard", "cancel", "reject", "void", "refund", "archiv", "deactivat", "approv", "reset", "clear", "revok", "terminat", "purg", "wipe", "destroy", "disabl", "suspend", "block", "unsubscrib"}


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]+", " ", s)).strip()


def stem(t: str) -> str:
    for suf in _SUFFIX:
        if t.endswith(suf) and len(t) - len(suf) >= 3: return t[: -len(suf)]
    return t


def toks(s: str) -> list[str]:
    return [stem(t) for t in norm(s).split() if t not in STOP]


def lex(a: str, b: str) -> float:
    """Lexical similarity in [0,1]: mean of fuzzy token-set ratio and stemmed-token Jaccard. An evidence score, NOT a probability."""
    na, nb = norm(a), norm(b)
    if not na or not nb: return 0.0
    if na == nb: return 1.0
    ta, tb = set(toks(a)), set(toks(b))
    jac = len(ta & tb) / len(ta | tb) if ta and tb else 0.0
    return 0.5 * fuzz.token_set_ratio(na, nb) / 100 + 0.5 * jac


def coverage(ref: str, cand: str, thr: float = 0.85, w: dict | None = None) -> float:
    """Weighted fraction of the reference's content stems present (fuzzily) in the candidate text. `w` = per-stem weights (see token_weights); default uniform."""
    tr = toks(ref); tc = toks(cand)
    if not tr or not tc: return 0.0
    wt = lambda t: (w or {}).get(t, 1.0)
    tot = sum(wt(r) for r in tr)
    hit = sum(wt(r) for r in tr if any(r == c or fuzz.ratio(r, c) / 100 >= thr for c in tc))
    return hit / tot if tot else 0.0


def token_weights(label_sets: list[list[str]], refs: list[str]) -> dict:
    """Page-adaptive IDF: stems shared by many candidates' labels are generic ('name', 'customer') and weigh little; stems the page never uses weigh most.
    Domain-agnostic: computed from the current observation only."""
    import math
    N = max(1, len(label_sets)); df: dict[str, int] = {}
    for ls in label_sets:
        for t in {t for lab in ls for t in toks(lab)}: df[t] = df.get(t, 0) + 1
    out = {}
    for r in refs:
        for t in toks(r): out[t] = 0.4 + math.log((N + 1) / (df.get(t, 0) + 1)) / math.log(N + 1) * 1.2
    return out


# Generic UI verb classes (English). A candidate whose verb class contradicts the authorised action's class is never auto-selected. This is a *small closed lexicon of common
# interface verbs*, not a per-label synonym list; terms outside it carry no class and fall back to lexical + structural evidence only (documented limitation).
# SENSITIVE verbs are detected anywhere in a label; the others only as the label's leading verb (nouns such as "registration" must not look like the verb "register").
SENSITIVE = {"DELETE": ("delet", "remov", "eras", "destroy", "purg", "wipe", "trash"), "APPROVE": ("approv", "authoris", "authoriz", "endors", "sign off")}
LEADING = {"CREATE": ("regist", "creat", "add", "enrol", "enroll", "sign", "complete", "finish", "submit", "new"),
           "CANCEL": ("cancel", "abort", "dismiss", "exit", "back", "close", "discard", "return", "leave"), "RESET": ("reset", "clear", "restart", "start"), "DRAFT": ("draft", "later")}
REVIEW_PHRASES = ("for approval", "for review", "request approval", "request review", "to an approver", "to approver", "send for", "submit for", "needs approval")
SENSITIVE_CLASSES = {"DELETE", "APPROVE", "REQUEST_REVIEW", "CANCEL", "RESET"}


def verb_classes(s: str) -> set[str]:
    n = " " + norm(s) + " "; out: set[str] = set()
    if any(ph in n for ph in REVIEW_PHRASES):
        out.add("REQUEST_REVIEW")
        for ph in REVIEW_PHRASES: n = n.replace(ph, " ")
        n = n.replace("approver", " ").replace("approval", " ").replace("review", " ")
    words = n.split()
    if " draft" in n or "save for later" in n or "save as draft" in n or "as draft" in n: out.add("DRAFT")
    for cls, keys in SENSITIVE.items():
        if any(w.startswith(k) for w in words for k in keys): out.add(cls)
    lead = words[0] if words else ""
    if "DRAFT" not in out:
        for cls, keys in LEADING.items():
            if any(lead.startswith(k) for k in keys): out.add(cls)
    return out
