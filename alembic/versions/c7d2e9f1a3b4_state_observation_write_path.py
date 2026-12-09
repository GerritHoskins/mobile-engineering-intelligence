"""state_observation: org, received_at, producer idempotency key

Prepares state_observation for production writers (design: state observation
write path). Every other table is org-scoped; this one was not, so two orgs'
observations for the same subject_id would merge. Existing rows (seed data)
are backfilled to the demo org.

- org: scopes every read and write; no default after backfill, so a writer
  that forgets it fails loudly.
- received_at: server time of the write. Breaks observed_at ties
  deterministically and makes producer clock skew visible.
- producer_event_id: the producer's own id for one observation; unique per
  (org, source), so a retried batch is a no-op. NULL for seed rows (NULLs
  never collide in a Postgres unique constraint).

Revision ID: c7d2e9f1a3b4
Revises: b3f1c2d4e5a6
Create Date: 2026-12-09
"""

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "c7d2e9f1a3b4"
down_revision = "b3f1c2d4e5a6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("state_observation", sa.Column("org", sa.Text(), nullable=False, server_default="demo"))
    op.alter_column("state_observation", "org", server_default=None)
    op.add_column(
        "state_observation",
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.add_column("state_observation", sa.Column("producer_event_id", sa.Text(), nullable=True))
    op.create_unique_constraint(
        "uq_state_observation_producer_event", "state_observation", ["org", "source", "producer_event_id"]
    )
    op.drop_index("ix_state_observation_subject_domain", table_name="state_observation")
    op.create_index(
        "ix_state_observation_latest",
        "state_observation",
        ["org", "subject_type", "subject_id", "domain", "source", "key", sa.text("observed_at DESC")],
    )


def downgrade() -> None:
    op.drop_index("ix_state_observation_latest", table_name="state_observation")
    op.create_index(
        "ix_state_observation_subject_domain", "state_observation", ["subject_type", "subject_id", "domain"]
    )
    op.drop_constraint("uq_state_observation_producer_event", "state_observation", type_="unique")
    op.drop_column("state_observation", "producer_event_id")
    op.drop_column("state_observation", "received_at")
    op.drop_column("state_observation", "org")
