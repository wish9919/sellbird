"""Prospect-list export — the list itself is the product.

Produces a CSV that drops straight into Instantly, Smartlead, or any
sequencer (email / first_name / last_name / company_name / personalization
columns), plus Sellbird's own quality columns (score, email_status, signals)
so a human can eyeball what they're getting.
"""

import csv
import io
import logging

from sellbird.gate import do_not_contact_match
from sellbird.state import StateManager

logger = logging.getLogger("sellbird.export")

# Column order chosen so the file imports cleanly into cold-email tools
# without remapping; extra columns are simply available as custom variables.
CSV_COLUMNS = [
    "email", "first_name", "last_name", "company_name", "title",
    "website", "linkedin_url", "phone", "company_phone", "industry", "personalization",
    "email_status", "score", "seniority", "source", "status", "created_at",
    # Company-level facts, appended so existing sequencer mappings still line up.
    "location", "rating", "reviews", "online_booking",
]

DEFAULT_EMAIL_STATUSES = ["verified", "risky"]


async def collect_prospects(
    state: StateManager,
    email_statuses: list[str] | None = None,
    min_score: int = 0,
    statuses: list[str] | None = None,
    include_all: bool = False,
    config=None,
) -> list[dict]:
    """Fetch prospects matching the filters as export-ready dicts.

    Default view is the *deliverable* list (verified + risky emails).
    Outreach exports exclude opted-out prospects even with explicit filters.
    ``include_all`` disables every filter for a full dump.
    """
    import aiosqlite

    from sellbird import storage

    where = []
    params: list = []
    if not include_all:
        # Opt-outs must not be reintroduced by an outreach filter. IS NOT also
        # preserves legacy NULL statuses; only known opt-outs are suppressed.
        where.append("status IS NOT ?")
        params.append("opted_out")
        wanted = email_statuses if email_statuses is not None else DEFAULT_EMAIL_STATUSES
        if wanted:
            placeholders = ",".join("?" for _ in wanted)
            where.append(f"email != '' AND email_status IN ({placeholders})")
            params.extend(wanted)
        if min_score > 0:
            where.append("score >= ?")
            params.append(min_score)
        if statuses:
            placeholders = ",".join("?" for _ in statuses)
            where.append(f"status IN ({placeholders})")
            params.extend(statuses)

    sql = "SELECT * FROM prospects"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY score DESC, created_at DESC"

    async with storage.connect(state.db_path) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(sql, params) as cursor:
            rows = [dict(r) for r in await cursor.fetchall()]

    if not include_all:
        # A list for another sequencer is still contact: leave out anyone on
        # compliance.do_not_contact, as the send gate would.
        rows = [r for r in rows
                if not do_not_contact_match(r.get("email") or "", _do_not_contact(config))]

    # The business's own number (discovery fills it from map listings), for
    # calling when Sellbird found no direct line for the person.
    companies = await _company_facts(state.db_path, rows)

    out = []
    for r in rows:
        out.append({
            "email": r.get("email", ""),
            "first_name": r.get("first_name", ""),
            "last_name": r.get("last_name", ""),
            "company_name": r.get("company", ""),
            "title": r.get("title", ""),
            "website": r.get("source_url", ""),
            "linkedin_url": r.get("linkedin_url", ""),
            "phone": r.get("phone") or "",
            "company_phone": companies.get(r.get("company_id") or "", {}).get("phone", ""),
            "industry": r.get("industry", ""),
            "personalization": r.get("personalization_notes", ""),
            "email_status": r.get("email_status", ""),
            "score": r.get("score", 0),
            "seniority": r.get("seniority", ""),
            "source": r.get("source", ""),
            "status": r.get("status", ""),
            "created_at": r.get("created_at", ""),
            **{k: companies.get(r.get("company_id") or "", {}).get(k, "")
               for k in ("location", "rating", "reviews", "online_booking")},
        })
    return out


COMPANY_SIGNALS = ("REVIEW_RATING", "REVIEW_COUNT", "NO_WEBSITE", "NO_ONLINE_BOOKING")


async def _company_facts(db_path: str, rows: list[dict]) -> dict[str, dict]:
    """Phone, location, rating, reviews and online booking per company,
    read the way the company register reads them."""
    from sellbird.register import company_facts, latest_signals, sqlite_query

    ids = sorted({r["company_id"] for r in rows if r.get("company_id")})
    query_db = sqlite_query(db_path)
    out: dict[str, dict] = {}
    for start in range(0, len(ids), 400):
        chunk = ids[start:start + 400]
        marks = ",".join("?" for _ in chunk)
        companies = await query_db(
            f"SELECT id, phone, location, website, domain FROM companies WHERE id IN ({marks})",
            tuple(chunk))
        obs: dict[str, list] = {}
        for o in await query_db(
                "SELECT company_id, signal_code, value_text, value_num, observed_at, run_id "
                f"FROM observations WHERE prospect_id = '' AND company_id IN ({marks}) "
                f"AND signal_code IN ({','.join('?' for _ in COMPANY_SIGNALS)})",
                (*chunk, *COMPANY_SIGNALS)):
            obs.setdefault(o["company_id"], []).append(o)
        for c in companies:
            facts = company_facts(c, latest_signals(obs.get(c["id"], [])))
            out[c["id"]] = {
                "phone": c.get("phone") or "",
                "location": c.get("location") or "",
                "rating": facts["rating"],
                "reviews": facts["reviews"],
                "online_booking": facts["online_booking"],
            }
    return out


def _do_not_contact(config) -> list[str]:
    from sellbird.config import (
        ConfigError, ConfigFileNotFoundError, do_not_contact_from_file, live_do_not_contact,
    )
    if config is not None:
        return live_do_not_contact(config)
    try:
        return do_not_contact_from_file()
    except (ConfigFileNotFoundError, FileNotFoundError):
        return []
    except Exception as e:
        # Never export the people the list was meant to keep out.
        raise ConfigError(f"compliance.do_not_contact couldn't be read ({e}). "
                          "Fix it before exporting.") from e


def to_csv(rows: list[dict]) -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=CSV_COLUMNS, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow(row)
    return buf.getvalue()


async def export_prospects_csv(
    state: StateManager,
    out_path: str | None = None,
    email_statuses: list[str] | None = None,
    min_score: int = 0,
    statuses: list[str] | None = None,
    include_all: bool = False,
    config=None,
) -> tuple[int, str]:
    """Export prospects to CSV. Returns (row_count, csv_text).

    Writes to ``out_path`` when given; caller handles printing/serving.
    """
    rows = await collect_prospects(
        state,
        email_statuses=email_statuses,
        min_score=min_score,
        statuses=statuses,
        include_all=include_all,
        config=config,
    )
    text = to_csv(rows)
    if out_path:
        with open(out_path, "w", newline="", encoding="utf-8") as f:
            f.write(text)
        logger.info(f"Exported {len(rows)} prospects to {out_path}")
    return len(rows), text
