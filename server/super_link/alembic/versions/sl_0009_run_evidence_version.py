"""Freeze the advertised evidence-contract version per Run.

Registration used to compare the submitted content against the *current* global
setting, so flipping the config could accept v3 on a connection that never
advertised it, or reject v3 on one that did. The advertised version is now
captured when the Run is prepared and read back at registration; the column is
nullable so Runs prepared before this revision keep the legacy behavior.
"""

import sqlalchemy as sa
from alembic import op

revision = "sl_0009_run_evidence_version"
down_revision = "sl_0008_evidence_packages"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "super_link_finalizations",
        sa.Column("evidence_version", sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("super_link_finalizations", "evidence_version")
