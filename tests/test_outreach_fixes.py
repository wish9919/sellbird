"""The possessive merge: "{{company}}'s" for a name ending in s."""

from types import SimpleNamespace

from sellbird.agents.sender import Sender


def _render(text, company):
    s = Sender.__new__(Sender)
    prospect = SimpleNamespace(first_name="Dana", last_name="Lee", company=company,
                               title="", personalization_notes="",
                               is_company_inbox=False)
    return s._render(text, prospect)


# ── possessive merge ──

def test_possessive_for_company_ending_in_s():
    assert _render("in {{company}}'s voice", "Parkes Builders") == "in Parkes Builders' voice"


def test_possessive_for_other_companies_unchanged():
    assert _render("in {{company}}'s voice", "Acme Dental") == "in Acme Dental's voice"


# ── {{company}} is the business's name, not its listing title ──

import pytest  # noqa: E402

from sellbird.agents.sender import display_company  # noqa: E402


@pytest.mark.parametrize("listed,name", [
    ("Acme Tint | Ceramic Coating Experts | Window Film", "Acme Tint"),
    ("Acme Detailing - Premium Car Care and Service Springfield", "Acme Detailing"),
    ("Acme X – Paint Protection Film (PPF) & Ceramic Coating", "Acme X"),
    ("Smith - Jones Plumbing", "Smith - Jones Plumbing"),
    ("Acme - Tint | Ceramic Coating Experts", "Acme - Tint"),
    ("Acme Roofing", "Acme Roofing"),
    ("A | Big Long Tagline Here", "A | Big Long Tagline Here"),
    ("", ""),
])
def test_a_listing_title_loses_its_tagline(listed, name):
    assert display_company(listed) == name


def test_the_merge_uses_the_short_name():
    assert _render("Hi {{company}} team", "Acme Tint | Ceramic Coating Experts") == "Hi Acme Tint team"
    assert _render("{{company}}'s bookings", "Acme Wraps | Vehicle Wrapping") == "Acme Wraps' bookings"
