"""Discarding unapproved drafts so the Writer drafts them again."""

from types import SimpleNamespace

import pytest

from tests.test_outbox_native import seed_prospect, state  # noqa: F401  (state is a fixture)


async def _draft(state, pid, status="pending_review", step=1, kind="sequence"):
    return await state.add_outbox_item(
        prospect_id=pid, to_email="x@acme.example", subject="hello", body="A note.",
        send_at="2026-01-01T09:00:00", status=status, campaign_id="c1", step=step, kind=kind)


@pytest.mark.asyncio
async def test_rewrite_requeues_only_untouched_sequences(state):
    fresh = await seed_prospect(state, email="a@acme.example", status="queued")
    half = await seed_prospect(state, email="b@acme.example", status="queued")
    d1 = await _draft(state, fresh, step=1)
    d2 = await _draft(state, fresh, step=2)
    await _draft(state, half, status="sent", step=1)
    kept = await _draft(state, half, step=2)

    assert await state.rewrite_drafts() == (1, 2)
    for item_id in (d1, d2):
        item = await state.get_outbox_item(item_id)
        assert item["status"] == "rejected" and item["error"].startswith("rewrite:")
    assert (await state.get_prospect(fresh)).status == "new"
    # Step 1 already went out: its follow-up stays, and so does the prospect's place.
    assert (await state.get_outbox_item(kept))["status"] == "pending_review"
    assert (await state.get_prospect(half)).status == "queued"
    assert await state.rewrite_drafts() == (0, 0)


@pytest.mark.asyncio
async def test_rewrite_one_prospect_and_never_an_approved_one(state):
    one = await seed_prospect(state, email="a@acme.example", status="queued")
    other = await seed_prospect(state, email="b@acme.example", status="queued")
    approved = await seed_prospect(state, email="c@acme.example", status="queued")
    await _draft(state, one)
    untouched = await _draft(state, other)
    await _draft(state, approved, status="approved")
    assert await state.rewrite_drafts([one]) == (1, 1)
    assert (await state.get_outbox_item(untouched))["status"] == "pending_review"
    assert await state.rewrite_drafts([approved]) == (0, 0)
    assert await state.rewrite_drafts([]) == (0, 0)


def test_cli_rewrite_by_draft_id(tmp_path, monkeypatch, capsys):
    import asyncio

    import sellbird.state as sellbird_state
    from sellbird.cli import cmd_outbox
    from sellbird.state import StateManager

    db = tmp_path / "sellbird.db"
    monkeypatch.setattr(sellbird_state, "DB_PATH", db)
    st = StateManager(db_path=str(db))

    async def seed():
        await st.init_db()
        pid = await seed_prospect(st, email="a@acme.example", status="queued")
        return pid, await _draft(st, pid)
    pid, item_id = asyncio.run(seed())
    args = SimpleNamespace(approve_all=False, approve="", reject="", rewrite=item_id, rewrite_all=False)
    cmd_outbox(args)
    assert "Discarded 1 draft(s); 1 contact(s) are back in line" in capsys.readouterr().out
    assert asyncio.run(st.get_prospect(pid)).status == "new"
