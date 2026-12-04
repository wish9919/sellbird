"""A logo or signature card under every email the native providers send.

Off by default: email goes out as plain text. With
``channels.email.signature.logo`` set, Gmail, Microsoft 365 and SMTP send
each email as HTML, with the logo embedded in the message itself (an inline
``cid:`` image), so it shows without the recipient allowing remote images.
Gmail and SMTP also carry the same plain text as the HTML's alternative.

``channels.email.signature.html_file`` sets your own signature card instead:
an HTML fragment (tables and inline styles, images on https://) placed under
the message in the HTML part, with the text signature lines left for the
plain-text part. Nothing is attached; its images load from where you host
them. ``{{footer}}`` in the card marks where the postal address and opt-out
line go.

The words are the ones Sellbird wrote, unchanged: the HTML is that text,
escaped, with its paragraphs and line breaks kept and its web addresses made
clickable. The pre-send gate checks that text, so the only link the HTML adds
is the logo's own ``link``, which you set.

A logo or card that's missing, too big or unusable never lets an email go
out without it: the sender holds the outbox (``signature_problem``) and the
providers refuse to send (``SignatureError``).
"""

import hashlib
import html
import re
from dataclasses import dataclass
from email.message import EmailMessage
from pathlib import Path

from sellbird.paths import PROJECT_ROOT

# Bigger images hurt deliverability, and a logo never needs more.
MAX_LOGO_BYTES = 100_000
MAX_LOGO_PIXELS = 20_000
# Gmail clips a message over about 100 KB; a signature card is a few KB.
MAX_CARD_BYTES = 40_000
# Where a signature card puts the postal address and opt-out line.
FOOTER_SLOT = "{{footer}}"
# What a card may not carry: mail apps strip or block all of it, and none of
# it belongs in a signature.
_UNSAFE_CARD = re.compile(
    r"<\s*(?:script|iframe|object|embed|form|input|button|meta|link|base|style|html|head|body)\b"
    r"|javascript:|\son[a-z]+\s*=", re.IGNORECASE)
_IMG_SRC = re.compile(r"<img\b[^>]*?\bsrc\s*=\s*[\"']?([^\"'\s>]+)", re.IGNORECASE)

_URL = re.compile(r"https?://[!#-;=?-~]+")   # printable ASCII except space, " < >
_URL_TRAILING = ".,;:!?)]}'"


class SignatureError(ValueError):
    pass


@dataclass(frozen=True)
class Signature:
    data: bytes
    mime: str             # image/png, image/jpeg or image/gif
    filename: str
    content_id: str       # the src="cid:..." the HTML points at
    width: int
    height: int
    alt: str
    link: str
    direction: str        # rtl, ltr or auto
    lines: tuple = ()     # the text signature (channels.email.signature.lines)
    color: str = ""       # the card's accent colour
    card_html: str = ""   # your own card (channels.email.signature.html_file)


def _settings(config):
    email = getattr(getattr(config, "channels", None), "email", None)
    return getattr(email, "signature", None)


def load_signature(config, kind: str = "") -> Signature | None:
    """The configured signature, or None when there isn't one. Raises
    SignatureError when there is one but its logo can't be used.

    ``kind`` is the email's ("sequence" or "reply"; "" when unknown, which
    counts as any email). With ``card_for: replies`` the html_file card goes
    only on replies, and other email gets the logo card."""
    settings = _settings(config)
    logo = (getattr(settings, "logo", "") or "").strip()
    card_file = (getattr(settings, "html_file", "") or "").strip()
    if card_file and getattr(settings, "card_for", "all") == "replies" and kind and kind != "reply":
        card_file = ""
    if not logo and not card_file:
        return None
    company = getattr(getattr(config, "persona", None), "company", "") or ""
    common = dict(
        alt=(getattr(settings, "alt", "") or company or "logo").strip(),
        link=(getattr(settings, "link", "") or "").strip(),
        direction=(getattr(settings, "direction", "") or "auto").strip().lower(),
        lines=tuple(str(x) for x in (getattr(settings, "lines", None) or []) if str(x).strip()),
        color=(getattr(settings, "color", "") or "").strip(),
    )
    if card_file:
        return Signature(data=b"", mime="", filename="", content_id="", width=0, height=0,
                         card_html=_read_card(card_file), **common)
    try:
        path = Path(logo).expanduser()
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        size = path.stat().st_size
        if size > MAX_LOGO_BYTES:
            raise SignatureError(
                f"logo {path.name} is {size // 1000} KB; keep it under "
                f"{MAX_LOGO_BYTES // 1000} KB")
        data = path.read_bytes()
    except FileNotFoundError:
        raise SignatureError(f"logo file not found: {path}") from None
    except (OSError, RuntimeError, ValueError) as e:   # ~nouser, a NUL in the path
        raise SignatureError(f"logo file can't be read: {logo} ({e})") from None
    mime = _image_type(data)
    if not mime:
        raise SignatureError(f"logo {path.name} isn't a PNG, JPEG or GIF image")
    width = int(getattr(settings, "width", 120) or 120)
    size_px = _image_size(data, mime)
    # A header with no usable size is a corrupt file, which would show as a
    # broken image in every email.
    if not size_px or not all(0 < n <= MAX_LOGO_PIXELS for n in size_px):
        raise SignatureError(f"logo {path.name} is a damaged image")
    height = round(width * size_px[1] / size_px[0])
    return Signature(
        data=data,
        mime=mime,
        filename=path.name,
        content_id=f"logo-{hashlib.sha256(data).hexdigest()[:16]}",
        width=width,
        height=height,
        **common,
    )


def _read_card(raw: str) -> str:
    """The signature card's HTML, or SignatureError when it can't be used."""
    name = Path(raw).name or raw
    try:
        path = Path(raw).expanduser()
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        size = path.stat().st_size
        if size > MAX_CARD_BYTES:
            raise SignatureError(
                f"signature card {name} is {size // 1000} KB; keep it under "
                f"{MAX_CARD_BYTES // 1000} KB")
        text = path.read_bytes().decode("utf-8")
    except FileNotFoundError:
        raise SignatureError(f"signature card not found: {raw}") from None
    except UnicodeDecodeError:
        raise SignatureError(f"signature card {name} isn't UTF-8 text") from None
    except (OSError, RuntimeError, ValueError) as e:   # ~nouser, a NUL in the path
        raise SignatureError(f"signature card can't be read: {raw} ({e})") from None
    text = text.strip()
    if not text:
        raise SignatureError(f"signature card {name} is empty")
    bad = _UNSAFE_CARD.search(text)
    if bad:
        raise SignatureError(
            f"signature card {name} has {bad.group(0).strip()!r}; a card is tables, "
            "inline styles, links and images only")
    if "var(--" in text:
        raise SignatureError(
            f"signature card {name} uses CSS variables, which mail apps drop; "
            "write the colours out")
    for src in _IMG_SRC.findall(text):
        if not src.lower().startswith("https://"):
            raise SignatureError(
                f"signature card {name}: image {src[:60]} must load from an https:// address")
    if text.count(FOOTER_SLOT) > 1:
        raise SignatureError(f"signature card {name} has {FOOTER_SLOT} more than once")
    return text


def signature_problem(config) -> str:
    """Why the configured signature can't be used, or "" when it can (or
    when there's none)."""
    try:
        load_signature(config)
    except SignatureError as e:
        return str(e)
    return ""


FONT = "-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif"
NEUTRAL = "#333333"


def _split_signature(body: str, lines: tuple) -> tuple[str, str] | None:
    """(the message, what follows the signature) when ``body`` carries the
    text signature the Sender adds; None when it doesn't."""
    block = "\n".join(lines)
    text = body.replace("\r\n", "\n")
    at = text.rfind("\n\n" + block)
    if not block or at < 0:
        return None
    after = text[at + 2 + len(block):]
    if after.strip() and not after.startswith("\n"):
        return None
    return text[:at], after.strip()


def _card(sig: Signature) -> str:
    """The signature card: the logo beside the text lines, an accent bar
    between them. Tables and inline styles, so Outlook and Gmail agree."""
    accent = sig.color or NEUTRAL
    rows = []
    for i, line in enumerate(sig.lines):
        if i == 0:
            style = f"font-size:15px;font-weight:700;color:#111111"
            rows.append(f'<div style="{style}">{html.escape(line, quote=False)}</div>')
            continue
        url = _URL.fullmatch(line.strip())
        if url:
            shown = re.sub(r"^https?://", "", line.strip()).rstrip("/")
            content = (f'<a href="{html.escape(line.strip())}" style="color:{accent};'
                       f'text-decoration:none;font-weight:600">{html.escape(shown, quote=False)}</a>')
        else:
            content = _paragraph(line)
        rows.append(f'<div style="font-size:13px;color:#555555">{content}</div>')
    img = (f'<img src="cid:{sig.content_id}" width="{sig.width}" height="{sig.height}" '
           f'alt="{html.escape(sig.alt)}" style="display:block;border:0;width:{sig.width}px;height:auto">')
    if sig.link:
        img = f'<a href="{html.escape(sig.link)}">{img}</a>'
    return (
        '<table role="presentation" cellpadding="0" cellspacing="0" border="0" '
        'style="margin-top:20px;border-collapse:collapse"><tr>'
        f'<td style="vertical-align:middle;padding:4px 16px 4px 0">{img}</td>'
        f'<td style="vertical-align:middle;border-left:3px solid {accent};padding:2px 0 2px 14px;'
        f'font-family:{FONT};line-height:1.5">' + "".join(rows) + '</td>'
        '</tr></table>'
    )


def _branded(body: str, sig: Signature, direction: str) -> str | None:
    split = _split_signature(body, sig.lines)
    if split is None:
        return None
    message, after = split
    paragraphs = [p for p in re.split(r"\n[ \t]*\n", message.strip()) if p.strip()]
    text = "\n".join(f'<p style="margin:0 0 14px 0">{_paragraph(p)}</p>' for p in paragraphs)
    footer = ("" if not after else
              '<p style="margin:20px 0 0 0;padding-top:12px;border-top:1px solid #eeeeee;'
              f'font-size:12px;line-height:1.5;color:#888888">{_paragraph(after)}</p>')
    return (
        '<!DOCTYPE html>\n<html><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1"></head>'
        '<body style="margin:0;padding:0">\n'
        f'<div {direction}>\n'
        f'<div style="max-width:560px;font-family:{FONT};font-size:15px;line-height:1.5;color:#1a1a1a">\n'
        f"{text}\n{_card(sig)}\n{footer}\n"
        "</div>\n</div>\n</body></html>\n"
    )


def _with_card(body: str, sig: Signature, direction: str) -> str:
    """The email with your own signature card (signature.html_file): the
    message as a personal email, the card under it, and the postal address
    and opt-out line small and grey where the card puts {{footer}}."""
    split = _split_signature(body, sig.lines) if sig.lines else None
    message, after = split if split else (body.replace("\r\n", "\n"), "")
    paragraphs = [p for p in re.split(r"\n[ \t]*\n", message.strip()) if p.strip()]
    text = "\n".join(f'<p style="margin:0 0 15px 0">{_paragraph(p)}</p>' for p in paragraphs)
    footer = ("" if not after else
              f'<p style="margin:14px 0 0 0;font-family:{FONT};font-size:12px;line-height:1.5;'
              f'color:#888888">{_paragraph(after)}</p>')
    card = sig.card_html
    card = card.replace(FOOTER_SLOT, footer) if FOOTER_SLOT in card else card + footer
    return (
        '<!DOCTYPE html>\n<html><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1"></head>'
        '<body style="margin:0;padding:0">\n'
        f'<div {direction}>\n'
        f'<div style="max-width:560px;font-family:{FONT};font-size:15px;line-height:1.5;color:#1a1a1a">\n'
        f"{text}\n"
        f'<div style="margin-top:22px">\n{card}\n</div>\n'
        "</div>\n</div>\n</body></html>\n"
    )


def render_html(body: str, sig: Signature) -> str:
    """The email as HTML: Sellbird's text, then the logo. With signature
    lines, the logo and lines form a signature card, and the opt-out and
    address lines under it are set small. With your own card
    (signature.html_file), that card instead."""
    paragraphs = [p for p in re.split(r"\n[ \t]*\n", body.replace("\r\n", "\n").strip()) if p.strip()]
    text = "\n".join(
        f'<p style="margin:0 0 1em 0">{_paragraph(p)}</p>' for p in paragraphs
    )
    height = f' height="{sig.height}"'
    img = (
        f'<img src="cid:{sig.content_id}" width="{sig.width}"{height} '
        f'alt="{html.escape(sig.alt)}" '
        f'style="display:block;border:0;width:{sig.width}px;height:auto">'
    )
    if sig.link:
        img = f'<a href="{html.escape(sig.link)}">{img}</a>'
    if sig.direction == "auto":
        direction = 'dir="auto"'
    else:
        # Outlook's desktop renderer ignores dir="auto" and reads the style.
        align = "right" if sig.direction == "rtl" else "left"
        direction = f'dir="{sig.direction}" style="direction:{sig.direction};text-align:{align}"'
    if sig.card_html:
        return _with_card(body, sig, direction)
    if sig.lines:
        branded = _branded(body, sig, direction)
        if branded:
            return branded
    return (
        '<!DOCTYPE html>\n<html><head><meta charset="utf-8"></head><body>\n'
        f'<div {direction}>\n'
        f'<div style="font-family:{FONT};font-size:15px;line-height:1.5">\n'
        f"{text}\n"
        f'<div style="margin-top:1.5em">{img}</div>\n'
        "</div>\n</div>\n</body></html>\n"
    )


def set_body(msg: EmailMessage, body: str, sig: Signature | None):
    """Plain text alone, or with a signature: plain text plus an HTML
    alternative that carries the logo as an inline image (a signature card
    attaches nothing: its images load from where they're hosted)."""
    msg.set_content(body)
    if sig is None:
        return
    msg.add_alternative(render_html(body, sig), subtype="html")
    if not sig.data:
        return
    maintype, subtype = sig.mime.split("/")
    msg.get_payload()[-1].add_related(
        sig.data, maintype=maintype, subtype=subtype,
        cid=f"<{sig.content_id}>", filename=sig.filename, disposition="inline",
    )


def _paragraph(text: str) -> str:
    out, pos = [], 0
    for m in _URL.finditer(text):
        url = m.group(0).rstrip(_URL_TRAILING)
        if len(url) <= len("https://"):
            continue
        out.append(html.escape(text[pos:m.start()], quote=False))
        out.append(f'<a href="{html.escape(url)}">{html.escape(url, quote=False)}</a>')
        pos = m.start() + len(url)
    out.append(html.escape(text[pos:], quote=False))
    return "".join(out).replace("\n", "<br>\n")


def _image_type(data: bytes) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    return ""


def _image_size(data: bytes, mime: str) -> tuple[int, int] | None:
    """(width, height) from the image's header, or None."""
    if mime == "image/png" and len(data) >= 24 and data[12:16] == b"IHDR":
        return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    if mime == "image/gif" and len(data) >= 10:
        return int.from_bytes(data[6:8], "little"), int.from_bytes(data[8:10], "little")
    if mime == "image/jpeg":
        i = 2
        while i + 9 < len(data):
            if data[i] != 0xFF:
                return None
            marker = data[i + 1]
            length = int.from_bytes(data[i + 2:i + 4], "big")
            # Start-of-frame markers carry the size; C4, C8 and CC don't.
            if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                return int.from_bytes(data[i + 7:i + 9], "big"), int.from_bytes(data[i + 5:i + 7], "big")
            i += 2 + length
    return None
