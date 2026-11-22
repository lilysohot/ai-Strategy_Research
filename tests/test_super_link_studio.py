"""Role-terminal projections over the existing delivery and snapshot endpoints."""

import asyncio
from datetime import UTC, datetime, timedelta

from server.super_link import coordination
from server.super_link import models as sl
from tests.test_super_link import seed_pair
from tests.test_super_link_reliability import deliver
from tests.test_super_link_runtime import case as case
from tests.test_super_link_stream import client as client


async def test_inspection_detail_tracks_attempt_lifecycle_and_space_cursor(case, client):
    sessions, uid, pair = case
    http, _ = client
    mid, _ = await deliver(sessions, uid, pair)
    started, release = asyncio.Event(), asyncio.Event()

    async def evaluate(envelope):
        started.set()
        await release.wait()
        return coordination.Inspection(verdict="caveat", explanation="Evidence has a dated limit")

    task = asyncio.create_task(coordination.inspect_delivery(mid, evaluate, reviewer="test"))
    path = f"/api/super-link/spaces/{pair.space_id}/deliveries/{mid}"
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        response = await http.get(path)
        assert response.status_code == 200
        data = response.json()
        assert data["created_at"]
        assert data["cursor"].startswith(f"sl1:{pair.space_id}:")
        assert data["inspection"]["state"] == "running"
        assert data["inspection"]["verdict"] == "incomplete"
        assert data["attempts"][0]["state"] == "running"
        assert data["attempts"][0]["finished_at"] is None
    finally:
        release.set()
        await task
    data = (await http.get(path)).json()
    assert data["inspection"]["state"] == "completed"
    assert data["attempts"][0]["state"] == "completed"
    assert data["attempts"][0]["verdict"] == data["inspection"]["verdict"] == "caveat"
    assert data["attempts"][0]["explanation"] == "Evidence has a dated limit"
    snapshot = (await http.get(f"/api/super-link/spaces/{pair.space_id}/snapshot")).json()
    summary = next(d for d in snapshot["deliveries"]["items"] if d["message_id"] == str(mid))
    assert summary["inspection"]["state"] == "completed"
    assert "attempts" not in summary  # detailed input is not inflated into every snapshot


async def test_expired_lease_exposes_recovery_without_fabricating_a_verdict(case, client):
    sessions, uid, pair = case
    http, _ = client
    mid, _ = await deliver(sessions, uid, pair)
    async with sessions.begin() as session:
        message = await session.get(sl.SuperLinkMessage, mid)
        session.add(
            sl.SuperLinkReview(
                message_id=mid,
                content_sha256=message.content_sha256,
                goal_version=1,
                verdict="incomplete",
                explanation="inspection_pending",
                reviewer="test",
                attempt_count=1,
                lease_until=datetime.now(UTC) - timedelta(seconds=1),
            )
        )
        session.add(
            sl.SuperLinkReviewAttempt(
                message_id=mid,
                number=1,
                reviewer="test",
                input_json={},
                verdict="incomplete",
                explanation="inspection_pending",
            )
        )
    result = (await http.get(f"/api/super-link/spaces/{pair.space_id}/deliveries/{mid}")).json()
    assert result["inspection"]["state"] == "recovering"
    assert result["attempts"][0]["state"] == "interrupted"
    assert result["attempts"][0]["finished_at"] is None
    async with sessions() as session:
        assert (await session.get(sl.SuperLinkReviewAttempt, (mid, 1))).finished_at is None


async def test_inspection_details_cannot_cross_space_or_owner(case, client):
    sessions, _uid, pair = case
    http, _ = client
    other_uid, other = await seed_pair(sessions)
    mid, _ = await deliver(sessions, other_uid, other)
    assert (
        await http.get(f"/api/super-link/spaces/{pair.space_id}/deliveries/{mid}")
    ).status_code == 404
    assert (
        await http.get(f"/api/super-link/spaces/{other.space_id}/deliveries/{mid}")
    ).status_code == 404
