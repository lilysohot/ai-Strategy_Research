"""Host-prepared evidence packages (delivery contract v3), additive only.

Every column is nullable and every table is new, so existing messages, evidence
rows and Runs keep their meaning. Nothing is back-filled: a historical evidence
row still projects as "unattested" rather than gaining a host digest claim.

The prepare *attempt* budget is its own row (``used_attempts + 1`` under a row
lock) because "insert then count" cannot enforce a ceiling under concurrency.
"""

import sqlalchemy as sa
from alembic import op

revision = "sl_0008_evidence_packages"
down_revision = "sl_0007_handoffs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "super_link_evidence_packages",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("space_id", sa.UUID(), sa.ForeignKey("super_link_spaces.id"), nullable=False),
        sa.Column("source_run_id", sa.UUID(), sa.ForeignKey("runs.id"), nullable=False),
        sa.Column("participant_id", sa.UUID(), nullable=False),
        sa.Column("goal_version", sa.Integer(), nullable=False),
        sa.Column("package_key", sa.UUID(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("request_digest", sa.String(64), nullable=False),
        sa.Column("item_count", sa.Integer(), nullable=False),
        sa.Column("total_bytes", sa.Integer(), nullable=False),
        sa.Column("total_chars", sa.Integer(), nullable=False),
        sa.Column("declaration", sa.String(32), nullable=False),
        sa.Column("note", sa.String(500), nullable=False, server_default=""),
        sa.Column("manifest_json", sa.JSON(), nullable=False),
        sa.Column("state", sa.String(16), nullable=False, server_default="fixed"),
        sa.Column("message_id", sa.UUID(), sa.ForeignKey("super_link_messages.id")),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(
            ["participant_id", "space_id"],
            ["super_link_participants.id", "super_link_participants.space_id"],
        ),
        sa.UniqueConstraint("source_run_id", "package_key", name="uq_sl_evidence_package_key"),
        sa.CheckConstraint("version >= 1", name="ck_sl_evidence_package_version"),
        sa.CheckConstraint(
            "state IN ('fixed', 'registered', 'discarded')",
            name="ck_sl_evidence_package_state",
        ),
        sa.CheckConstraint(
            "declaration IN ('materials_support', 'independent_verification', 'no_material_facts')",
            name="ck_sl_evidence_package_declaration",
        ),
    )
    op.create_index(
        "ix_sl_evidence_packages_space",
        "super_link_evidence_packages",
        ["space_id", "created_at"],
    )
    op.create_index(
        "ix_sl_evidence_packages_message",
        "super_link_evidence_packages",
        ["message_id"],
    )

    op.create_table(
        "super_link_evidence_prepare_budget",
        sa.Column("run_id", sa.UUID(), sa.ForeignKey("runs.id"), primary_key=True),
        sa.Column("used_attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint("used_attempts >= 0", name="ck_sl_prepare_budget_nonnegative"),
    )

    op.create_table(
        "super_link_evidence_prepare_attempts",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("source_run_id", sa.UUID(), sa.ForeignKey("runs.id"), nullable=False),
        sa.Column("package_key", sa.UUID(), nullable=False),
        sa.Column("request_digest", sa.String(64)),
        sa.Column("declaration", sa.String(32)),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("outcome", sa.String(24), nullable=False, server_default="started"),
        sa.Column("error_code", sa.String(64)),
        sa.UniqueConstraint("source_run_id", "id", name="uq_sl_prepare_attempt_run_id"),
        sa.CheckConstraint(
            "outcome IN ('started', 'ok', 'rejected', 'failed', 'timeout', 'replayed')",
            name="ck_sl_prepare_attempt_outcome",
        ),
    )
    op.create_index(
        "ix_sl_prepare_attempts_run_started",
        "super_link_evidence_prepare_attempts",
        ["source_run_id", "started_at"],
    )
    op.create_index(
        "ix_sl_prepare_attempts_run_key",
        "super_link_evidence_prepare_attempts",
        ["source_run_id", "package_key"],
    )

    op.create_table(
        "super_link_correction_chains",
        sa.Column("space_id", sa.UUID(), sa.ForeignKey("super_link_spaces.id"), primary_key=True),
        sa.Column(
            "root_message_id",
            sa.UUID(),
            sa.ForeignKey("super_link_messages.id"),
            primary_key=True,
        ),
        sa.Column("revisions", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("no_progress_streak", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_issue_digest", sa.String(64)),
        sa.Column("correction_credits", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("halted_reason", sa.String(32)),
        sa.Column("halted_at", sa.DateTime(timezone=True)),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint("correction_credits >= 0", name="ck_sl_correction_credits"),
        sa.CheckConstraint(
            "halted_reason IS NULL OR halted_reason IN ('no_progress', 'limit')",
            name="ck_sl_correction_halted_reason",
        ),
    )

    # v3 evidence metadata: NULL on every historical row, no defaults applied.
    for column in (
        sa.Column("item_key", sa.String(64)),
        sa.Column("material_type", sa.String(24)),
        sa.Column("source_kind", sa.String(24)),
        sa.Column("source_ref", sa.String(500)),
        sa.Column("source_sha256", sa.String(64)),
        sa.Column("locator_json", sa.JSON()),
        sa.Column("attests", sa.String(64)),
        sa.Column("collected_at", sa.DateTime(timezone=True)),
        sa.Column("source_time", sa.DateTime(timezone=True)),
        sa.Column("source_time_unknown", sa.Boolean()),
        sa.Column("supports", sa.String(300)),
        sa.Column("source_run_id", sa.UUID(), sa.ForeignKey("runs.id")),
        sa.Column("source_message_id", sa.UUID(), sa.ForeignKey("super_link_messages.id")),
        sa.Column("verification_status", sa.String(32)),
        sa.Column("verification_scope_json", sa.JSON()),
    ):
        op.add_column("super_link_evidence", column)
    op.create_check_constraint(
        "ck_sl_evidence_verification_status",
        "super_link_evidence",
        "verification_status IS NULL OR verification_status IN "
        "('not_assessed', 'partial', 'passed_for_declared_checks', "
        "'failed_for_declared_checks', 'scope_unavailable')",
    )
    op.create_index(
        "ix_sl_evidence_source_message",
        "super_link_evidence",
        ["source_message_id"],
    )

    for column in (
        sa.Column("issues_json", sa.JSON()),
        sa.Column("evidence_digest", sa.String(64)),
        sa.Column("host_clock_at", sa.DateTime(timezone=True)),
        sa.Column("review_started_at", sa.DateTime(timezone=True)),
        sa.Column("review_finished_at", sa.DateTime(timezone=True)),
    ):
        op.add_column("super_link_reviews", column)

    op.add_column("super_link_messages", sa.Column("evidence_declaration", sa.String(32)))
    op.add_column("super_link_messages", sa.Column("correction_root_id", sa.UUID()))
    op.add_column(
        "super_link_messages",
        sa.Column("revision_index", sa.Integer(), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    op.drop_column("super_link_messages", "revision_index")
    op.drop_column("super_link_messages", "correction_root_id")
    op.drop_column("super_link_messages", "evidence_declaration")
    for name in (
        "review_finished_at",
        "review_started_at",
        "host_clock_at",
        "evidence_digest",
        "issues_json",
    ):
        op.drop_column("super_link_reviews", name)
    op.drop_index("ix_sl_evidence_source_message", table_name="super_link_evidence")
    op.drop_constraint("ck_sl_evidence_verification_status", "super_link_evidence", type_="check")
    for name in (
        "verification_scope_json",
        "verification_status",
        "source_message_id",
        "source_run_id",
        "supports",
        "source_time_unknown",
        "source_time",
        "collected_at",
        "attests",
        "locator_json",
        "source_sha256",
        "source_ref",
        "source_kind",
        "material_type",
        "item_key",
    ):
        op.drop_column("super_link_evidence", name)
    op.drop_table("super_link_correction_chains")
    op.drop_index(
        "ix_sl_prepare_attempts_run_key", table_name="super_link_evidence_prepare_attempts"
    )
    op.drop_index(
        "ix_sl_prepare_attempts_run_started",
        table_name="super_link_evidence_prepare_attempts",
    )
    op.drop_table("super_link_evidence_prepare_attempts")
    op.drop_table("super_link_evidence_prepare_budget")
    op.drop_index("ix_sl_evidence_packages_message", table_name="super_link_evidence_packages")
    op.drop_index("ix_sl_evidence_packages_space", table_name="super_link_evidence_packages")
    op.drop_table("super_link_evidence_packages")
