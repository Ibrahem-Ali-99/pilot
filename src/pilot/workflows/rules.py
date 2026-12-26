"""Text and identity rules shared by the workflow definitions: any language, but never control characters or characters that reorder how
text is displayed, and never a value the target's screen cannot show back exactly."""
import re

_UNSAFE = r"\x00-\x1f\x7f-\x9f\u2028-\u202e\u2066-\u2069"


def printable(lo: int, hi: int) -> str:
    """No space at either end: a page does not show it, so a written value could not be verified against the source."""
    return rf"(?!\s)[^{_UNSAFE}]{{{lo},{hi}}}(?<!\s)"


# A business tax or registration number is not one format. What national schemes share: 5 to 20 letters or digits, at least three of them
# digits, optionally grouped by single spaces, dots, hyphens or slashes. Letters are A-Z plus N-tilde and ampersand (Mexican RFC); other
# alphabets are refused because lookalike characters would give one supplier two identities. A run of zeros is a placeholder.
_ID = "A-Za-z\u00d1\u00f10-9&"
TAX_ID = rf"(?=(?:[^0-9]*[0-9]){{3}})(?![^1-9A-Za-z]*$)(?=(?:[ ./\-]?[{_ID}]){{5,20}}$)[{_ID}](?:[ ./\-]?[{_ID}])*"
EMAIL = rf"[^@\s{_UNSAFE}]+@[^@\s{_UNSAFE}]+\.(?:[^\W\d_]{{2,}}|xn--[A-Za-z0-9\-]{{2,}})"
_VAT_PREFIX = {"GR": ("EL", "GR"), "CH": ("CHE", "CH")}


def identity_key(tax_id: str, country: str) -> str:
    """For comparing identities only; the value sent to a target is always the source's own. Case and grouping do not matter, and the
    country's own prefix is optional. Over-matching stops for human review; under-matching would register one supplier twice."""
    s = re.sub(r"[ .\-/]", "", tax_id).upper()
    for prefix in _VAT_PREFIX.get(country, (country,)):
        rest = s.removeprefix(prefix)
        if rest != s and len(rest) >= 5 and sum(c.isdigit() for c in rest) >= 3:
            s = rest; break
    return f"{country}:{s}"
