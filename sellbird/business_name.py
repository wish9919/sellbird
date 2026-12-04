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


# A short name never ends on one of these: "Acme Mobile" or "Tint a Car" read
# as cut off, not as a name.
_NO_ENDING = {"mobile", "car", "cars", "auto", "the", "and", "of", "a", "an", "my", "your"}


def _alnum(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def _domain_label(domain: str) -> str:
    """The name part of a domain: "www.acmetint.com.au" -> "acmetint"."""
    host = (domain or "").lower().strip().removeprefix("https://").removeprefix("http://")
    host = host.split("/")[0].removeprefix("www.")
    return _alnum(host.split(".")[0]) if host else ""


def _from_domain(words: list[str], domain: str) -> str:
    """The longest leading run of ``words`` (two words at least, and shorter
    than all of them) that the domain spells out: "Acme Tint Ceramic Coating
    Springfield" on acmetintstudio.example is "Acme Tint". "" when none is."""
    label = _domain_label(domain)
    if not label or _alnum("".join(words)) in label:
        return ""   # the domain spells the whole name: nothing to shorten
    for size in range(len(words) - 1, 1, -1):
        lead = words[:size]
        if len(_alnum("".join(lead))) >= 4 and _alnum("".join(lead)) in label \
                and _alnum(lead[-1]) and _alnum(lead[-1]) not in _NO_ENDING:
            return " ".join(lead).rstrip(" &,-")
    return ""


def business_name(listed: str, said: str = "", domain: str = "") -> str:
    """The name to use for a business everywhere: the listing title without
    its tagline, or a shorter form of it the business clearly trades under:

    - one its own site (``said``) writes exactly so at least twice, while the
      longer name never appears; or
    - the leading words of the name that its own web domain spells out
      ("Acme Tint Ceramic Coating Springfield" on acmetint.example is
      "Acme Tint"), when the site doesn't use the longer name.

    A shorter form keeps the first word and at least two words, so "Acme
    Mobile Car Detailing" may become "Acme Car Detailing", never "Acme"."""
    name = display_company(listed)
    words = name.split()
    said = " ".join((said or "").split())
    if len(words) < 3 or (said and _uses(name, said)):
        return name
    if not said:
        return _from_domain(words, domain) or name
    for size in range(len(words) - 1, 1, -1):          # longest first
        for kept in combinations(range(1, len(words)), size - 1):
            shorter = " ".join([words[0], *(words[i] for i in kept)])
            if _uses(shorter, said) >= 2:
                return shorter
    return _from_domain(words, domain) or name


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
