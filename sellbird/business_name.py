"""What to call a business in an email: one name, the same everywhere.

Businesses found on maps arrive with the listing's title as their name,
tagline and all ("Acme Tint | Ceramic Coating Experts"), and the business
often trades under a shorter form of it on its own site. The Writer's first
email, the subject line and the {{company}} merge in the follow-ups all use
``business_name``, so one email never says "Acme Detailing" and the next
"Acme Mobile Detailing".
"""

import re
from itertools import combinations

# A listing title's tagline starts after one of these: "Acme Tint | ...",
# "Acme Detailing - Premium Car Care in Springfield".
_LISTING_SEPARATOR = re.compile(r"\s+(\||-|–|—)\s+")


def display_company(name: str) -> str:
    """The listing title without its tagline. It stops at a " | ", or at a
    dash followed by three or more words; "Smith - Jones Plumbing" stays
    whole."""
    name = " ".join((name or "").split())
    parts = _LISTING_SEPARATOR.split(name)   # name, separator, name, separator, ...
    short = parts[0]
    for i in range(1, len(parts) - 1, 2):
        separator, segment = parts[i], parts[i + 1]
        if separator == "|" or len(segment.split()) >= 3:
            break
        short += f" {separator} {segment}"
    return short if len(short) >= 3 else name


def _uses(phrase: str, text: str) -> int:
    """How often ``text`` names ``phrase``, as written (capitals and all)."""
    return len(re.findall(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", text))


def business_name(listed: str, said: str = "") -> str:
    """The name to use for a business everywhere: the listing title without
    its tagline, or a shorter form of it that ``said`` (what the business's
    own site says about itself) clearly uses instead: written exactly so at
    least twice, while the longer name never appears.

    A shorter form keeps the first word and at least two words, so "Acme
    Mobile Car Detailing" may become "Acme Car Detailing", never "Acme"."""
    name = display_company(listed)
    words = name.split()
    said = " ".join((said or "").split())
    if len(words) < 3 or not said or _uses(name, said):
        return name
    for size in range(len(words) - 1, 1, -1):          # longest first
        for kept in combinations(range(1, len(words)), size - 1):
            shorter = " ".join([words[0], *(words[i] for i in kept)])
            if _uses(shorter, said) >= 2:
                return shorter
    return name


def use_name(text: str, name: str, listed: str = "") -> str:
    """``text`` calling the business ``name`` throughout: the listing title,
    and its cleaned form, replaced by it, and ``name`` itself written in its
    own capitals ("deposits for detail x" -> "deposits for Detail X")."""
    if not name or not text:
        return text
    variants = {v for v in (listed, display_company(listed), name) if v and len(v) >= 3}
    for variant in sorted(variants, key=len, reverse=True):
        text = re.sub(r"(?<!\w)" + re.escape(variant) + r"(?!\w)", lambda _m: name, text,
                      flags=re.IGNORECASE)
    return text
