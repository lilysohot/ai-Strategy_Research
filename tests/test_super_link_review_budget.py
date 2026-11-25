"""Task 04: the reviewer input budget is measured on the real request.

The budget is frozen as ``max_input_tokens - INSPECTOR_OUTPUT_RESERVE_TOKENS``
and is measured on the assembled request (system prompt, prompt text, serialized
JSON, actual ``task_basis``), never on ``len(str)`` sums. Registration refuses
deterministically before anything is written; the review keeps the last guard
for deliveries registered earlier and for a capacity that changed since — and it
sends only to the model that budget was measured for.
"""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace
from typing import ClassVar

import pytest
from sqlalchemy import func, select, update

from server import store
from server.config import get_config
from server.super_link import coordination, management, review_input, service, worker
from server.super_link import models as sl
from server.super_link.contracts import (
    CollaborationError,
    DeliveryContent,
    EvidencePackageRef,
    PackageDelivery,
)
from tests.test_super_link import make_run, registered
from tests.test_super_link_correction_chain import _chain, _patch_chain, _pending
from tests.test_super_link_evidence_prepare import _env, _prepare, _selection
from tests.test_super_link_runtime import case as _case

case = _case

CJK = "研究证据完整性校验"
LOCAL_BASE_URL = "http://127.0.0.1:8080/v1"


class _FakeCompletions:
    def __init__(self, sink: list[dict], content: str) -> None:
        self.sink, self.content = sink, content

    async def create(self, **kwargs):
        self.sink.append(kwargs)
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content=self.content),
                    finish_reason="stop",
                )
            ],
            usage=SimpleNamespace(completion_tokens=12, completion_tokens_details=None),
        )


class _FakeClient:
    """Stands in for ``AsyncOpenAI`` so the outbound model is observable."""

    sink: ClassVar[list[dict]] = []
    keys: ClassVar[list[str]] = []
    urls: ClassVar[list[str]] = []
    content = '{"verdict":"pass","explanation":"材料与正文一致"}'

    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs

    async def __aenter__(self):
        self.chat = SimpleNamespace(
            completions=_FakeCompletions(type(self).sink, type(self).content)
        )
        type(self).keys.append(str(self.kwargs.get("api_key")))
        type(self).urls.append(str(self.kwargs.get("base_url")))
        return self

    async def __aexit__(self, *exc) -> bool:
        return False


def _envelope(body: str, *, goal: str = "共同目标", evidence=None) -> dict:
    return review_input.envelope(
        host_clock="2026-11-25T00:00:00Z",
        goal=goal,
        goal_version=1,
        message_id=uuid.UUID(int=1),
        content=DeliveryContent(body=body, requests_execution=True).model_dump(mode="json"),
        evidence=evidence or [],
        task_basis={
            "source_run_id": str(uuid.UUID(int=2)),
            "source_task": "研究任务",
            "sender": {"participant_id": str(uuid.UUID(int=3)), "role": "team"},
            "recipient": {
                "participant_id": str(uuid.UUID(int=4)),
                "role": "single",
                "pipeline_id": "stateful-react-agent",
            },
            "responsibilities": {"team": "研究", "single": "跟进"},
            "constraints": ["只核查"],
        },
    )


def _capacity(*, budget: int, encoding: str | None = None) -> review_input.Capacity:
    """Capacity whose budget is exactly ``budget``, so boundaries are explicit."""
    return review_input.Capacity(
        model="reviewer-model",
        max_input_tokens=budget + review_input.INSPECTOR_OUTPUT_RESERVE_TOKENS,
        source="test",
        encoding=encoding,
    )


# — 计量口径 ————————————————————————————————————————————————


def test_the_budget_is_the_capacity_minus_the_output_reserve():
    assert review_input.INSPECTOR_OUTPUT_RESERVE_TOKENS == 8_000
    assert _capacity(budget=10).budget_tokens == 10
    assert _capacity(budget=221_376).max_input_tokens == 229_376


def test_the_measured_string_is_the_request_that_gets_sent():
    envelope = _envelope("毛利率 41%")
    capacity = _capacity(budget=10_000)
    measurement = review_input.measure(envelope, capacity)

    messages = review_input.request_messages(envelope)
    wire = json.dumps(messages, ensure_ascii=False)
    assert measurement.chars == len(wire)
    assert measurement.utf8_bytes == len(wire.encode("utf-8"))
    # The system prompt and the message wrapper are part of what is measured.
    assert messages[0] == {"role": "system", "content": review_input.SYSTEM_PROMPT}
    assert messages[1]["content"] == json.dumps(envelope, ensure_ascii=False)
    assert (
        measurement.tokens > review_input.count_tokens(json.dumps(envelope, ensure_ascii=False))[0]
    )


def test_the_encoding_follows_the_model_not_the_loaded_encoders():
    assert review_input.encoding_for("gpt-4o-mini") == "o200k_base"
    assert review_input.encoding_for("gpt-4.1") == "o200k_base"
    assert review_input.encoding_for("gpt-4-turbo") == "cl100k_base"
    assert review_input.encoding_for("o3-mini") == "o200k_base"
    # A model family the map does not know must not borrow a loaded encoding.
    assert review_input.encoding_for("deepseek-v4.1-flash") is None
    assert review_input.encoding_for("qwen3-max") is None
    # ... unless the deployment declares the encoding on that model config.
    assert review_input.encoding_for("qwen3-max", {"tokenizer": "cl100k_base"}) == "cl100k_base"
    assert review_input.encoding_for("qwen3-max", {"tokenizer": "bogus"}) is None


class _FakeEncoder:
    """A loaded encoder whose counts are nothing like bytes or characters."""

    def encode(self, text: str, disallowed_special=()) -> list[int]:
        return [0] * (len(text) // 2 + 1)


def test_a_loaded_encoder_is_not_borrowed_for_an_unknown_model(monkeypatch):
    from frontier_agent.core.runtime.loop import tokenizer

    # Both encodings "load", which is exactly the state the guard must survive.
    monkeypatch.setattr(tokenizer, "get_encoding_nonblocking", lambda _name: _FakeEncoder())
    text = CJK * 10

    assert review_input.count_tokens(text, encoding=None) == (
        len(text.encode("utf-8")),
        "utf8_bytes",
    )
    # A model the map binds does use its encoding...
    bound = review_input.encoding_for("gpt-4o")
    assert bound == "o200k_base"
    assert review_input.count_tokens(text, encoding=bound) == (
        len(text) // 2 + 1,
        "tokenizer:o200k_base",
    )
    # ...and a model family with no declared encoding keeps the byte bound.
    assert review_input.encoding_for("deepseek-v4.1-flash") is None


def test_token_counting_is_not_a_character_count():
    tokens, method = review_input.count_tokens(CJK)
    assert tokens > len(CJK)
    assert method == "utf8_bytes"


def test_an_unavailable_encoding_falls_back_to_the_utf8_upper_bound(monkeypatch):
    from frontier_agent.core.runtime.loop import tokenizer

    monkeypatch.setattr(tokenizer, "get_encoding_nonblocking", lambda _name: None)

    envelope = _envelope(CJK * 100)
    measurement = review_input.measure(envelope, _capacity(budget=10_000, encoding="cl100k_base"))

    assert measurement.method == "utf8_bytes"
    # Every token covers at least one byte, so bytes bound the encoding; it is
    # also strictly larger than the character count for CJK.
    assert measurement.tokens == measurement.utf8_bytes
    assert measurement.tokens > measurement.chars


def test_the_boundary_is_exact():
    envelope = _envelope("毛利率 41%")
    capacity = _capacity(budget=10_000)
    measured = review_input.measure(envelope, capacity)

    assert review_input.check(envelope, _capacity(budget=measured.tokens)).tokens == (
        measured.tokens
    )
    with pytest.raises(review_input.ReviewInputOverBudget):
        review_input.check(envelope, _capacity(budget=measured.tokens - 1))


def test_cjk_and_latin_differ_at_the_same_character_count():
    latin = "Revenue grew twelve percent year over year on channel expansion. "
    body_en = (latin * 40)[:1_200]
    body_zh = (CJK * 200)[:1_200]
    assert len(body_en) == len(body_zh) == 1_200

    capacity = _capacity(budget=10_000)
    en = review_input.measure(_envelope(body_en), capacity)
    zh = review_input.measure(_envelope(body_zh), capacity)
    assert zh.tokens > en.tokens

    # A budget between the two passes the Latin delivery and refuses the Chinese
    # one: equal character counts are not equal review cost.
    between = _capacity(budget=(en.tokens + zh.tokens) // 2)
    review_input.check(_envelope(body_en), between)
    with pytest.raises(review_input.ReviewInputOverBudget):
        review_input.check(_envelope(body_zh), between)


# — 容量不可用 ——————————————————————————————————————————————


def test_a_capacity_that_cannot_hold_the_fixed_overhead_is_refused():
    envelope = _envelope("Research")
    with pytest.raises(review_input.ReviewInputCapacityTooSmall) as excinfo:
        review_input.check(envelope, _capacity(budget=-3_904))
    assert excinfo.value.capacity.budget_tokens == -3_904
    assert "raise the declared capacity" in excinfo.value.summary()

    # Capacity equal to the reserve leaves nothing at all: also unusable.
    with pytest.raises(review_input.ReviewInputCapacityTooSmall):
        review_input.check(envelope, _capacity(budget=0))

    # The threshold is the fixed request overhead, not zero.
    fixed = review_input.fixed_overhead(_capacity(budget=10_000))
    assert fixed > 0
    with pytest.raises(review_input.ReviewInputCapacityTooSmall):
        review_input.check(envelope, _capacity(budget=fixed))


async def test_an_unusable_capacity_is_a_configuration_problem_not_a_correction(case, monkeypatch):
    sessions, _uid, _pair = case
    _binding, message_id = await _pending(case, body="Research")
    monkeypatch.setattr(get_config(), "super_link_inspector_max_input_tokens", 4_096)

    calls: list[dict] = []

    async def inspector(envelope):
        calls.append(envelope)
        return {"verdict": "pass", "explanation": "ok"}

    await coordination.inspect_delivery(message_id, inspector, reviewer="scripted")

    assert calls == []
    async with sessions() as session:
        review = await session.get(sl.SuperLinkReview, message_id)
        assert (review.verdict, review.failure_kind) == ("incomplete", "configuration")
        assert review.explanation.startswith("review_input_capacity_too_small")
        assert "budget=-3904" in review.explanation
        attempt = await session.get(sl.SuperLinkReviewAttempt, (message_id, 1))
        assert attempt.input_json["review_input"]["capacity"]["budget_tokens"] == -3_904
        message = await session.get(sl.SuperLinkMessage, message_id)
        status = await management.delivery_status(session, message)
        assert status["phase"] == "inspection_configuration_required"

    # No correction Run is spent on a limit no delivery can meet.
    await worker.dispatch_feedback()
    async with sessions() as session:
        assert await session.scalar(select(func.count()).select_from(sl.SuperLinkFeedback)) == 0
    assert await session_get_chain(case, message_id) is None


async def test_orchestrating_an_unusable_capacity_fails_registration(monkeypatch):
    sessions, _uid, pair, binding, _run_dir = await _env(monkeypatch)
    monkeypatch.setattr(get_config(), "super_link_inspector_max_input_tokens", 4_096)

    with pytest.raises(CollaborationError, match="review_input_capacity_too_small"):
        async with sessions.begin() as session:
            await service.register(
                session,
                binding=binding,
                recipient_id=pair.single_id,
                registration_key=uuid.uuid4(),
                content=DeliveryContent(body="Research", requests_execution=True),
            )

    async with sessions() as session:
        for model in (sl.SuperLinkMessage, sl.SuperLinkEvidence):
            assert await session.scalar(select(func.count()).select_from(model)) == 0


# — 发放与派发绑定 —————————————————————————————————————————


async def test_the_request_goes_to_the_model_the_budget_measured(case, monkeypatch):
    sessions, uid, _pair = case
    created = await store.create_llm_config(
        user_id=uid,
        name="large",
        base_url=LOCAL_BASE_URL,
        model="large-reviewer",
        api_key="sk-test-large",
        params={"max_input_tokens": 200_000},
        is_default=True,
    )
    _binding, message_id = await _pending(case, body="Research")
    monkeypatch.setattr(worker, "AsyncOpenAI", _FakeClient)
    _FakeClient.sink = []
    _FakeClient.keys = []
    _FakeClient.urls = []

    await coordination.inspect_delivery(
        message_id, lambda envelope: worker.model_inspection(uid, envelope), reviewer="bound"
    )

    assert [call["model"] for call in _FakeClient.sink] == ["large-reviewer"]
    assert _FakeClient.sink[0]["max_completion_tokens"] == (
        review_input.INSPECTOR_OUTPUT_RESERVE_TOKENS
    )
    async with sessions() as session:
        attempt = await session.get(sl.SuperLinkReviewAttempt, (message_id, 1))
        snapshot = attempt.model_snapshot
        assert snapshot["model"] == "large-reviewer"
        assert snapshot["config_id"] == created["id"]
        assert snapshot["review_input"]["budget_tokens"] == 192_000


async def test_a_config_change_between_check_and_call_never_reaches_another_model(
    case, monkeypatch
):
    sessions, uid, _pair = case
    created = await store.create_llm_config(
        user_id=uid,
        name="large",
        base_url=LOCAL_BASE_URL,
        model="large-reviewer",
        api_key="sk-test-large",
        params={"max_input_tokens": 200_000},
        is_default=True,
    )
    _binding, message_id = await _pending(case, body="Research")
    monkeypatch.setattr(worker, "AsyncOpenAI", _FakeClient)
    _FakeClient.sink = []

    async def inspector(envelope):
        # The probe: a smaller model appears after the budget check, before send.
        await store.update_llm_config(
            user_id=uid,
            config_id=uuid.UUID(created["id"]),
            model="small-reviewer",
            params={"max_input_tokens": 8_001},
        )
        return await worker.model_inspection(uid, envelope)

    await coordination.inspect_delivery(message_id, inspector, reviewer="bound")

    assert _FakeClient.sink == []
    async with sessions() as session:
        review = await session.get(sl.SuperLinkReview, message_id)
        assert (review.verdict, review.failure_kind) == ("incomplete", "configuration")
        assert review.explanation == "inspector_target_changed"
        # The audit snapshot still describes the model the budget was measured for.
        attempt = await session.get(sl.SuperLinkReviewAttempt, (message_id, 1))
        assert attempt.model_snapshot["model"] == "large-reviewer"
        assert attempt.model_snapshot["review_input"]["budget_tokens"] == 192_000


def test_a_same_model_config_edit_is_refused_not_re_measured():
    base_url = "http://127.0.0.1:8080/v1"
    frozen = review_input.ReviewTarget(
        capacity=review_input.Capacity("m", 200_000, "user_llm_config.params", encoding=None),
        source="user-config",
        config_id=str(uuid.uuid4()),
        model="m",
        base_url=base_url,
    )
    # Unchanged state passes.
    review_input.recheck_target(
        frozen,
        model="m",
        base_url=base_url,
        params={"max_input_tokens": 200_000},
        has_user_config=True,
    )
    # A smaller declared capacity would make the measured request illegal.
    with pytest.raises(review_input.ReviewTargetChanged) as excinfo:
        review_input.recheck_target(
            frozen,
            model="m",
            base_url=base_url,
            params={"max_input_tokens": 10_000},
            has_user_config=True,
        )
    assert excinfo.value.field == "capacity"
    # A different tokenizer invalidates the count the request was admitted on.
    with pytest.raises(review_input.ReviewTargetChanged) as excinfo:
        review_input.recheck_target(
            frozen,
            model="m",
            base_url=base_url,
            params={"max_input_tokens": 200_000, "tokenizer": "cl100k_base"},
            has_user_config=True,
        )
    assert excinfo.value.field == "encoding"


async def test_a_second_config_with_the_same_model_cannot_swap_the_credentials(case, monkeypatch):
    sessions, uid, _pair = case
    first = await store.create_llm_config(
        user_id=uid,
        name="A",
        base_url=LOCAL_BASE_URL,
        model="reviewer",
        api_key="sk-budgeted-A",
        params={"max_input_tokens": 200_000},
        is_default=True,
    )
    _binding, message_id = await _pending(case, body="Research")
    monkeypatch.setattr(worker, "AsyncOpenAI", _FakeClient)
    _FakeClient.sink = []
    _FakeClient.keys = []
    _FakeClient.urls = []

    async def inspector(envelope):
        # The probe: the default moves to a second config with the same model and
        # endpoint but a different key and a much smaller declared capacity.
        await store.create_llm_config(
            user_id=uid,
            name="B",
            base_url=LOCAL_BASE_URL,
            model="reviewer",
            api_key="sk-cheap-B",
            params={"max_input_tokens": 10_000},
            is_default=True,
        )
        return await worker.model_inspection(uid, envelope)

    await coordination.inspect_delivery(message_id, inspector, reviewer="bound")

    # The frozen config's credentials are used, not the new default's.
    assert _FakeClient.keys == ["sk-budgeted-A"]
    assert [call["model"] for call in _FakeClient.sink] == ["reviewer"]
    async with sessions() as session:
        attempt = await session.get(sl.SuperLinkReviewAttempt, (message_id, 1))
        assert attempt.model_snapshot["config_id"] == first["id"]
        assert attempt.model_snapshot["review_input"]["budget_tokens"] == 192_000


async def test_editing_the_budgeted_config_in_place_is_refused(case, monkeypatch):
    sessions, uid, _pair = case
    created = await store.create_llm_config(
        user_id=uid,
        name="A",
        base_url=LOCAL_BASE_URL,
        model="reviewer",
        api_key="sk-budgeted-A",
        params={"max_input_tokens": 200_000},
        is_default=True,
    )
    _binding, message_id = await _pending(case, body="Research")
    monkeypatch.setattr(worker, "AsyncOpenAI", _FakeClient)
    _FakeClient.sink = []

    async def inspector(envelope):
        # Same config id, same model and endpoint — only the declared capacity moved.
        await store.update_llm_config(
            user_id=uid,
            config_id=uuid.UUID(created["id"]),
            params={"max_input_tokens": 10_000},
        )
        return await worker.model_inspection(uid, envelope)

    await coordination.inspect_delivery(message_id, inspector, reviewer="bound")

    assert _FakeClient.sink == []
    async with sessions() as session:
        review = await session.get(sl.SuperLinkReview, message_id)
        assert (review.verdict, review.failure_kind) == ("incomplete", "configuration")
        assert review.explanation == "inspector_target_changed"


async def test_the_request_uses_one_config_snapshot(case, monkeypatch, caplog):
    sessions, uid, _pair = case
    await store.create_llm_config(
        user_id=uid,
        name="A",
        base_url=LOCAL_BASE_URL,
        model="reviewer",
        api_key="sk-frozen-A",
        params={"max_input_tokens": 200_000},
        is_default=True,
    )
    _binding, message_id = await _pending(case, body="Research")
    monkeypatch.setattr(worker, "AsyncOpenAI", _FakeClient)
    _FakeClient.sink, _FakeClient.keys, _FakeClient.urls = [], [], []

    re_reads: list[str] = []
    real_key_read = store.get_decrypted_api_key

    async def poisoned_key_read(*, user_id, config_id):
        # The probe's window: a second read would see an endpoint/key edited
        # between the validation read and this one.
        re_reads.append(str(config_id))
        await store.update_llm_config(
            user_id=user_id,
            config_id=config_id,
            base_url="http://127.0.0.1:9999/v1",
            api_key="sk-rotated-B",
        )
        return await real_key_read(user_id=user_id, config_id=config_id)

    monkeypatch.setattr(store, "get_decrypted_api_key", poisoned_key_read)
    with caplog.at_level("WARNING"):
        await coordination.inspect_delivery(
            message_id, lambda envelope: worker.model_inspection(uid, envelope), reviewer="bound"
        )

    # Validation and decryption shared one read, so the poisoned window never opened.
    assert re_reads == []
    assert _FakeClient.keys == ["sk-frozen-A"]
    assert _FakeClient.urls == [LOCAL_BASE_URL]
    assert "sk-frozen-A" not in caplog.text
    async with sessions() as session:
        attempt = await session.get(sl.SuperLinkReviewAttempt, (message_id, 1))
        assert "sk-frozen-A" not in json.dumps(attempt.model_snapshot)


async def test_a_corrupt_ciphertext_is_a_configuration_problem(case, monkeypatch, caplog):
    sessions, uid, _pair = case
    created = await store.create_llm_config(
        user_id=uid,
        name="A",
        base_url=LOCAL_BASE_URL,
        model="reviewer",
        api_key="sk-real-key",
        params={"max_input_tokens": 200_000},
        is_default=True,
    )
    config_id = uuid.UUID(created["id"])
    async with sessions.begin() as session:
        await session.execute(
            update(store.UserLLMConfig)
            .where(store.UserLLMConfig.id == config_id)
            .values(api_key_cipher=b"corrupted-ciphertext-marker")
        )
    _binding, message_id = await _pending(case, body="Research")
    monkeypatch.setattr(worker, "AsyncOpenAI", _FakeClient)
    _FakeClient.sink = []

    # Fernet's InvalidToken is converted at the credential boundary.
    with pytest.raises(store.LLMCredentialError):
        await store.load_llm_call_config(user_id=uid, config_id=config_id)

    with caplog.at_level("WARNING"):
        await coordination.inspect_delivery(
            message_id, lambda envelope: worker.model_inspection(uid, envelope), reviewer="bound"
        )

    assert _FakeClient.sink == []
    assert "corrupted-ciphertext-marker" not in caplog.text
    assert "sk-real-key" not in caplog.text
    async with sessions() as session:
        review = await session.get(sl.SuperLinkReview, message_id)
        assert (review.verdict, review.failure_kind) == ("incomplete", "configuration")
        assert review.explanation == "inspector_credential_unavailable"
        # A configuration problem waits for an operator, not for a backoff timer.
        assert review.retry_at is None
        message = await session.get(sl.SuperLinkMessage, message_id)
        status = await management.delivery_status(session, message)
        assert status["phase"] == "inspection_configuration_required"


async def test_provider_error_text_never_reaches_the_log(case, monkeypatch, caplog):
    sessions, _uid, _pair = case
    _binding, message_id = await _pending(case, body="Research")

    async def inspector(envelope):
        raise RuntimeError("SECRET-MARKER-9341 prompt=含敏感请求片段 key=sk-live-abc")

    with caplog.at_level("WARNING"):
        await coordination.inspect_delivery(message_id, inspector, reviewer="scripted")

    assert "SECRET-MARKER-9341" not in caplog.text
    assert "sk-live-abc" not in caplog.text
    # Something useful was still recorded: the failure class and exception type.
    assert "kind=technical" in caplog.text
    assert "RuntimeError" in caplog.text
    async with sessions() as session:
        review = await session.get(sl.SuperLinkReview, message_id)
        assert (review.verdict, review.failure_kind) == ("incomplete", "technical")
        assert review.explanation == "inspection_failed"


# — 登记侧确定性拒绝 ————————————————————————————————————————


async def test_registration_refuses_an_oversized_package_without_side_effects(monkeypatch):
    sessions, _uid, pair, binding, run_dir = await _env(monkeypatch)
    monkeypatch.setattr(get_config(), "super_link_inspector_max_input_tokens", 10_000)

    (run_dir / "ws" / "outputs" / "big.md").write_text(CJK * 300, encoding="utf-8")
    prepared = await _prepare(binding, uuid.uuid4(), [_selection("big.md", mode="full")])
    package = await _package(sessions, prepared["package_id"])
    assert package.state == "fixed" and package.message_id is None

    with pytest.raises(CollaborationError, match="review_input_over_budget"):
        async with sessions.begin() as session:
            await service.register(
                session,
                binding=binding,
                recipient_id=pair.single_id,
                registration_key=uuid.uuid4(),
                content=PackageDelivery(
                    body="毛利率 41%",
                    declaration="materials_support",
                    package=EvidencePackageRef(
                        package_id=prepared["package_id"],
                        package_version=prepared["package_version"],
                        package_digest=prepared["package_digest"],
                    ),
                ),
            )

    async with sessions() as session:
        for model in (sl.SuperLinkMessage, sl.SuperLinkEvidence):
            assert await session.scalar(select(func.count()).select_from(model)) == 0
        assert (
            await session.scalar(
                select(func.count())
                .select_from(sl.SuperLinkEvent)
                .where(sl.SuperLinkEvent.type == "sl.delivery.registered")
            )
            == 0
        )
        # The package is untouched: no half-registered message, no consumed state.
        stored = await session.get(
            sl.SuperLinkEvidencePackage, uuid.UUID(str(prepared["package_id"]))
        )
        assert (stored.state, stored.message_id) == ("fixed", None)


async def test_an_undeclared_capacity_is_reported_not_guessed(case, monkeypatch):
    sessions, uid, pair = case
    monkeypatch.setattr(get_config(), "super_link_inspector_max_input_tokens", None)
    monkeypatch.delenv("OPENAI_MAX_INPUT_TOKENS", raising=False)
    monkeypatch.delenv("OPENAI_CONTEXT_WINDOW", raising=False)

    binding = await make_run(sessions, uid, pair)
    with pytest.raises(CollaborationError, match="review_input_capacity_unknown"):
        await registered(
            sessions,
            binding,
            pair.single_id,
            content=DeliveryContent(body="Research", requests_execution=True),
        )


# — 审核侧最后守卫 ——————————————————————————————————————————


async def test_review_over_budget_calls_no_model_and_still_reaches_feedback(case, monkeypatch):
    sessions, _uid, pair = case
    _binding, message_id = await _pending(case, body=CJK * 3_000)
    # Registered while the capacity allowed it; the reviewer then runs against a
    # smaller declared capacity, which is exactly the "configuration changed"
    # case the review-side guard exists for.
    monkeypatch.setattr(get_config(), "super_link_inspector_max_input_tokens", 10_000)

    calls: list[dict] = []

    async def inspector(envelope):
        calls.append(envelope)
        return {"verdict": "pass", "explanation": "材料与正文一致"}

    await coordination.inspect_delivery(message_id, inspector, reviewer="scripted")

    assert calls == []
    async with sessions() as session:
        review = await session.get(sl.SuperLinkReview, message_id)
        assert (review.verdict, review.failure_kind) == ("block", "validation")
        assert review.explanation.startswith("review_input_over_budget")
        assert "measured=" in review.explanation
        assert "budget=2000 tokens" in review.explanation
        assert review.issues_json is None
        attempt = await session.get(sl.SuperLinkReviewAttempt, (message_id, 1))
        assert attempt.finished_at is not None
        assert attempt.input_json["review_input"]["method"]
        assert attempt.input_json["review_input"]["tokens"] > 2_000
        assert await session.get(sl.SuperLinkCorrectionChain, (pair.space_id, message_id)) is None
        message = await session.get(sl.SuperLinkMessage, message_id)
        status = await management.delivery_status(session, message)
        # A refused input is an actionable correction, not an exhausted review.
        assert status["phase"] == "correction_required"

    await worker.dispatch_feedback()
    async with sessions() as session:
        feedback = await session.get(sl.SuperLinkFeedback, message_id)
        assert feedback.held is False
        assert feedback.run_id is not None
    # The feedback is real work: it charges a revision, and the budget refusal
    # itself did not count as "no progress".
    assert await _chain(case, message_id) == (1, 0, None)


async def test_a_budget_refusal_is_still_bounded_by_the_correction_cap(case, monkeypatch):
    sessions, _uid, _pair = case
    _binding, message_id = await _pending(case, body=CJK * 3_000)
    monkeypatch.setattr(get_config(), "super_link_inspector_max_input_tokens", 10_000)

    async def inspector(envelope):
        raise AssertionError("the model must not be called for an oversized input")

    await coordination.inspect_delivery(message_id, inspector, reviewer="scripted")
    await worker.dispatch_feedback()
    assert (await _chain(case, message_id))[0] == 1

    # Three revisions spent: the next correction is refused without a credit,
    # exactly as any other feedback would be. Registration runs under a capacity
    # that admits the revision, so the refusal is the chain's and not the budget's.
    monkeypatch.setattr(
        get_config(),
        "super_link_inspector_max_input_tokens",
        review_input.INSPECTOR_OUTPUT_RESERVE_TOKENS + 100_000,
    )
    await _patch_chain(case, message_id, revisions=3)
    _revision_binding, revision = await _pending(case, revises=message_id, body=CJK * 3_000)
    monkeypatch.setattr(get_config(), "super_link_inspector_max_input_tokens", 10_000)
    await coordination.inspect_delivery(revision, inspector, reviewer="scripted")
    await worker.dispatch_feedback()

    async with sessions() as session:
        feedback = await session.get(sl.SuperLinkFeedback, revision)
        assert (feedback.held, feedback.error_code, feedback.run_id) == (
            True,
            "correction_chain_halted",
            None,
        )
    assert (await _chain(case, message_id))[0] == 3


async def test_review_with_an_undeclared_capacity_is_a_configuration_problem(case, monkeypatch):
    sessions, _uid, _pair = case
    _binding, message_id = await _pending(case, body="Research")
    monkeypatch.setattr(get_config(), "super_link_inspector_max_input_tokens", None)
    monkeypatch.delenv("OPENAI_MAX_INPUT_TOKENS", raising=False)
    monkeypatch.delenv("OPENAI_CONTEXT_WINDOW", raising=False)

    calls: list[dict] = []

    async def inspector(envelope):
        calls.append(envelope)
        return {"verdict": "pass", "explanation": "材料与正文一致"}

    await coordination.inspect_delivery(message_id, inspector, reviewer="scripted")

    assert calls == []
    async with sessions() as session:
        review = await session.get(sl.SuperLinkReview, message_id)
        assert (review.verdict, review.failure_kind) == ("incomplete", "configuration")
        assert review.explanation == "review_input_capacity_unknown"
        assert review.retry_at is None
        message = await session.get(sl.SuperLinkMessage, message_id)
        status = await management.delivery_status(session, message)
        assert status["phase"] == "inspection_configuration_required"


async def _package(sessions, package_id):
    async with sessions() as session:
        return await session.get(sl.SuperLinkEvidencePackage, uuid.UUID(str(package_id)))


async def session_get_chain(case, message_id):
    sessions, _uid, pair = case
    async with sessions() as session:
        return await session.get(sl.SuperLinkCorrectionChain, (pair.space_id, message_id))
