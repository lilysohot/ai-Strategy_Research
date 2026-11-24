"""Publication fails closed for invalid final artifacts, after real registration."""

import hashlib
import uuid

import pytest
from sqlalchemy import func, select

from server import store
from server.config import run_dir_for
from server.super_link import models as sl
from server.super_link import runtime
from tests.test_super_link_handoff_host import case as _case
from tests.test_super_link_handoff_host import correction, finish, revision_args

case = _case


@pytest.mark.parametrize("variant,expected", [
    ("scratch", "evidence_not_archived"),
    ("wrong_archive_hash", "evidence_not_archived"),
    ("mutated", "evidence_digest_mismatch"),
    ("oversize", "evidence_too_large"),
    ("not_utf8", "evidence_not_utf8"),
    ("missing", "evidence_not_accessible"),
])
async def test_invalid_final_evidence_cannot_publish(case, variant, expected):
    sessions, _, pair = case
    mid, _, rid = await correction(case)
    await runtime.prepare(rid, None)
    data = b"fixture evidence"
    if variant == "oversize":
        data = b"x" * 64001
    elif variant == "not_utf8":
        data = b"\xff\xfe"
    rel = "scratch/handoffs/private.txt" if variant == "scratch" else "fixture.txt"
    path = run_dir_for(rid.hex) / "ws" / "outputs" / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    args = revision_args(pair, mid)
    args["content"].update(schema_version=2, artifacts=[{"rel_path": rel, "sha256": digest}])
    registered = await runtime.register_from_worker(rid, args)
    if variant != "scratch":
        async with sessions.begin() as session:
            session.add(store.Artifact(
                run_id=rid, rel_path=rel,
                sha256="0" * 64 if variant == "wrong_archive_hash" else digest,
            ))
    if variant == "mutated":
        path.write_bytes(b"changed after registration")
    elif variant == "missing":
        path.unlink()
    await finish(sessions, rid)
    assert not await runtime.finalize(rid)
    async with sessions() as session:
        final = await session.get(sl.SuperLinkFinalization, rid)
        assert final.error_code == expected
        message = await session.get(sl.SuperLinkMessage, uuid.UUID(registered["message_id"]))
        assert message.state != "published"
        assert await session.scalar(select(func.count()).select_from(sl.SuperLinkOutbox).where(
            sl.SuperLinkOutbox.message_id == message.id
        )) == 0
