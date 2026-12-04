"""One name for a business, everywhere an email names it.

A listing title carries a tagline, and a business often trades under a
shorter form of it on its own site. Email 1, its subject and the follow-ups'
{{company}} must all say the same name. Businesses here are invented."""

from types import SimpleNamespace

import pytest

from sellbird.business_name import business_name, display_company, use_name

SAID = ("Acme Car Detailing offers mobile car detailing in Springfield. On its homepage: "
        "Car Detailing in Springfield by Acme Car Detailing; Mobile Car Detailing Services")


@pytest.mark.parametrize("listed,said,name", [
    # the site clearly trades under a shorter form: written so twice, the long name never
    ("Acme Mobile Car Detailing", SAID, "Acme Car Detailing"),
    # once isn't clearly
    ("Acme Mobile Car Detailing", "Acme Car Detailing offers detailing.", "Acme Mobile Car Detailing"),
    # the site uses the full name too: keep it
    ("Acme Mobile Car Detailing", SAID + " Acme Mobile Car Detailing", "Acme Mobile Car Detailing"),
    # a generic lowercase phrase is not their name
    ("Acme Mobile Car Detailing", "acme car detailing, acme car detailing", "Acme Mobile Car Detailing"),
    # a two-word name is never cut to one word
    ("Acme Tint", "Acme does tint. Acme is local. Acme.", "Acme Tint"),
    # the tagline goes first, then the site's own form applies
    ("Acme Mobile Car Detailing | Springfield's Best", SAID, "Acme Car Detailing"),
    ("Acme X - Paint Protection Film (PPF) & Ceramic Coating", "", "Acme X"),
    ("", "", ""),
])
def test_the_name_to_use(listed, said, name):
    assert business_name(listed, said) == name


def test_a_shorter_form_keeps_the_first_word():
    said = "Mobile Car Detailing here. Mobile Car Detailing there."
    assert business_name("Acme Mobile Car Detailing", said) == "Acme Mobile Car Detailing"


@pytest.mark.parametrize("text,out", [
    ("deposits for acme x", "deposits for Acme X"),
    ("no-shows at ACME X", "no-shows at Acme X"),
    ("Hi Acme X - Paint Protection Film (PPF) & Ceramic Coating team,", "Hi Acme X team,"),
    ("deposits for acme xylophones", "deposits for acme xylophones"),   # another word
])
def test_use_name_writes_the_one_name_in_its_own_capitals(text, out):
    assert use_name(text, "Acme X", "Acme X - Paint Protection Film (PPF) & Ceramic Coating") == out


def test_use_name_replaces_the_longer_listing_form():
    text = "Hi Acme Mobile Car Detailing team, deposits for acme mobile car detailing"
    assert use_name(text, "Acme Car Detailing", "Acme Mobile Car Detailing") == \
        "Hi Acme Car Detailing team, deposits for Acme Car Detailing"
    assert use_name("anything", "", "Acme") == "anything"
    assert display_company("Acme Tint | Window Film") == "Acme Tint"


# ── the Sender's merge uses the same name ──


def test_company_merge_takes_the_name_the_first_email_used():
    from sellbird.agents.sender import Sender
    s = Sender.__new__(Sender)
    p = SimpleNamespace(first_name="", last_name="", company="Acme Mobile Car Detailing",
                        title="General inbox", personalization_notes="", is_company_inbox=True)
    assert s._render("Hi {{company}} team", p, "Acme Car Detailing") == "Hi Acme Car Detailing team"
    assert s._render("Hi {{company}} team", p) == "Hi Acme Mobile Car Detailing team"


@pytest.mark.asyncio
async def test_the_sender_reads_the_name_from_what_the_business_says(tmp_path):
    from sellbird.agents.sender import Sender
    from sellbird.models.company import Company
    from sellbird.state import StateManager
    state = StateManager(str(tmp_path / "s.db"))
    await state.init_db()
    cid = await state.add_company(Company(name="Acme Mobile Car Detailing", domain="acme.example",
                                          description=SAID))
    s = Sender.__new__(Sender)
    s.state = state
    p = SimpleNamespace(company="Acme Mobile Car Detailing", company_id=cid)
    assert await s._business_name(p) == "Acme Car Detailing"
    assert await s._business_name(SimpleNamespace(company="Acme Tint | Film", company_id="")) == "Acme Tint"


@pytest.mark.parametrize("listed,domain,name", [
    # the domain spells the leading words: that's the name they trade under
    ("Acme Shine Ceramic Coating Springfield", "acmeshinedetailing.example", "Acme Shine"),
    ("Acme Deal Tinting & Vehicle Paint Protection", "acmedealtinting.example", "Acme Deal Tinting"),
    # the domain spells the whole name: keep it whole
    ("Acme dark tint", "acmedarktint.example", "Acme dark tint"),
    ("Q Auto Salon", "qautosalon.example", "Q Auto Salon"),
    # never cut to a dangling generic word, or to one word
    ("Acme Mobile Car Detailing", "acmemobile.example", "Acme Mobile Car Detailing"),
    ("Mobile Car Wrap", "mobilecarwrap1.example", "Mobile Car Wrap"),
    ("Acme Detailing Springfield", "acme.example", "Acme Detailing Springfield"),
    # no domain: as before
    ("Acme Shine Ceramic Coating Springfield", "", "Acme Shine Ceramic Coating Springfield"),
])
def test_the_domain_says_which_shorter_name_they_use(listed, domain, name):
    assert business_name(listed, "", domain) == name


def test_the_site_using_the_full_name_beats_the_domain():
    assert business_name("Acme Shine Ceramic Coating Springfield",
                         "Acme Shine Ceramic Coating Springfield polishes cars.",
                         "acmeshine.example") == "Acme Shine Ceramic Coating Springfield"
