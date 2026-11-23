"""One opt-in handoff obligation per Run, with its own business outcome.

Adds only an optional table. Historical Runs are deliberately not backfilled: a
missing row projects as undetermined, never as a successful handoff, and the
upgrade never re-creates or re-runs research.
"""

import sqlalchemy as sa
from alembic import op

revision = "sl_0007_handoffs"
down_revision = "sl_0006_events"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "super_link_handoffs",
        sa.Column("run_id", sa.UUID(), sa.ForeignKey("runs.id"), primary_key=True),
        sa.Column(
            "space_id", sa.UUID(), sa.ForeignKey("super_link_spaces.id"), nullable=False
        ),
        sa.Column("participant_id", sa.UUID(), nullable=False),
        sa.Column("recipient_id", sa.UUID()),
        sa.Column("contract_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("goal_version", sa.Integer(), nullable=False),
        sa.Column("task_kind", sa.String(16), nullable=False),
        sa.Column("obligation", sa.String(16), nullable=False),
        sa.Column("expected_relation", sa.String(16), nullable=False),
        sa.Column("request_id", sa.UUID()),
        sa.Column("source_message_id", sa.UUID(), sa.ForeignKey("super_link_messages.id")),
        sa.Column("review_number", sa.Integer()),
        sa.Column("root_run_id", sa.UUID(), nullable=False),
        sa.Column("parent_run_id", sa.UUID(), sa.ForeignKey("runs.id")),
        sa.Column("recovery_index", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("recovery_limit", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("outcome", sa.String(24), nullable=False, server_default="pending"),
        sa.Column("outcome_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("message_id", sa.UUID(), sa.ForeignKey("super_link_messages.id")),
        sa.Column("decision_key", sa.UUID()),
        sa.Column("decision_json", sa.JSON()),
        sa.Column("error_code", sa.String(64)),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(
            ["participant_id", "space_id"],
            ["super_link_participants.id", "super_link_participants.space_id"],
        ),
        sa.ForeignKeyConstraint(
            ["recipient_id", "space_id"],
            ["super_link_participants.id", "super_link_participants.space_id"],
        ),
        sa.UniqueConstraint("root_run_id", "recovery_index", name="uq_sl_handoff_recovery"),
        sa.CheckConstraint("contract_version = 1", name="ck_sl_handoff_contract_version"),
        sa.CheckConstraint(
            "task_kind IN ('initial', 'execution', 'feedback', 'recovery', 'direct')",
            name="ck_sl_handoff_task_kind",
        ),
        sa.CheckConstraint(
            "obligation IN ('none', 'resolve_handoff')", name="ck_sl_handoff_obligation"
        ),
        sa.CheckConstraint(
            "expected_relation IN ('delivery', 'reply', 'revision', 'none')",
            name="ck_sl_handoff_relation",
        ),
        sa.CheckConstraint(
            "outcome IN ('not_required', 'pending', 'registered', 'ended', "
            "'objection_recorded', 'missing', 'registration_failed')",
            name="ck_sl_handoff_outcome",
        ),
        sa.CheckConstraint("recovery_index IN (0, 1)", name="ck_sl_handoff_recovery_index"),
        sa.CheckConstraint("recovery_limit = 1", name="ck_sl_handoff_recovery_limit"),
        sa.CheckConstraint("outcome_version >= 1", name="ck_sl_handoff_outcome_version"),
        sa.CheckConstraint(
            "(obligation = 'none') = (expected_relation = 'none')",
            name="ck_sl_handoff_relation_obligation",
        ),
        sa.CheckConstraint(
            "(recovery_index = 1) = (parent_run_id IS NOT NULL)",
            name="ck_sl_handoff_recovery_parent",
        ),
    )
    op.create_index(
        "ix_super_link_handoffs_space_outcome",
        "super_link_handoffs",
        ["space_id", "outcome", "run_id"],
    )
    op.create_index(
        "ix_super_link_handoffs_source_message",
        "super_link_handoffs",
        ["source_message_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_super_link_handoffs_source_message", table_name="super_link_handoffs")
    op.drop_index("ix_super_link_handoffs_space_outcome", table_name="super_link_handoffs")
    op.drop_table("super_link_handoffs")
