"""The company register: every company Sellbird has found, one row each.

Built on read from the database, so nothing is lost and it is always current:
where the company came from, why it fits, what Sellbird has done about it, and
— when nothing was sent — why not. Companies with no contact found stay in
the register for people to follow up another way.
"""

from __future__ import annotations

import csv
import io

from sellbird.config import ComplianceConfig, live_do_not_contact
from sellbird.fit import company_fit, current_roles
from sellbird.gate import do_not_contact_match

COLUMNS = [
    "company", "website", "phone", "sector", "area", "fit", "why_selected",
    "status", "why_not_contacted",
    "top_contact", "top_contact_title", "top_contact_email", "email_status",
    "contacts", "contact_form", "hiring",
    "found_via", "first_found",
]
# Signals with a column of their own (or a register column already): the
# rest of the confirmed signals each get a generic column named after the code.
NAMED_SIGNALS = {
    "MAPS_RANK": ("best_map_rank", "map_rank_phrase"),
    "REVIEW_RATING": ("rating",),
    "REVIEW_COUNT": ("reviews",),
    "NO_WEBSITE": ("online_booking",),
    "NO_ONLINE_BOOKING": ("online_booking",),
    "UNCLAIMED_LISTING": ("unclaimed_listing",),
    "TECH_STACK": ("site_platform",),
    "RUNNING_GOOGLE_ADS": ("runs_ads",),
    "RUNNING_META_ADS": ("runs_ads",),
    "HIRING_ROLE": (),          # the hiring column
    "CONTACT_FORM_URL": (),     # the contact_form column
}
# Sorts for the register: best fit first, or a call list's order.
SORTS = ("fit", "booking")
NO_BOOKING = {"no website", "none found"}
LIVE = {"new", "queued"}
DONE = {"contacted", "replied", "meeting", "closed"}


def _contacts(prospects: list[dict]) -> str:
    out = []
    for p in prospects:
        name = f"{p.get('first_name') or ''} {p.get('last_name') or ''}".strip() or "General inbox"
        title = p.get("title") or ""
        email = p.get("email") or "no email"
        status = p.get("email_status") or "unchecked"
        label = f"{name}" + (f" ({title})" if title and title != "General inbox" else "")
        flag = " [not relevant]" if p.get("status") == "lost" else ""
        phone = f", {p['phone']}" if p.get("phone") else ""
        out.append(f"{label}: {email} [{status}]{phone}{flag}")
    return "; ".join(out)


def latest_signals(observations: list[dict]) -> dict[str, list[dict]]:
    """Each signal's latest sighting, oldest first in, so the latest wins.

    A signal can be seen several times at once (one HIRING_ROLE or TECH_STACK
    row per value), so a sighting is every row from the same run (or the same
    moment). Rank signals keep the latest row per search phrase instead: each
    phrase is a separate fact.
    """
    out: dict[str, list[dict]] = {}
    seen_at: dict[str, str] = {}
    for o in sorted(observations, key=lambda o: str(o.get("observed_at") or "")):
        code = o.get("signal_code") or ""
        if code.endswith("_RANK"):
            phrase = o.get("value_text") or ""
            rows = [r for r in out.get(code, []) if (r.get("value_text") or "") != phrase]
            out[code] = rows + [o]
            continue
        when = str(o.get("run_id") or o.get("observed_at") or "")
        if seen_at.get(code) != when:
            out[code], seen_at[code] = [], when
        out[code].append(o)
    return out


def _num(value):
    if value is None:
        return ""
    return int(value) if float(value).is_integer() else round(float(value), 2)


def _flag(rows: list[dict] | None) -> bool | None:
    """True/False from a bool signal's latest sighting, None if never seen."""
    if not rows:
        return None
    return any((r.get("value_num") or 0) > 0 for r in rows)


def signal_value(code: str, value_type: str, rows: list[dict]) -> str | int | float:
    """A plain cell for one signal's latest sighting."""
    if not rows:
        return ""
    if value_type == "bool":
        return "yes" if _flag(rows) else "no"
    if value_type == "num":
        values = [r.get("value_num") for r in rows if r.get("value_num") is not None]
        if not values:
            return ""
        return _num(min(values) if code.endswith("_RANK") else values[-1])
    texts = [r.get("value_text") or "" for r in rows]
    return "; ".join(dict.fromkeys(t for t in texts if t))[:300]


def online_booking(company: dict, latest: dict[str, list[dict]]) -> str:
    """"no website" / "none found" / "found" / "not checked"."""
    if _flag(latest.get("NO_WEBSITE")) or not (company.get("website") or company.get("domain")):
        return "no website"
    booking = _flag(latest.get("NO_ONLINE_BOOKING"))
    if booking is None:
        return "not checked"
    return "none found" if booking else "found"


def company_facts(company: dict, latest: dict[str, list[dict]]) -> dict:
    """The named company-level facts, whether or not their signals are
    confirmed (the caller decides which become columns)."""
    ranks = [r for r in latest.get("MAPS_RANK", []) if r.get("value_num") is not None]
    best = min(ranks, key=lambda r: r["value_num"], default=None)
    google, meta = _flag(latest.get("RUNNING_GOOGLE_ADS")), _flag(latest.get("RUNNING_META_ADS"))
    ads = ", ".join(n for n, on in (("Google", google), ("Meta", meta)) if on)
    unclaimed = _flag(latest.get("UNCLAIMED_LISTING"))
    return {
        "best_map_rank": _num(best["value_num"]) if best else "",
        "map_rank_phrase": (best.get("value_text") or "") if best else "",
        "rating": signal_value("REVIEW_RATING", "num", latest.get("REVIEW_RATING", [])),
        "reviews": signal_value("REVIEW_COUNT", "num", latest.get("REVIEW_COUNT", [])),
        "online_booking": online_booking(company, latest),
        "unclaimed_listing": "" if unclaimed is None else ("yes" if unclaimed else "no"),
        "site_platform": signal_value("TECH_STACK", "text", latest.get("TECH_STACK", [])),
        "runs_ads": ads or ("no" if google is False or meta is False else ""),
    }


def signal_columns(confirmed: list[dict]) -> list[str]:
    """The extra register columns for the confirmed signals, in catalog order."""
    cols: list[str] = []
    for s in confirmed:
        names = NAMED_SIGNALS.get(s["code"], (s["code"].lower(),))
        cols.extend(n for n in names if n not in cols and n not in COLUMNS)
    return cols


def _top_contact(prospects: list[dict]) -> dict:
    """The best-scored contact still worth reaching, deliverable email first."""
    rank = {"verified": 3, "risky": 2, "guess": 1}
    live = [p for p in prospects if p.get("status") not in {"opted_out", "lost"}]
    if not live:
        return {}
    return max(live, key=lambda p: (p.get("score") or 0, rank.get(p.get("email_status") or "", 0)))


def _booking_key(row: dict):
    """No booking or no website first, then most reviews, then best map rank."""
    reviews = row.get("reviews")
    rank = row.get("best_map_rank")
    return (
        0 if row.get("online_booking") in NO_BOOKING else 1,
        -(reviews if isinstance(reviews, (int, float)) else -1),
        rank if isinstance(rank, (int, float)) else float("inf"),
        -(row.get("fit") or 0),
    )


def company_status(company: dict, prospects: list[dict], outbox: list[dict],
                   observations: list[dict], dnc: list[str],
                   send_to_risky: bool = False) -> tuple[str, str]:
    """(status, why) for one company. ``why`` says why nothing went out, or
    what happens next. ``send_to_risky`` is channels.email.send_to_risky."""
    domain = (company.get("domain") or "").lower()
    if domain and dnc and do_not_contact_match(f"x@{domain}", dnc):
        return "Excluded", "On your do-not-contact list"
    listed = [p for p in prospects
              if dnc and p.get("email") and do_not_contact_match(p["email"], dnc)]
    if listed and len(listed) == len([p for p in prospects if p.get("email")]):
        return "Excluded", "Every contact here is on your do-not-contact list"
    prospects = [p for p in prospects if p not in listed]
    if any(p.get("status") == "opted_out" for p in prospects):
        return "Opted out", "A contact here asked not to be emailed"

    states = {o.get("status") for o in outbox}
    if "sent" in states or any(p.get("status") in DONE for p in prospects):
        replied = any(p.get("status") in {"replied", "meeting", "closed"} for p in prospects)
        return ("Replied" if replied else "Emailed"), ""
    if states & {"approved", "sending"}:
        when = min((o.get("send_at") or "" for o in outbox if o.get("status") == "approved"), default="")
        return "Approved", f"Approved by you; first send due {when[:10]}" if when else "Approved by you"
    if "pending_review" in states:
        return "Draft waiting", "Email written, waiting for your review in the Outbox"

    # The Writer picks up only 'new' contacts. A 'queued' one has had its
    # drafts staged; with nothing pending (above), they were stopped.
    if any(p.get("status") == "queued" for p in prospects) and \
            not any(p.get("status") == "new" for p in prospects):
        if states & {"rejected", "failed", "cancelled"}:
            return "Not contacted", "Drafts were rejected or blocked before sending"
        return "Queued", "Staged for a campaign"
    if any(p.get("status") == "write_failed" for p in prospects) and \
            not any(p.get("status") in LIVE for p in prospects):
        return "Not contacted", ("Sellbird couldn't write a draft after several tries; "
                                 "see the log, and fix the cause to retry")
    live = [p for p in prospects if p.get("status") in LIVE]
    statuses = {(p.get("email_status") or "") for p in live}
    has_form = any(o.get("signal_code") == "CONTACT_FORM_URL" for o in observations)
    form = " Contact form available." if has_form else ""
    if "verified" in statuses or (send_to_risky and "risky" in statuses):
        return "Ready", "Deliverable email found; Sellbird will write to it on a coming cycle"
    if "risky" in statuses:
        return "Not contacted", ("Only a risky (catch-all) email, which your rules don't send to. "
                                 "Try phone, LinkedIn or the cold-email domain later." + form)
    if live and statuses <= {"guess", "invalid", ""}:
        who = ", ".join(sorted({(p.get("title") or "contact") for p in live}))[:120]
        return "Not contacted", (f"Found {who}, but no valid email (address guessed or rejected by "
                                 "the verifier). Try phone, LinkedIn or a contact database." + form)
    if prospects and not live:
        if states & {"rejected", "failed", "cancelled"}:
            return "Not contacted", "Drafts were rejected or blocked before sending"
        return "Not contacted", "Contacts found were not relevant (e.g. not a factory, wrong person)"
    if company.get("prospects_checked_at"):
        return "Not contacted", "Website read, but no named person or usable email on it." + form
    if company.get("profile_checked_at"):
        return "Not processed yet", "Website read; Sellbird hasn't looked for contacts here yet." + form
    return "Not processed yet", "Found by search; website not read yet"


async def build_register(query_db, config, company_id: str | None = None,
                         sort: str = "fit", phone_only: bool = False) -> list[dict]:
    """Every company (or just ``company_id``) as register rows.

    ``sort`` is "fit" (best fit first) or "booking" (a call list: no online
    booking or no website first, then most reviews, then best map rank).
    ``phone_only`` keeps companies with a phone number. Each row carries
    ``signal_columns``: the extra columns for the confirmed signals.
    """
    if sort not in SORTS:
        raise ValueError(f"sort must be one of {', '.join(SORTS)}")
    one, args = ("", ()) if company_id is None else (" AND {col} = ?", (company_id,))
    companies = await query_db(
        "SELECT * FROM companies WHERE 1=1" + one.format(col="id") + " ORDER BY created_at", args)
    if not companies:
        return []
    prospects = await query_db(
        "SELECT company_id, first_name, last_name, title, email, email_status, phone, status, score "
        "FROM prospects WHERE 1=1" + one.format(col="company_id"), args)
    outbox = await query_db(
        "SELECT p.company_id, o.status, o.send_at FROM outbox o JOIN prospects p ON p.id = o.prospect_id "
        "WHERE 1=1" + one.format(col="p.company_id"), args)
    observations = await query_db(
        "SELECT company_id, signal_code, value_text, value_num, observed_at FROM observations "
        "WHERE signal_code IN "
        "('DECISION_MAKER_TITLE', 'CONTACT_FORM_URL', 'HIRING_ROLE')" + one.format(col="company_id"), args)
    confirmed = await query_db(
        "SELECT code, value_type FROM signal_codes WHERE status = 'confirmed' ORDER BY rowid")
    company_obs = await query_db(
        "SELECT company_id, signal_code, value_text, value_num, observed_at, run_id "
        "FROM observations WHERE prospect_id = ''" + one.format(col="company_id"), args)
    extra = signal_columns(confirmed)
    types = {s["code"]: s.get("value_type") or "text" for s in confirmed}
    by_p: dict[str, list] = {}
    by_o: dict[str, list] = {}
    by_obs: dict[str, list] = {}
    by_all: dict[str, list] = {}
    for rows, by in ((prospects, by_p), (outbox, by_o), (observations, by_obs),
                     (company_obs, by_all)):
        for r in rows:
            by.setdefault(r["company_id"], []).append(r)

    dnc = _do_not_contact(config)
    channels = getattr(config, "channels", None)
    send_to_risky = bool(getattr(getattr(channels, "email", None), "send_to_risky", False))
    rows = []
    for c in companies:
        cid = c["id"]
        ps, obs = by_p.get(cid, []), by_obs.get(cid, [])
        fit, reasons = company_fit(c, ps, obs, config, dnc)
        status, why = company_status(c, ps, by_o.get(cid, []), obs, dnc, send_to_risky)
        sector, area = c.get("industry") or "", c.get("location") or ""
        found = f"Found via {c['source']}" if c.get("source") else ""
        latest = latest_signals(by_all.get(cid, []))
        facts = company_facts(c, latest)
        generic = {s.lower(): signal_value(s, t, latest.get(s, []))
                   for s, t in types.items() if s not in NAMED_SIGNALS}
        top = _top_contact(ps)
        rows.append({
            **generic,
            **facts,
            # id and fit_reasons are for the dashboard; the CSV leaves them out.
            "id": cid,
            "fit_reasons": reasons,
            "company": c.get("name") or c.get("domain") or "",
            "website": c.get("website") or (f"https://{c['domain']}" if c.get("domain") else ""),
            "phone": c.get("phone") or "",
            "sector": sector,
            "area": area,
            "fit": fit,
            "why_selected": "; ".join(x for x in (found, " · ".join(reasons)) if x),
            "status": status,
            "why_not_contacted": why,
            "top_contact": f"{top.get('first_name') or ''} {top.get('last_name') or ''}".strip(),
            "top_contact_title": top.get("title") or "",
            "top_contact_email": top.get("email") or "",
            "email_status": top.get("email_status") or "",
            "contacts": _contacts(ps),
            "contact_form": next((o.get("value_text") or "" for o in obs
                                  if o.get("signal_code") == "CONTACT_FORM_URL"), ""),
            "hiring": "; ".join(dict.fromkeys(
                (o.get("value_text") or "")[:60] for o in current_roles(obs)
                if o.get("value_text")))[:300],
            "found_via": c.get("source_url") or "",
            "first_found": (c.get("created_at") or "")[:10],
            "signal_columns": extra,
        })
    if phone_only:
        rows = [r for r in rows if r["phone"].strip()]
    rows.sort(key=lambda r: r["fit"], reverse=True)
    if sort == "booking":
        rows.sort(key=_booking_key)
    return rows


def _do_not_contact(config) -> list[str]:
    """The do-not-contact list as the config file says it is now, as the
    sender reads it, so an entry added while Sellbird runs shows at once."""
    compliance = getattr(config, "compliance", None)
    if isinstance(compliance, ComplianceConfig):
        try:
            return list(live_do_not_contact(config) or [])
        except Exception:
            pass
    return list(getattr(compliance, "do_not_contact", None) or [])


def sqlite_query(db_path):
    """A ``query_db`` for build_register that reads ``db_path`` directly
    (the CLI has no dashboard to borrow one from)."""
    import aiosqlite

    from sellbird import storage

    async def query_db(sql: str, params: tuple = ()) -> list[dict]:
        async with storage.connect(str(db_path)) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(sql, params) as cursor:
                return [dict(r) for r in await cursor.fetchall()]

    return query_db


def _cell(value):
    """Text from websites must not run as a spreadsheet formula."""
    if isinstance(value, (int, float)):
        return value
    text = str(value or "")
    if text.lstrip().startswith(("=", "+", "-", "@")) or text.startswith(("\t", "\r", "\n")):
        return "'" + text
    return text


def columns(rows: list[dict]) -> list[str]:
    """The register's columns: the fixed ones, then one per confirmed signal."""
    return COLUMNS + list(rows[0].get("signal_columns") or []) if rows else list(COLUMNS)


def to_csv(rows: list[dict]) -> str:
    cols = columns(rows)
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({k: _cell(row.get(k)) for k in cols})
    return buf.getvalue()
