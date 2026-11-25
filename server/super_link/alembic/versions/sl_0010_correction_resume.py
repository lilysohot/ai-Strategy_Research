"""Record when a correction credit actually resumed a halted chain.

The credit is granted once per chain and never rewrites ``halted_*``. The new
``resumed_at`` is written only when that credit is consumed by a dispatch that
really queued a Run, inside the same transaction, so a failed enqueue leaves it
untouched. It marks permission to dispatch again, not a successful revision.
"""

import sqlalchemy as sa
from alembic import op

revision = "sl_0010_correction_resume"
down_revision = "sl_0009_run_evidence_version"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "super_link_correction_chains",
        sa.Column("resumed_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("super_link_correction_chains", "resumed_at")
