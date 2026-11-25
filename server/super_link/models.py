"""Optional collaboration schema, outside the legacy readiness metadata.

Cross-metadata foreign keys reference existing columns; only these optional tables are
created by the dedicated Super-link migration entry.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from server import store


class Base(DeclarativeBase):
    pass


class SuperLinkSpace(Base):
    """An opt-in collaboration; no shared research/monitoring business state."""

    __tablename__ = "super_link_spaces"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(store.User.__table__.c.id), nullable=False
    )
    creation_key: Mapped[uuid.UUID] = mapped_column(nullable=False)
    goal: Mapped[str] = mapped_column(Text, nullable=False)
    goal_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    paused: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    control_state: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    control_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    delivery_cutoff: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    automatic_run_limit: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (UniqueConstraint("user_id", "creation_key"),)


class SuperLinkParticipant(Base):
    """One exclusive research session per participant; V1 permits one pair."""

    __tablename__ = "super_link_participants"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    space_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("super_link_spaces.id"), nullable=False)
    session_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(store.Session.__table__.c.id), nullable=False, unique=True
    )
    role: Mapped[str] = mapped_column(String(16), nullable=False)

    __table_args__ = (
        UniqueConstraint("space_id", "role"),
        UniqueConstraint("id", "space_id"),
        CheckConstraint("role IN ('team', 'single')", name="ck_super_link_role"),
    )


class SuperLinkMessage(Base):
    """Immutable registered content; publication is separate from receipt/execution."""

    __tablename__ = "super_link_messages"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    space_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("super_link_spaces.id"), nullable=False)
    sender_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    recipient_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    source_run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(store.Run.__table__.c.id), nullable=False
    )
    registration_key: Mapped[uuid.UUID] = mapped_column(nullable=False)
    request_id: Mapped[uuid.UUID] = mapped_column(nullable=False, index=True)
    in_reply_to: Mapped[uuid.UUID | None] = mapped_column()
    revises_message_id: Mapped[uuid.UUID | None] = mapped_column()
    goal_version: Mapped[int] = mapped_column(Integer, nullable=False)
    content_json: Mapped[dict] = mapped_column(JSON, nullable=False)
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="registered")
    continuity_sha256: Mapped[str | None] = mapped_column(String(64))
    # v3: the usage declaration travels with the message so review/admission can
    # read it without re-parsing content, and revisions are chain-addressable.
    evidence_declaration: Mapped[str | None] = mapped_column(String(32))
    correction_root_id: Mapped[uuid.UUID | None] = mapped_column()
    revision_index: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        UniqueConstraint("source_run_id", "registration_key"),
        UniqueConstraint("id", "space_id"),
        ForeignKeyConstraint(
            ["sender_id", "space_id"],
            ["super_link_participants.id", "super_link_participants.space_id"],
        ),
        ForeignKeyConstraint(
            ["recipient_id", "space_id"],
            ["super_link_participants.id", "super_link_participants.space_id"],
        ),
        ForeignKeyConstraint(
            ["in_reply_to", "space_id"],
            ["super_link_messages.id", "super_link_messages.space_id"],
        ),
        ForeignKeyConstraint(
            ["revises_message_id", "space_id"],
            ["super_link_messages.id", "super_link_messages.space_id"],
        ),
        CheckConstraint("sender_id <> recipient_id", name="ck_super_link_peer"),
        CheckConstraint("state IN ('registered', 'published')", name="ck_super_link_message_state"),
    )


class SuperLinkOutbox(Base):
    """Recoverable notifications. Redis never owns the message payload."""

    __tablename__ = "super_link_outbox"

    message_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("super_link_messages.id"), primary_key=True
    )
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(64))

    __table_args__ = (
        Index("ix_super_link_outbox_pending", "state", "notified_at"),
        CheckConstraint(
            "state IN ('pending', 'received', 'quarantined')", name="ck_super_link_outbox_state"
        ),
    )


class SuperLinkReceipt(Base):
    """Durable transport receipt, NOT reviewer approval or execution acceptance."""

    __tablename__ = "super_link_receipts"

    message_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("super_link_messages.id"), primary_key=True
    )
    state: Mapped[str] = mapped_column(String(24), nullable=False, default="awaiting_check")
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("state = 'awaiting_check'", name="ck_super_link_receipt_state"),
    )


class SuperLinkFinalization(Base):
    """Host exit witness; a terminal model frame is insufficient for publication."""

    __tablename__ = "super_link_finalizations"
    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(store.Run.__table__.c.id), primary_key=True
    )
    worker_exited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    exit_code: Mapped[int | None] = mapped_column(Integer)
    expected_head_run_id: Mapped[uuid.UUID | None] = mapped_column()
    state: Mapped[str] = mapped_column(String(16), default="executing", nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(64))
    retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    recovery_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    recovery_limit: Mapped[int] = mapped_column(Integer, default=3, server_default="3")
    # Frozen at dispatch: registration must judge the Run by what it advertised,
    # never by a setting that may have changed since.
    evidence_version: Mapped[int | None] = mapped_column(Integer)
    process_identity: Mapped[dict | None] = mapped_column(JSON)
    __table_args__ = (
        CheckConstraint(
            "state IN ('executing', 'pending', 'ready', 'failed')", name="ck_sl_finalize"
        ),
    )


class SuperLinkEvidencePackage(Base):
    """One host-prepared, immutable evidence package (delivery contract v3).

    ``request_digest`` answers "same request under this key?" and is the only
    idempotency comparison; ``digest`` protects the bytes. They are never
    interchangeable (contracts §7.9).
    """

    __tablename__ = "super_link_evidence_packages"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    space_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("super_link_spaces.id"), nullable=False)
    source_run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(store.Run.__table__.c.id), nullable=False
    )
    participant_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    goal_version: Mapped[int] = mapped_column(Integer, nullable=False)
    package_key: Mapped[uuid.UUID] = mapped_column(nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    digest: Mapped[str] = mapped_column(String(64), nullable=False)
    request_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    item_count: Mapped[int] = mapped_column(Integer, nullable=False)
    total_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    total_chars: Mapped[int] = mapped_column(Integer, nullable=False)
    declaration: Mapped[str] = mapped_column(String(32), nullable=False)
    note: Mapped[str] = mapped_column(String(500), nullable=False, default="", server_default="")
    manifest_json: Mapped[dict] = mapped_column(JSON, nullable=False)
    state: Mapped[str] = mapped_column(
        String(16), nullable=False, default="fixed", server_default="fixed"
    )
    message_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("super_link_messages.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("source_run_id", "package_key", name="uq_sl_evidence_package_key"),
        ForeignKeyConstraint(
            ["participant_id", "space_id"],
            ["super_link_participants.id", "super_link_participants.space_id"],
        ),
        Index("ix_sl_evidence_packages_space", "space_id", "created_at"),
        Index("ix_sl_evidence_packages_message", "message_id"),
        CheckConstraint("version >= 1", name="ck_sl_evidence_package_version"),
        CheckConstraint(
            "state IN ('fixed', 'registered', 'discarded')",
            name="ck_sl_evidence_package_state",
        ),
        CheckConstraint(
            "declaration IN ('materials_support', 'independent_verification', "
            "'no_material_facts')",
            name="ck_sl_evidence_package_declaration",
        ),
    )


class SuperLinkPrepareBudget(Base):
    """The single locked row that bounds prepare *attempts* per Run.

    Attempts (not packages) are the budget: a failed read must still cost, or a
    broken selector retries forever. The row lock is the concurrency fence;
    "insert then count" cannot enforce a ceiling.
    """

    __tablename__ = "super_link_evidence_prepare_budget"
    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(store.Run.__table__.c.id), primary_key=True
    )
    used_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        CheckConstraint("used_attempts >= 0", name="ck_sl_prepare_budget_nonnegative"),
    )


class SuperLinkPrepareAttempt(Base):
    """One prepare attempt; ``started`` rows are reserved-but-unknown.

    A crash after reservation leaves the row open and the credit consumed: the
    budget counts tries, so no later retry may refund it.
    """

    __tablename__ = "super_link_evidence_prepare_attempts"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    source_run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(store.Run.__table__.c.id), nullable=False
    )
    package_key: Mapped[uuid.UUID] = mapped_column(nullable=False)
    request_digest: Mapped[str | None] = mapped_column(String(64))
    declaration: Mapped[str | None] = mapped_column(String(32))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    outcome: Mapped[str] = mapped_column(String(24), nullable=False, default="started")
    error_code: Mapped[str | None] = mapped_column(String(64))

    __table_args__ = (
        UniqueConstraint("source_run_id", "id", name="uq_sl_prepare_attempt_run_id"),
        Index("ix_sl_prepare_attempts_run_started", "source_run_id", "started_at"),
        Index("ix_sl_prepare_attempts_run_key", "source_run_id", "package_key"),
        CheckConstraint(
            "outcome IN ('started', 'ok', 'rejected', 'failed', 'timeout', 'replayed')",
            name="ck_sl_prepare_attempt_outcome",
        ),
    )


class SuperLinkCorrectionChain(Base):
    """Chain-level revision budget and one-off human recovery credit.

    ``correction_credits`` is granted (max 1) only by an explicit human recovery
    action and consumed exactly once when ``dispatch_feedback`` enqueues a Run.
    """

    __tablename__ = "super_link_correction_chains"
    space_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("super_link_spaces.id"), primary_key=True
    )
    root_message_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("super_link_messages.id"), primary_key=True
    )
    revisions: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    no_progress_streak: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    last_issue_digest: Mapped[str | None] = mapped_column(String(64))
    correction_credits: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    halted_reason: Mapped[str | None] = mapped_column(String(32))
    halted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Set only when a credit actually bought a queued Run: it means "permitted
    # to dispatch again", never "the revision succeeded".
    resumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        CheckConstraint("correction_credits >= 0", name="ck_sl_correction_credits"),
        CheckConstraint(
            "halted_reason IS NULL OR halted_reason IN ('no_progress', 'limit')",
            name="ck_sl_correction_halted_reason",
        ),
    )


class SuperLinkReview(Base):
    """Independent inspection result, pinned to the immutable delivery and goal."""

    __tablename__ = "super_link_reviews"
    message_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("super_link_messages.id"), primary_key=True
    )
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    goal_version: Mapped[int] = mapped_column(Integer, nullable=False)
    verdict: Mapped[str] = mapped_column(String(16), nullable=False)
    explanation: Mapped[str] = mapped_column(Text, nullable=False)
    reviewer: Mapped[str] = mapped_column(String(200), nullable=False)
    admission_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    admission_attempted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    admission_error: Mapped[str | None] = mapped_column(String(64))
    admission_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    admission_limit: Mapped[int] = mapped_column(Integer, default=3, server_default="3")
    admission_held: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    attempt_limit: Mapped[int] = mapped_column(Integer, default=3, server_default="3")
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failure_kind: Mapped[str | None] = mapped_column(String(24))
    # v3 audit of what the inspector actually saw and when the host said it was.
    issues_json: Mapped[list | None] = mapped_column(JSON)
    evidence_digest: Mapped[str | None] = mapped_column(String(64))
    host_clock_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    review_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    review_finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    __table_args__ = (
        CheckConstraint(
            "verdict IN ('pass', 'caveat', 'block', 'incomplete')", name="ck_sl_review"
        ),
    )


class SuperLinkExecution(Base):
    """Execution acceptance, separate from transport receipt and inspection."""

    __tablename__ = "super_link_executions"
    message_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("super_link_messages.id"), primary_key=True
    )
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey(store.Run.__table__.c.id), unique=True)


class SuperLinkEvidence(Base):
    """Immutable, bounded UTF-8 evidence; never a peer's private history/path grant."""

    __tablename__ = "super_link_evidence"
    message_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("super_link_messages.id"), primary_key=True
    )
    rel_path: Mapped[str] = mapped_column(String(500), primary_key=True)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    # v3 metadata columns. NULL on historical rows and never back-filled: an
    # unlabelled row projects as "unattested", not as "host-verified".
    item_key: Mapped[str | None] = mapped_column(String(64))
    material_type: Mapped[str | None] = mapped_column(String(24))
    source_kind: Mapped[str | None] = mapped_column(String(24))
    source_ref: Mapped[str | None] = mapped_column(String(500))
    source_sha256: Mapped[str | None] = mapped_column(String(64))
    locator_json: Mapped[dict | None] = mapped_column(JSON)
    attests: Mapped[str | None] = mapped_column(String(64))
    collected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    source_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    source_time_unknown: Mapped[bool | None] = mapped_column(Boolean)
    supports: Mapped[str | None] = mapped_column(String(300))
    # An inbox item's ref is empty; this id is the only way back to the delivery.
    source_run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey(store.Run.__table__.c.id))
    source_message_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("super_link_messages.id")
    )
    verification_status: Mapped[str | None] = mapped_column(String(32))
    # Structured historical check records kept in order; never a flattened string.
    verification_scope_json: Mapped[list | None] = mapped_column(JSON)

    __table_args__ = (
        Index("ix_sl_evidence_source_message", "source_message_id"),
        CheckConstraint(
            "verification_status IS NULL OR verification_status IN "
            "('not_assessed', 'partial', 'passed_for_declared_checks', "
            "'failed_for_declared_checks', 'scope_unavailable')",
            name="ck_sl_evidence_verification_status",
        ),
    )


class SuperLinkInboxAccess(Base):
    """Informational deliveries visible at the start of one run, never live injection."""

    __tablename__ = "super_link_inbox_access"
    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(store.Run.__table__.c.id), primary_key=True
    )
    message_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("super_link_messages.id"), primary_key=True
    )


class SuperLinkReviewAttempt(Base):
    """Versioned inspector inputs and outcomes; only the current lease can complete."""

    __tablename__ = "super_link_review_attempts"
    message_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("super_link_messages.id"), primary_key=True
    )
    number: Mapped[int] = mapped_column(Integer, primary_key=True)
    reviewer: Mapped[str] = mapped_column(String(200))
    input_json: Mapped[dict] = mapped_column(JSON)
    model_snapshot: Mapped[dict | None] = mapped_column(JSON)
    verdict: Mapped[str] = mapped_column(String(16), default="incomplete")
    explanation: Mapped[str] = mapped_column(Text, default="inspection_pending")
    failure_kind: Mapped[str | None] = mapped_column(String(24))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SuperLinkFeedback(Base):
    """Coordinator-owned correction task; the reviewer never dispatches a Run."""

    __tablename__ = "super_link_feedback"
    message_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("super_link_messages.id"), primary_key=True
    )
    review_number: Mapped[int] = mapped_column(Integer)
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey(store.Run.__table__.c.id), unique=True
    )
    error_code: Mapped[str | None] = mapped_column(String(64))
    retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    attempt_limit: Mapped[int] = mapped_column(Integer, default=3, server_default="3")
    held: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")


class SuperLinkHandoff(Base):
    """One Run's opt-in handoff obligation and its business outcome.

    Deliberately not a column on ``runs`` and never inferred from model prose:
    ``outcome`` is written by the host transaction that owns the fact, while
    ``Run.status``/``SuperLinkFinalization.state`` keep their technical meaning.
    """

    __tablename__ = "super_link_handoffs"
    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(store.Run.__table__.c.id), primary_key=True
    )
    space_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("super_link_spaces.id"), nullable=False
    )
    participant_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    recipient_id: Mapped[uuid.UUID | None] = mapped_column()
    contract_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    goal_version: Mapped[int] = mapped_column(Integer, nullable=False)
    task_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    obligation: Mapped[str] = mapped_column(String(16), nullable=False)
    expected_relation: Mapped[str] = mapped_column(String(16), nullable=False)
    request_id: Mapped[uuid.UUID | None] = mapped_column()
    source_message_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("super_link_messages.id")
    )
    review_number: Mapped[int | None] = mapped_column(Integer)
    root_run_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    parent_run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey(store.Run.__table__.c.id))
    recovery_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    recovery_limit: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    outcome: Mapped[str] = mapped_column(String(24), nullable=False, default="pending")
    outcome_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    message_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("super_link_messages.id"))
    decision_key: Mapped[uuid.UUID | None] = mapped_column()
    decision_json: Mapped[dict | None] = mapped_column(JSON)
    error_code: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        UniqueConstraint("root_run_id", "recovery_index", name="uq_sl_handoff_recovery"),
        ForeignKeyConstraint(
            ["participant_id", "space_id"],
            ["super_link_participants.id", "super_link_participants.space_id"],
        ),
        ForeignKeyConstraint(
            ["recipient_id", "space_id"],
            ["super_link_participants.id", "super_link_participants.space_id"],
        ),
        Index("ix_super_link_handoffs_space_outcome", "space_id", "outcome", "run_id"),
        Index("ix_super_link_handoffs_source_message", "source_message_id"),
        CheckConstraint(
            "contract_version = 1", name="ck_sl_handoff_contract_version"
        ),
        CheckConstraint(
            "task_kind IN ('initial', 'execution', 'feedback', 'recovery', 'direct')",
            name="ck_sl_handoff_task_kind",
        ),
        CheckConstraint("obligation IN ('none', 'resolve_handoff')", name="ck_sl_handoff_obligation"),
        CheckConstraint(
            "expected_relation IN ('delivery', 'reply', 'revision', 'none')",
            name="ck_sl_handoff_relation",
        ),
        CheckConstraint(
            "outcome IN ('not_required', 'pending', 'registered', 'ended', "
            "'objection_recorded', 'missing', 'registration_failed')",
            name="ck_sl_handoff_outcome",
        ),
        CheckConstraint(
            "recovery_index IN (0, 1)", name="ck_sl_handoff_recovery_index"
        ),
        CheckConstraint("recovery_limit = 1", name="ck_sl_handoff_recovery_limit"),
        CheckConstraint("outcome_version >= 1", name="ck_sl_handoff_outcome_version"),
        CheckConstraint(
            "(obligation = 'none') = (expected_relation = 'none')",
            name="ck_sl_handoff_relation_obligation",
        ),
        CheckConstraint(
            "(recovery_index = 1) = (parent_run_id IS NOT NULL)",
            name="ck_sl_handoff_recovery_parent",
        ),
    )


class SuperLinkRecoveryAction(Base):
    """Owner-authenticated, idempotent recovery decisions. Never an approval override."""

    __tablename__ = "super_link_recovery_actions"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    space_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("super_link_spaces.id"))
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey(store.User.__table__.c.id))
    idempotency_key: Mapped[uuid.UUID] = mapped_column()
    request_json: Mapped[dict] = mapped_column(JSON)
    result_json: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    __table_args__ = (UniqueConstraint("space_id", "idempotency_key"),)


class SuperLinkEventHead(Base):
    """Per-space event frontier; the row lock serialises sequence allocation."""

    __tablename__ = "super_link_event_heads"

    space_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("super_link_spaces.id"), primary_key=True
    )
    stream_epoch: Mapped[uuid.UUID] = mapped_column(nullable=False, default=uuid.uuid4)
    last_seq: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )
    min_after: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )


class SuperLinkEvent(Base):
    """Committed, redacted fact; the database is authoritative and Redis only hints."""

    __tablename__ = "super_link_events"

    space_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("super_link_event_heads.space_id"), primary_key=True
    )
    stream_epoch: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    seq: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    event_id: Mapped[uuid.UUID] = mapped_column(nullable=False, default=uuid.uuid4, unique=True)
    transaction_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    change_key: Mapped[str] = mapped_column(String(200), nullable=False)
    type: Mapped[str] = mapped_column(String(64), nullable=False)
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    source_kind: Mapped[str] = mapped_column(String(32), nullable=False, default="space")
    source_id: Mapped[str | None] = mapped_column(String(64))
    participant_id: Mapped[uuid.UUID | None] = mapped_column()
    session_id: Mapped[uuid.UUID | None] = mapped_column()
    run_id: Mapped[uuid.UUID | None] = mapped_column()
    data_json: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    invalidate_json: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        UniqueConstraint("space_id", "stream_epoch", "change_key"),
        Index(
            "ix_super_link_events_pending",
            "notified_at",
            "space_id",
            "stream_epoch",
            "seq",
        ),
    )
