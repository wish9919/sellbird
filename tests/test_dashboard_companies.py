"""The Companies tab: fit and status on /api/companies, one company's
profile card, and the company register download."""

import asyncio
import sqlite3
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import sellbird.config as sellbird_config
import sellbird.dashboard as dash
from sellbird.signals import seed_signal_catalog
from sellbird.state import StateManager

ORIGIN = "http://127.0.0.1:5555"
CONFIG = SimpleNamespace(
    icp=SimpleNamespace(industries=["forging company"], titles=["Managing Director"],
                        hiring_signals=["Forklift Operator"]),
    compliance=SimpleNamespace(do_not_contact=["blocked.example"]),
)


@pytest.fixture
def env(tmp_path, monkeypatch):
    (tmp_path / "data").mkdir()
    db = tmp_path / "data" / "sellbird.db"
    monkeypatch.setattr(dash, "ENV_FILE", tmp_path / ".env")
    monkeypatch.setattr(dash, "DB_PATH", db)
    monkeypatch.setattr(dash, "PID_FILE", tmp_path / "data" / "sellbird.pid")
    monkeypatch.setattr(dash, "LOG_FILE", tmp_path / "data" / "sellbird.log")
    monkeypatch.setattr(sellbird_config, "load_config", lambda *a, **k: CONFIG)
    dash.token_store.configure(tmp_path / "data" / "dashboard-token")

    async def _init():
        state = StateManager(db_path=str(db))
        await state.init_db()
        await seed_signal_catalog(state)
    asyncio.run(_init())
    with sqlite3.connect(db) as c:
        c.executemany(
            "INSERT INTO companies (id, name, domain, website, industry, location, source, source_url, phone) "
            "VALUES (?, ?, ?, ?, ?, ?, 'discover:test', ?, ?)",
            [("c1", "Acme Forge", "acme.example", "https://acme.example", "forging company",
              "Springfield", "https://search.example/r1", "+1 555 0100"),
             ("c2", "Quiet Mill", "quiet.example", "", "magazine", "Springfield", "", ""),
             ("c3", "Blocked Co", "blocked.example", "", "forging company", "Springfield", "", "")])
        c.execute("INSERT INTO prospects (id, company_id, first_name, last_name, title, email, "
                  "email_status, status, company) VALUES ('p1', 'c1', 'Nora', 'Vale', 'Managing Director', "
                  "'nora@acme.example', 'verified', 'new', 'Acme Forge')")
        c.execute("INSERT INTO prospects (id, company_id, first_name, email, status, company, phone) "
                  "VALUES ('p2', '', 'Lone', 'lone@solo.example', 'new', 'Solo Ltd', '555 0199')")
        c.execute("INSERT INTO observations (id, company_id, prospect_id, signal_code, value_text, "
                  "evidence_url) VALUES ('o1', 'c1', '', 'HIRING_ROLE', 'Forklift Operator', "
                  "'https://acme.example/careers')")
    return {"token": dash.token_store.get()}


@pytest.fixture
def client(env):
    with TestClient(dash.app, base_url=ORIGIN,
                    headers={"Authorization": f"Bearer {env['token']}"}) as c:
        yield c


def test_companies_carry_fit_and_status_best_fit_first(client):
    rows = client.get("/api/companies").json()
    assert [r["id"] for r in rows] == ["c1", "c2", "c3"]
    acme = rows[0]
    assert acme["fit"] == 100
    assert "hiring: forklift operator" in acme["fit_reasons"]
    assert acme["register_status"] == "Ready"
    assert rows[2]["register_status"] == "Excluded" and rows[2]["fit"] == 0


def test_profile_has_register_row_and_observations(client):
    data = client.get("/api/companies/c1/profile").json()
    assert data["company"]["domain"] == "acme.example"
    assert data["register"]["status"] == "Ready"
    assert data["register"]["why_selected"].startswith("Found via discover:test; sector: forging company")
    assert [o["signal_code"] for o in data["observations"]] == ["HIRING_ROLE"]
    assert client.get("/api/companies/nope/profile").status_code == 404


def test_register_csv_lists_every_company(client):
    resp = client.get("/api/export/companies.csv")
    assert resp.status_code == 200
    assert "company-register.csv" in resp.headers["content-disposition"]
    lines = resp.text.lstrip("﻿").splitlines()
    assert lines[0].startswith("company,website,phone,sector,area,fit,why_selected,status")
    assert "+1 555 0100" in resp.text
    assert len(lines) == 4
    assert "Quiet Mill" in resp.text and "Not processed yet" in resp.text


def test_best_fit_first_across_more_than_the_page_cap(client, monkeypatch):
    monkeypatch.setattr(dash, "COMPANIES_TAB_LIMIT", 2)
    rows = client.get("/api/companies").json()
    assert [r["id"] for r in rows] == ["c1", "c2"]


def test_register_export_failure_is_an_error(client, monkeypatch):
    import sellbird.register as register

    async def broken(*a, **k):
        raise RuntimeError("boom")
    monkeypatch.setattr(register, "build_register", broken)
    assert client.get("/api/export/companies.csv").status_code == 500


def test_companies_carry_their_phone(client):
    rows = {r["id"]: r for r in client.get("/api/companies").json()}
    assert rows["c1"]["phone"] == "+1 555 0100"
    assert rows["c2"]["phone"] == ""


def test_contacts_link_to_their_company_and_its_phone(client):
    rows = {r["id"]: r for r in client.get("/api/prospects").json()}
    assert rows["p1"]["company_id"] == "c1"
    assert rows["p1"]["company_phone"] == "+1 555 0100"
    # No company on file: nothing to link and no office number, but their own phone stays.
    assert rows["p2"]["company_phone"] == "" and rows["p2"]["phone"] == "555 0199"


def test_company_contacts_list_only_that_company(client):
    rows = client.get("/api/companies/c1/contacts").json()
    assert [r["id"] for r in rows] == ["p1"]
    assert client.get("/api/companies/c2/contacts").json() == []


def test_conversations_carry_the_company_id(client, env):
    with sqlite3.connect(dash.DB_PATH) as c:
        c.execute("INSERT INTO conversations (id, prospect_id, status, stage, thread_json) "
                  "VALUES ('v1', 'p1', 'open', 'engaged', '[]')")
    rows = client.get("/api/conversations").json()
    assert rows[0]["company_id"] == "c1" and rows[0]["company"] == "Acme Forge"


def test_outbox_context_has_company_link_and_phones(env):
    async def run():
        return await dash._with_context([{"prospect_id": "p1", "campaign_id": ""}])
    item = asyncio.run(run())[0]
    assert item["context"]["company_id"] == "c1"
    assert item["context"]["company_phone"] == "+1 555 0100"
    assert item["context"]["phone"] == ""


def test_call_list_export(client):
    resp = client.get("/api/export/companies.csv?sort=booking&phone_only=true")
    assert resp.status_code == 200
    assert "call-list.csv" in resp.headers["content-disposition"]
    lines = resp.text.lstrip("\ufeff").splitlines()
    assert len(lines) == 2 and "Acme Forge" in lines[1]     # only Acme has a phone
    assert client.get("/api/export/companies.csv?sort=nonsense").status_code == 400


def test_outbox_preview_is_the_html_as_sent(client, env, tmp_path, monkeypatch):
    import struct, zlib
    from sellbird.config import ComplianceConfig, SignatureConfig

    def png():
        def chunk(kind, data):
            return (struct.pack(">I", len(data)) + kind + data
                    + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))
        return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 1, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(b"\x00" + b"\xff" * 6)) + chunk(b"IEND", b""))
    logo = tmp_path / "logo.png"
    logo.write_bytes(png())
    cfg = SimpleNamespace(
        persona=SimpleNamespace(company="Acme"),
        channels=SimpleNamespace(email=SimpleNamespace(signature=SignatureConfig(
            logo=str(logo), lines=["Sam Tester", "https://acme.example"]))),
        compliance=ComplianceConfig(opt_out_line="Not interested? Just say so."))
    monkeypatch.setattr(sellbird_config, "load_config", lambda *a, **k: cfg)
    with sqlite3.connect(dash.DB_PATH) as c:
        c.execute("INSERT INTO outbox (id, prospect_id, to_email, subject, body, send_at, status, kind, step) "
                  "VALUES ('x1', 'p1', 'nora@acme.example', 'hi', 'Hi Nora,\n\nA note.\n\nSam', "
                  "'2026-01-01', 'pending_review', 'sequence', 1)")
    html = client.get("/api/outbox/x1/preview").json()["html"]
    assert "data:image/png;base64," in html and "cid:" not in html
    assert html.index("A note.") < html.index("Sam Tester") < html.index("Not interested?")
    assert client.get("/api/outbox").json()["branded"] is True
    assert client.get("/api/outbox/nope/preview").status_code == 404
    cfg.channels.email.signature = SignatureConfig()
    assert client.get("/api/outbox/x1/preview").json() == {"html": ""}


def test_outbox_preview_shows_a_signature_card(client, env, tmp_path, monkeypatch):
    from sellbird.config import ComplianceConfig, SignatureConfig
    card = tmp_path / "card.html"
    card.write_text('<table><tr><td><img src="https://acme.example/sam.jpg">Sam Tester</td></tr>'
                    '</table>{{footer}}', encoding="utf-8")
    cfg = SimpleNamespace(
        persona=SimpleNamespace(company="Acme"),
        channels=SimpleNamespace(email=SimpleNamespace(signature=SignatureConfig(
            html_file=str(card), lines=["Sam Tester", "acme.example"]))),
        compliance=ComplianceConfig(opt_out_line="Not interested? Just say so."))
    monkeypatch.setattr(sellbird_config, "load_config", lambda *a, **k: cfg)
    with sqlite3.connect(dash.DB_PATH) as c:
        c.execute("INSERT INTO outbox (id, prospect_id, to_email, subject, body, send_at, status, kind, step) "
                  "VALUES ('x2', 'p1', 'nora@acme.example', 'hi', 'Hi Nora,\n\nA note.\n\nSam', "
                  "'2026-01-01', 'pending_review', 'sequence', 1)")
    html = client.get("/api/outbox/x2/preview").json()["html"]
    assert html.index("A note.") < html.index("sam.jpg") < html.index("Not interested?")
    assert client.get("/api/outbox").json()["branded"] is True
