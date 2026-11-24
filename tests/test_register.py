"""The company register: every company, why it fits, why it wasn't contacted."""

from types import SimpleNamespace

import pytest

from sellbird.register import build_register, company_status, to_csv

CO = {"id": "c1", "name": "Acme Forge", "domain": "acme.example", "industry": "forging company",
      "location": "Springfield", "website": "https://acme.example", "created_at": "2026-01-02 10:00",
      "source": "osm"}


def p(email_status="verified", status="new", first="Nora", title="Managing Director"):
    return {"company_id": "c1", "first_name": first, "last_name": "Vale", "title": title,
            "email": "nora@acme.example", "email_status": email_status, "status": status}


@pytest.mark.parametrize("prospects,outbox,expect", [
    ([p()], [{"status": "sent"}], "Emailed"),
    ([p(status="replied")], [], "Replied"),
    ([p()], [{"status": "approved", "send_at": "2026-01-05T04:00"}], "Approved"),
    ([p()], [{"status": "pending_review"}], "Draft waiting"),
    ([p()], [], "Ready"),
    ([p("risky")], [], "Not contacted"),
    ([p("invalid")], [], "Not contacted"),
    ([p(status="lost")], [], "Not contacted"),
])
def test_status_follows_what_sellbird_did(prospects, outbox, expect):
    assert company_status(CO, prospects, outbox, [], [])[0] == expect


def test_reasons_say_why_nothing_went_out():
    assert "risky" in company_status(CO, [p("risky")], [], [], [])[1]
    assert "no valid email" in company_status(CO, [p("guess")], [], [], [])[1]
    form = [{"signal_code": "CONTACT_FORM_URL", "value_text": "https://acme.example/contact"}]
    why = company_status({**CO, "prospects_checked_at": "x"}, [], [], form, [])[1]
    assert "no named person" in why and "Contact form available" in why
    assert company_status(CO, [], [], [], [])[0] == "Not processed yet"


def test_risky_is_ready_when_you_send_to_risky():
    assert company_status(CO, [p("risky")], [], [], [], send_to_risky=True)[0] == "Ready"
    assert company_status(CO, [p("risky")], [], [], [])[0] == "Not contacted"


def test_an_opt_out_is_not_shown_as_emailed():
    status, why = company_status(CO, [p(status="opted_out")], [{"status": "sent"}], [], [])
    assert status == "Opted out" and "asked not to be emailed" in why


def test_do_not_contact_says_only_what_it_knows():
    assert company_status(CO, [], [], [], ["acme.example"])[1] == "On your do-not-contact list"


@pytest.mark.asyncio
async def test_register_reads_the_live_do_not_contact_list(monkeypatch):
    import sellbird.register as register
    monkeypatch.setattr(register, "live_do_not_contact", lambda config: ["acme.example"])
    from sellbird.config import ComplianceConfig
    config = SimpleNamespace(
        icp=SimpleNamespace(industries=[], titles=[], hiring_signals=[]),
        compliance=ComplianceConfig())

    async def query_db(sql, params=()):
        return [CO] if "FROM companies" in sql else []

    row = (await build_register(query_db, config))[0]
    assert row["status"] == "Excluded" and row["fit"] == 0


@pytest.mark.parametrize("closed", ["rejected", "failed", "cancelled"])
def test_a_queued_contact_whose_drafts_were_stopped_is_not_ready(closed):
    status, why = company_status(CO, [p(status="queued")], [{"status": closed}], [], [])
    assert status == "Not contacted" and "rejected or blocked" in why


def test_write_failed_says_so():
    status, why = company_status(CO, [p(status="write_failed")], [], [], [])
    assert status == "Not contacted" and "draft" in why.lower() and "not relevant" not in why


def test_every_contact_on_the_do_not_contact_list_is_excluded():
    assert company_status(CO, [p()], [], [], ["nora@acme.example"])[0] == "Excluded"
    gmail = {**CO, "domain": ""}
    person = {**p(), "email": "jo@gmail.example"}
    assert company_status(gmail, [person], [], [], ["gmail.example"])[0] == "Excluded"


def test_do_not_contact_is_excluded_first():
    assert company_status(CO, [p()], [{"status": "sent"}], [], ["acme.example"])[0] == "Excluded"


@pytest.mark.asyncio
async def test_register_keeps_companies_without_contacts_and_is_spreadsheet_safe():
    config = SimpleNamespace(
        icp=SimpleNamespace(industries=["forging company"], titles=["Managing Director"], hiring_signals=[]),
        compliance=SimpleNamespace(do_not_contact=[]))
    other = {**CO, "id": "c2", "name": "=HYPERLINK(\"x\")", "domain": "beta.example", "website": ""}

    async def query_db(sql, params=()):
        if "FROM companies" in sql:
            return [CO, other]
        if "FROM prospects" in sql:
            return [p()]
        return []

    rows = await build_register(query_db, config)
    assert [r["company"] for r in rows] == ["Acme Forge", "=HYPERLINK(\"x\")"]  # best fit first
    assert rows[0]["why_selected"].startswith("Found via osm; sector: forging company")
    assert rows[1]["status"] == "Not processed yet" and rows[1]["website"] == "https://beta.example"
    assert "'=HYPERLINK" in to_csv(rows)


def test_cli_writes_the_register(tmp_path, monkeypatch, capsys):
    import asyncio
    import sqlite3

    import sellbird.config as sellbird_config
    import sellbird.state as sellbird_state
    from sellbird.cli import cmd_companies
    from sellbird.state import StateManager

    db = tmp_path / "sellbird.db"
    asyncio.run(StateManager(db_path=str(db)).init_db())
    with sqlite3.connect(db) as c:
        c.execute("INSERT INTO companies (id, name, domain, industry, location) "
                  "VALUES ('c1', 'Acme Forge', 'acme.example', 'forging company', 'Springfield')")
    monkeypatch.setattr(sellbird_state, "DB_PATH", db)
    monkeypatch.setattr(sellbird_config, "load_config", lambda *a, **k: SimpleNamespace(
        icp=SimpleNamespace(industries=["forging company"], titles=[], hiring_signals=[]),
        compliance=SimpleNamespace(do_not_contact=[])))
    out = tmp_path / "register.csv"
    cmd_companies(SimpleNamespace(out=str(out)))
    text = out.read_text(encoding="utf-8-sig")
    assert "Acme Forge" in text and text.startswith("company,website")
    assert "1 companies" in capsys.readouterr().out


def test_cli_without_a_database_says_so(tmp_path, monkeypatch, capsys):
    import sellbird.state as sellbird_state
    from sellbird.cli import cmd_companies

    monkeypatch.setattr(sellbird_state, "DB_PATH", tmp_path / "missing.db")
    cmd_companies(SimpleNamespace(out=str(tmp_path / "x.csv")))
    assert "No database yet" in capsys.readouterr().out
    assert not (tmp_path / "x.csv").exists()


@pytest.mark.asyncio
async def test_register_carries_company_and_contact_phones():
    config = SimpleNamespace(
        icp=SimpleNamespace(industries=["forging company"], titles=[], hiring_signals=[]),
        compliance=SimpleNamespace(do_not_contact=[]))

    async def query_db(sql, params=()):
        if "FROM companies" in sql:
            return [{**CO, "phone": "+1 555 0100"}]
        if "FROM prospects" in sql:
            return [{**p(), "phone": "555 0123"}]
        return []

    row = (await build_register(query_db, config))[0]
    assert row["phone"] == "+1 555 0100"
    assert "nora@acme.example [verified], 555 0123" in row["contacts"]
    assert "phone" in to_csv([row]).splitlines()[0].split(",")


# ── Signal columns, call-list sort and phone filter ──

def _run(coro):
    import asyncio
    return asyncio.run(coro)


def _register_db(tmp_path, confirm):
    import asyncio
    import sqlite3

    from sellbird.signals import seed_signal_catalog
    from sellbird.state import StateManager

    db = tmp_path / "sellbird.db"

    async def init():
        state = StateManager(db_path=str(db))
        await state.init_db()
        await seed_signal_catalog(state)
    asyncio.run(init())
    with sqlite3.connect(db) as c:
        c.execute(f"UPDATE signal_codes SET status = 'confirmed' WHERE code IN ({','.join('?' for _ in confirm)})",
                  confirm)
        c.executemany(
            "INSERT INTO companies (id, name, domain, website, industry, location, phone) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [("c1", "Shine One", "one.example", "https://one.example", "car detailing", "Springfield", "+1 555 0101"),
             ("c2", "Shine Two", "", "", "car detailing", "Shelbyville", "+1 555 0102"),
             ("c3", "Shine Three", "three.example", "https://three.example", "car detailing", "Springfield", ""),
             ("c4", "Shine Four", "four.example", "https://four.example", "car detailing", "Ogdenville", "+1 555 0104")])
        obs = [
            # c1: booking found, many reviews, two map ranks (best wins), an older rating replaced.
            ("c1", "NO_ONLINE_BOOKING", 0, "", "2026-01-01", "r1"),
            ("c1", "REVIEW_COUNT", 120, "", "2026-01-01", "r1"),
            ("c1", "REVIEW_RATING", 4.1, "", "2026-01-01", "r1"),
            ("c1", "REVIEW_RATING", 4.8, "", "2026-02-01", "r2"),
            ("c1", "MAPS_RANK", 7, "car detailing Springfield", "2026-01-01", "r1"),
            ("c1", "MAPS_RANK", 3, "mobile detailing Springfield", "2026-01-01", "r1"),
            ("c1", "TECH_STACK", None, "WordPress", "2026-01-01", "r1"),
            ("c1", "TECH_STACK", None, "Google Analytics", "2026-01-01", "r1"),
            ("c1", "RUNNING_GOOGLE_ADS", 1, "", "2026-01-01", "r1"),
            ("c1", "UNCLAIMED_LISTING", 0, "", "2026-01-01", "r1"),
            ("c1", "NO_SCHEMA_MARKUP", 1, "", "2026-01-01", "r1"),
            # c2: no website, few reviews.
            ("c2", "NO_WEBSITE", 1, "", "2026-01-01", "r1"),
            ("c2", "REVIEW_COUNT", 9, "", "2026-01-01", "r1"),
            # c4: no booking found, more reviews than c2.
            ("c4", "NO_ONLINE_BOOKING", 1, "", "2026-01-01", "r1"),
            ("c4", "REVIEW_COUNT", 40, "", "2026-01-01", "r1"),
        ]
        c.executemany(
            "INSERT INTO observations (id, company_id, prospect_id, signal_code, value_num, value_text, "
            "observed_at, run_id) VALUES (?, ?, '', ?, ?, ?, ?, ?)",
            [(f"o{i}", *o) for i, o in enumerate(obs)])
        c.executemany(
            "INSERT INTO prospects (id, company_id, first_name, last_name, title, email, email_status, "
            "status, score) VALUES (?, 'c1', ?, 'Tester', ?, ?, ?, ?, ?)",
            [("p1", "Sam", "Manager", "sam@one.example", "guess", "new", 60),
             ("p2", "Alex", "Owner", "alex@one.example", "verified", "new", 90),
             ("p3", "Kim", "Owner", "kim@one.example", "verified", "opted_out", 99)])
    return db


_ALL = ["MAPS_RANK", "REVIEW_RATING", "REVIEW_COUNT", "NO_WEBSITE", "NO_ONLINE_BOOKING",
        "UNCLAIMED_LISTING", "TECH_STACK", "RUNNING_GOOGLE_ADS", "NO_SCHEMA_MARKUP"]
_CFG = SimpleNamespace(icp=SimpleNamespace(industries=["car detailing"], titles=["Owner"], hiring_signals=[]),
                       compliance=SimpleNamespace(do_not_contact=[]))


def test_confirmed_signals_become_columns(tmp_path):
    from sellbird.register import sqlite_query
    db = _register_db(tmp_path, _ALL)
    rows = {r["id"]: r for r in _run(build_register(sqlite_query(db), _CFG))}
    one = rows["c1"]
    assert (one["best_map_rank"], one["map_rank_phrase"]) == (3, "mobile detailing Springfield")
    assert (one["rating"], one["reviews"]) == (4.8, 120)
    assert one["online_booking"] == "found"
    assert one["site_platform"] == "WordPress; Google Analytics"
    assert one["runs_ads"] == "Google" and one["unclaimed_listing"] == "no"
    assert one["no_schema_markup"] == "yes"          # generic: no code needed for it
    assert (one["top_contact"], one["top_contact_title"], one["top_contact_email"], one["email_status"]) == \
        ("Alex Tester", "Owner", "alex@one.example", "verified")   # opted-out contact skipped
    assert rows["c2"]["online_booking"] == "no website"
    assert rows["c3"]["online_booking"] == "not checked"
    assert rows["c4"]["online_booking"] == "none found"

    header = to_csv(list(rows.values())).splitlines()[0].split(",")
    for col in ("best_map_rank", "map_rank_phrase", "rating", "reviews", "online_booking",
                "unclaimed_listing", "site_platform", "runs_ads", "no_schema_markup",
                "top_contact", "top_contact_email", "contacts", "phone"):
        assert col in header
    assert header.count("online_booking") == 1 and header.count("runs_ads") == 1


def test_unconfirmed_signals_add_no_columns(tmp_path):
    from sellbird.register import COLUMNS, sqlite_query
    db = _register_db(tmp_path, ["REVIEW_COUNT"])
    rows = _run(build_register(sqlite_query(db), _CFG))
    assert to_csv(rows).splitlines()[0].split(",") == COLUMNS + ["reviews"]


def test_call_list_sort_and_phone_only(tmp_path):
    from sellbird.register import sqlite_query
    db = _register_db(tmp_path, _ALL)
    rows = _run(build_register(sqlite_query(db), _CFG, sort="booking", phone_only=True))
    # No booking / no website first (more reviews first), then the rest; c3 has no phone.
    assert [r["id"] for r in rows] == ["c4", "c2", "c1"]
    with pytest.raises(ValueError):
        _run(build_register(sqlite_query(db), _CFG, sort="nonsense"))


def test_cli_call_list(tmp_path, monkeypatch, capsys):
    import sellbird.config as sellbird_config
    import sellbird.state as sellbird_state
    from sellbird.cli import cmd_companies
    db = _register_db(tmp_path, _ALL)
    monkeypatch.setattr(sellbird_state, "DB_PATH", db)
    monkeypatch.setattr(sellbird_config, "load_config", lambda *a, **k: _CFG)
    out = tmp_path / "calls.csv"
    cmd_companies(SimpleNamespace(out=str(out), sort="booking", phone_only=True))
    lines = out.read_text(encoding="utf-8-sig").splitlines()
    assert len(lines) == 4 and lines[1].startswith("Shine Four,")
    assert "3 companies with a phone number" in capsys.readouterr().out
