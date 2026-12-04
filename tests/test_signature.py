"""A logo under every email: loading it safely, the HTML around Sellbird's
text, the MIME layout for Gmail/SMTP, and the outbox holding when the logo
can't be used. Microsoft's Graph calls are tested in test_microsoft.py."""

import email
import email.policy
import struct
import zlib
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from sellbird.config import SignatureConfig
from sellbird.integrations import signature
from sellbird.integrations.signature import (
    MAX_LOGO_BYTES,
    SignatureError,
    load_signature,
    render_html,
    set_body,
    signature_problem,
)
from email.message import EmailMessage


def png(width=2, height=1) -> bytes:
    """A real (tiny, blank) PNG of the given size."""
    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))
    rows = b"".join(b"\x00" + b"\xff\xff\xff" * width for _ in range(height))
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def config(company="Acme", **settings):
    return SimpleNamespace(
        persona=SimpleNamespace(company=company),
        channels=SimpleNamespace(email=SimpleNamespace(signature=SignatureConfig(**settings))),
    )


@pytest.fixture
def logo(tmp_path):
    path = tmp_path / "logo.png"
    path.write_bytes(png(200, 100))
    return path


# ── loading ──


def test_no_logo_means_no_signature():
    assert load_signature(config()) is None
    assert load_signature(None) is None
    # Configs from before the setting existed have no signature attribute.
    assert load_signature(SimpleNamespace(channels=SimpleNamespace(email=SimpleNamespace()))) is None
    assert signature_problem(config()) == ""


def test_logo_is_read_with_its_size(logo):
    sig = load_signature(config(logo=str(logo), width=120))

    assert sig.mime == "image/png" and sig.data == logo.read_bytes()
    assert (sig.width, sig.height) == (120, 60)  # keeps the 2:1 shape
    assert sig.alt == "Acme"                     # persona.company by default
    assert sig.content_id.startswith("logo-")
    assert sig.content_id == load_signature(config(logo=str(logo))).content_id


def test_relative_logo_is_found_in_the_project_folder(tmp_path, monkeypatch):
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "brand.png").write_bytes(png())
    monkeypatch.setattr(signature, "PROJECT_ROOT", tmp_path)

    assert load_signature(config(logo="assets/brand.png")).filename == "brand.png"


def test_jpeg_and_gif_sizes_are_read(tmp_path):
    gif = tmp_path / "logo.gif"
    gif.write_bytes(b"GIF89a" + struct.pack("<HH", 300, 100) + b"\x00" * 20)
    # SOI, an APP0 segment to skip, then a baseline frame header (SOF0).
    jpeg = tmp_path / "logo.jpg"
    jpeg.write_bytes(b"\xff\xd8" + b"\xff\xe0" + struct.pack(">H", 4) + b"\x00\x00"
                     + b"\xff\xc0" + struct.pack(">HBHH", 11, 8, 50, 200) + b"\x00" * 12)

    assert load_signature(config(logo=str(gif), width=150)).height == 50
    sig = load_signature(config(logo=str(jpeg), width=100))
    assert sig.mime == "image/jpeg" and sig.height == 25


@pytest.mark.parametrize("make,why", [
    (lambda p: None, "not found"),
    (lambda p: p.write_text("not an image"), "isn't a PNG"),
    (lambda p: p.write_bytes(png() + b"\x00" * MAX_LOGO_BYTES), "keep it under"),
])
def test_unusable_logo_is_refused(tmp_path, make, why):
    path = tmp_path / "logo.png"
    make(path)

    with pytest.raises(SignatureError, match=why):
        load_signature(config(logo=str(path)))
    assert why in signature_problem(config(logo=str(path)))


@pytest.mark.parametrize("settings", [
    {"direction": "sideways"},
    {"width": 0},
    {"width": 5000},
    {"link": "javascript:alert(1)"},
    {"link": "https://acme.example/a b"},
])
def test_bad_settings_are_rejected(settings):
    with pytest.raises(ValidationError):
        SignatureConfig(**settings)


def test_settings_are_tidied():
    s = SignatureConfig(logo=None, direction=" RTL ", link=" https://acme.example ")
    assert (s.logo, s.direction, s.link) == ("", "rtl", "https://acme.example")


# ── HTML ──


def test_html_keeps_the_text_and_escapes_it(logo):
    body = "Hi Jane,\n\nWe noticed <b>your</b> studio & café.\nSecond line.\n\n\nThanks"
    out = render_html(body, load_signature(config(logo=str(logo))))

    assert "<b>your</b>" not in out
    assert "&lt;b&gt;your&lt;/b&gt; studio &amp; café.<br>\nSecond line." in out
    assert out.count('<p style="margin:0 0 1em 0">') == 3  # blank lines split paragraphs


def test_html_makes_web_addresses_clickable(logo):
    body = "Book here: https://acme.example/book?a=1&b=2. (or https://acme.example/faq)"
    out = render_html(body, load_signature(config(logo=str(logo))))

    assert '<a href="https://acme.example/book?a=1&amp;b=2">https://acme.example/book?a=1&amp;b=2</a>.' in out
    assert '(or <a href="https://acme.example/faq">https://acme.example/faq</a>)' in out


def test_html_logo_direction_and_link(logo):
    sig = load_signature(config(logo=str(logo), direction="rtl", alt="Acme logo",
                                link="https://acme.example"))
    out = render_html("שלום", sig)

    assert 'dir="rtl" style="direction:rtl;text-align:right"' in out
    assert (f'<a href="https://acme.example"><img src="cid:{sig.content_id}" width="120" '
            f'height="60" alt="Acme logo"') in out
    assert 'dir="auto"' in render_html("hi", load_signature(config(logo=str(logo))))


# ── MIME (Gmail, SMTP) ──


def test_mime_carries_plain_text_html_and_the_inline_logo(logo):
    sig = load_signature(config(logo=str(logo)))
    msg = EmailMessage()
    set_body(msg, "Hi Jane.\nThanks", sig)
    parsed = email.message_from_bytes(msg.as_bytes(), policy=email.policy.default)

    assert parsed.get_content_type() == "multipart/alternative"
    plain, related = parsed.get_payload()
    assert plain.get_content().strip() == "Hi Jane.\nThanks"
    assert related.get_content_type() == "multipart/related"
    html_part, image = related.get_payload()
    assert f'src="cid:{sig.content_id}"' in html_part.get_content()
    assert image.get_content_type() == "image/png"
    assert image["Content-ID"] == f"<{sig.content_id}>"
    assert image.get_content_disposition() == "inline"
    assert image.get_content() == logo.read_bytes()


def test_mime_without_signature_is_plain_text():
    msg = EmailMessage()
    set_body(msg, "Hi Jane.", None)
    assert msg.get_content_type() == "text/plain"


@pytest.mark.asyncio
async def test_smtp_sends_the_signed_message(logo, monkeypatch):
    from sellbird.integrations import smtp_mail
    sent = []
    async def fake_send(msg, **kwargs):
        sent.append(msg)
    monkeypatch.setattr(smtp_mail.aiosmtplib, "send", fake_send)
    cfg = config(logo=str(logo))
    cfg.persona = SimpleNamespace(name="Sam", email="sam@sender.example", company="Acme")
    env = SimpleNamespace(smtp_host="smtp.sender.example", smtp_port=587,
                          smtp_username="sam@sender.example", smtp_password="x")

    result = await smtp_mail.SmtpImapProvider(cfg, env).send_email("jane@acme.example", "hi", "Hi Jane.")

    assert result.ok and sent[0].get_content_type() == "multipart/alternative"


@pytest.mark.asyncio
async def test_gmail_sends_the_signed_message(logo):
    import base64
    from sellbird.integrations import gmail
    cfg = config(logo=str(logo))
    cfg.persona = SimpleNamespace(name="Sam", email="sam@sender.example", company="Acme")
    p = gmail.GmailProvider(cfg, SimpleNamespace())
    p._request = AsyncMock(side_effect=[{"id": "g1", "threadId": "t1"}, None])

    result = await p.send_email("jane@acme.example", "hi", "Hi Jane.")

    assert result.ok
    raw = p._request.call_args_list[0].kwargs["json"]["raw"]
    parsed = email.message_from_bytes(base64.urlsafe_b64decode(raw), policy=email.policy.default)
    assert parsed.get_content_type() == "multipart/alternative"


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["smtp", "gmail"])
async def test_unusable_logo_sends_nothing(tmp_path, provider, monkeypatch):
    from sellbird.integrations import gmail, smtp_mail
    cfg = config(logo=str(tmp_path / "missing.png"))
    cfg.persona = SimpleNamespace(name="Sam", email="sam@sender.example", company="Acme")
    monkeypatch.setattr(smtp_mail.aiosmtplib, "send", AsyncMock())
    if provider == "smtp":
        p = smtp_mail.SmtpImapProvider(cfg, SimpleNamespace(smtp_host="h", smtp_username="u", smtp_password="x"))
    else:
        p = gmail.GmailProvider(cfg, SimpleNamespace())
        p._request = AsyncMock()

    result = await p.send_email("jane@acme.example", "hi", "Hi Jane.")

    assert not result.ok and result.error.startswith("signature:")
    if provider == "smtp":
        smtp_mail.aiosmtplib.send.assert_not_called()
    else:
        p._request.assert_not_called()


# ── the outbox ──


@pytest.mark.asyncio
async def test_outbox_holds_while_the_logo_is_unusable(tmp_path, logo, monkeypatch):
    from sellbird.state import StateManager
    from tests.test_outbox_native import Cfg, FakeProvider, _now_iso, make_sender, seed_prospect
    state = StateManager(str(tmp_path / "state.db"))
    await state.init_db()
    pid = await seed_prospect(state)
    item = await state.add_outbox_item(
        prospect_id=pid, to_email="jane@acme.com", subject="hello", body="Hi Jane.",
        send_at=_now_iso(), status="approved", campaign_id="c1", step=1,
    )
    provider = FakeProvider()
    sender = make_sender(state, provider)
    monkeypatch.setattr(Cfg.channels.email, "signature",
                        SignatureConfig(logo=str(tmp_path / "missing.png")), raising=False)

    await sender._drain_due()

    assert provider.sent == []
    [held] = await state.get_outbox(status="approved")  # still approved, not failed
    assert held["id"] == item
    assert "missing.png" in (await state.current_sends_held())["reason"]  # Today says why

    monkeypatch.setattr(Cfg.channels.email, "signature", SignatureConfig(logo=str(logo)))
    await sender._drain_due()
    assert [s["to"] for s in provider.sent] == ["jane@acme.com"]


def test_an_unusable_logo_is_explained_on_today():
    from sellbird.sending_mode import held_message
    title, detail = held_message(
        {"reason": "email signature: logo file not found: logo.png", "since": "2026-10-31T10:00:00"}, 2)
    assert "logo" in title and "inbox" not in title
    assert "logo file not found" in detail and "2 emails" in detail


# ── Review follow-ups ──

@pytest.mark.parametrize("data", [
    b"\x89PNG\r\n\x1a\n",                                   # the signature and nothing else
    b"\x89PNG\r\n\x1a\n" + b"\0\0\0\rIHDR" + struct.pack(">II", 0, 50),   # zero width
    b"\x89PNG\r\n\x1a\n" + b"\0\0\0\rIHDR" + struct.pack(">II", 2, 2**32 - 1),  # absurd height
    b"GIF89a",                                              # truncated
    b"\xff\xd8\xff",                                        # truncated
])
def test_a_corrupt_image_is_refused_not_sent_broken(tmp_path, data):
    path = tmp_path / "bad.img"
    path.write_bytes(data)
    assert signature.signature_problem(config(logo=str(path)))


@pytest.mark.parametrize("logo", ["~nobody-here-at-all/x.png", "bad\0name.png"])
def test_a_path_that_cant_even_be_resolved_is_a_problem_not_a_crash(logo):
    assert signature.signature_problem(config(logo=logo))


@pytest.mark.asyncio
async def test_a_logo_that_breaks_mid_drain_leaves_email_waiting_not_failed(tmp_path, monkeypatch):
    from sellbird.integrations.mail_provider import SendResult
    from sellbird.state import StateManager
    from tests.test_outbox_native import FakeProvider, _now_iso, make_sender, seed_prospect
    state = StateManager(str(tmp_path / "state.db"))
    await state.init_db()
    pid = await seed_prospect(state)
    await state.add_outbox_item(
        prospect_id=pid, to_email="jane@acme.com", subject="hello", body="Hi Jane.",
        send_at=_now_iso(), status="approved", campaign_id="c1", step=1,
    )
    provider = FakeProvider()

    async def broke(*a, **k):
        return SendResult(ok=False, error="signature: logo file not found: logo.png")
    provider.send_email = broke
    sender = make_sender(state, provider)

    await sender._drain_due()

    assert await state.get_outbox(status="failed") == []
    assert len(await state.get_outbox(status="approved")) == 1
    assert "logo file not found" in (await state.current_sends_held())["reason"]


# ── The branded signature card ──

LINES = ["Sam Tester", "Founder, Acme", "https://acme.example"]


def test_signature_lines_become_a_card_with_the_logo(logo):
    sig = load_signature(config(logo=str(logo), lines=LINES, color="#4E1BBD"))
    body = ("Hi there,\n\nA short <note>.\n\nSam\n\n" + "\n".join(LINES)
            + "\n\nNot interested? Just let me know.")
    out = render_html(body, sig)
    assert "&lt;note&gt;" in out and "<note>" not in out
    assert f'src="cid:{sig.content_id}"' in out
    assert "border-left:3px solid #4e1bbd" in out
    assert "font-weight:700;color:#111111\">Sam Tester</div>" in out
    assert '<a href="https://acme.example" style="color:#4e1bbd' in out and ">acme.example</a>" in out
    # The compliance line is set small under the card, after the message.
    assert out.index("A short") < out.index("Sam Tester") < out.index("Not interested?")
    assert "font-size:12px" in out
    # The signature text isn't repeated as a paragraph.
    assert out.count("Founder, Acme") == 1


def test_without_the_signature_in_the_body_the_plain_layout_stays(logo):
    sig = load_signature(config(logo=str(logo), lines=LINES))
    out = render_html("Hi there,\n\nA reply with no signature.", sig)
    assert "border-left:3px" not in out
    assert f'src="cid:{sig.content_id}"' in out


def test_signature_colour_must_be_hex():
    with pytest.raises(ValidationError):
        SignatureConfig(color="purple")
    assert SignatureConfig(color=" #ABCDEF ").color == "#abcdef"


# ── Your own signature card (signature.html_file) ──

CARD = ('<table role="presentation" width="480" style="width:480px;background-color:#101010">'
        '<tr><td><img src="https://acme.example/sam.jpg" width="80" height="80" alt="Sam">'
        '</td><td style="color:#ffffff">Sam Tester<br><a href="https://acme.example" '
        'style="color:#ffffff">acme.example</a></td></tr></table>'
        '{{footer}}<p style="font-size:12px;color:#888888">Acme Ltd, company no. 000</p>')
CARD_LINES = ["Sam Tester", "Founder, Acme", "acme.example"]


@pytest.fixture
def card(tmp_path):
    path = tmp_path / "card.html"
    path.write_text(CARD, encoding="utf-8")
    return path


def signed(body: str) -> str:
    return body + "\n\n" + "\n".join(CARD_LINES) + "\n\nNot interested? Just let me know."


def test_a_card_is_loaded_and_attaches_nothing(card, logo):
    sig = load_signature(config(html_file=str(card), logo=str(logo), lines=CARD_LINES))
    assert sig.card_html == CARD
    assert sig.data == b"" and sig.content_id == ""   # the logo is left out
    assert signature_problem(config(html_file=str(card))) == ""


def test_the_card_sits_under_a_personal_email_with_the_footer_where_it_says(card):
    sig = load_signature(config(html_file=str(card), lines=CARD_LINES))
    out = render_html(signed("Hi Sam's team,\n\nA short <note>.\n\nSam"), sig)

    assert "&lt;note&gt;" in out and "<note>" not in out
    assert "font-size:15px;line-height:1.5" in out
    assert out.count('<p style="margin:0 0 15px 0">') == 3
    # message, card, opt-out, then the line the card keeps under it
    assert (out.index("A short") < out.index('src="https://acme.example/sam.jpg"')
            < out.index("Not interested?") < out.index("Acme Ltd, company no. 000"))
    assert "{{footer}}" not in out
    assert "Founder, Acme" not in out   # the text lines are the plain-text signature only


def test_without_a_footer_slot_the_footer_goes_under_the_card(tmp_path):
    path = tmp_path / "card.html"
    path.write_text(CARD.replace("{{footer}}", ""), encoding="utf-8")
    out = render_html(signed("Hi.\n\nSam"), load_signature(config(html_file=str(path), lines=CARD_LINES)))
    assert out.index("Acme Ltd, company no. 000") < out.index("Not interested?")


def test_a_reply_gets_the_card_and_no_footer(card):
    sig = load_signature(config(html_file=str(card), lines=CARD_LINES))
    out = render_html("Tuesday at 10 works.\n\nSam", sig)
    assert out.index("Tuesday at 10") < out.index("sam.jpg")
    assert "{{footer}}" not in out and "Not interested?" not in out


def test_a_card_email_is_plain_text_plus_html_and_nothing_else(card):
    msg = EmailMessage()
    set_body(msg, signed("Hi.\n\nSam"), load_signature(config(html_file=str(card), lines=CARD_LINES)))
    parsed = email.message_from_bytes(msg.as_bytes(), policy=email.policy.default)

    assert parsed.get_content_type() == "multipart/alternative"
    plain, html_part = parsed.get_payload()
    assert plain.get_content_type() == "text/plain" and "Founder, Acme" in plain.get_content()
    assert html_part.get_content_type() == "text/html" and "sam.jpg" in html_part.get_content()


@pytest.mark.parametrize("content,why", [
    (None, "not found"),
    ("", "is empty"),
    ("<table><tr><td>Sam</td></tr></table><script>x()</script>", "<script"),
    ('<img src="https://acme.example/a.png" onerror="x()">', "onerror"),
    ('<a href="javascript:x()">Sam</a>', "javascript:"),
    ('<style>td{color:red}</style><table></table>', "<style"),
    ('<td style="color:var(--ink)">Sam</td>', "CSS variables"),
    ('<img src="http://acme.example/a.png">', "https://"),
    ('<img src="cid:logo">', "https://"),
    ("{{footer}}<p>a</p>{{footer}}", "more than once"),
    ("x" * 40_001, "keep it under"),
])
def test_an_unusable_card_is_refused(tmp_path, content, why):
    path = tmp_path / "card.html"
    if content is not None:
        path.write_text(content, encoding="utf-8")
    with pytest.raises(SignatureError, match=why if why != "<script" else "script"):
        load_signature(config(html_file=str(path)))
    assert signature_problem(config(html_file=str(path)))


def test_a_card_that_isnt_text_is_refused(tmp_path):
    path = tmp_path / "card.html"
    path.write_bytes(b"\xff\xfe\x00<table>")
    assert "UTF-8" in signature_problem(config(html_file=str(path)))


@pytest.mark.asyncio
async def test_smtp_sends_a_card_email_without_attachments(card, monkeypatch):
    from sellbird.integrations import smtp_mail
    sent = []

    async def fake_send(msg, **kwargs):
        sent.append(msg)
    monkeypatch.setattr(smtp_mail.aiosmtplib, "send", fake_send)
    cfg = config(html_file=str(card), lines=CARD_LINES)
    cfg.persona = SimpleNamespace(name="Sam", email="sam@sender.example", company="Acme")
    env = SimpleNamespace(smtp_host="smtp.sender.example", smtp_port=587,
                          smtp_username="sam@sender.example", smtp_password="x")

    result = await smtp_mail.SmtpImapProvider(cfg, env).send_email(
        "jane@acme.example", "hi", signed("Hi Jane.\n\nSam"))

    assert result.ok
    assert [p.get_content_type() for p in sent[0].walk()] == [
        "multipart/alternative", "text/plain", "text/html"]


def test_card_for_replies_keeps_cold_email_on_the_logo_card(logo, tmp_path):
    card = tmp_path / "card.html"
    card.write_text('<table><tr><td>Sam Tester</td></tr></table>')
    settings = dict(logo=str(logo), html_file=str(card), card_for="replies")
    cold = load_signature(config(**settings), "sequence")
    reply = load_signature(config(**settings), "reply")
    unknown = load_signature(config(**settings))
    assert cold.card_html == "" and cold.data == logo.read_bytes()
    assert reply.card_html and unknown.card_html
    # "all" (the default) puts the card on every email, as before
    assert load_signature(config(logo=str(logo), html_file=str(card)), "sequence").card_html
    with pytest.raises(ValidationError):
        SignatureConfig(card_for="sometimes")


def test_the_sender_tells_a_provider_which_kind_it_sends():
    from sellbird.agents.sender import _takes_kind

    class New:
        async def send_email(self, to, subject, body, thread_ref="", in_reply_to="", kind=""):
            pass

    class Old:
        async def send_email(self, to, subject, body, thread_ref="", in_reply_to=""):
            pass
    assert _takes_kind(New()) and not _takes_kind(Old())
