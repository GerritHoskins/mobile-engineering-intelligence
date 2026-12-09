"""create release_file: repo file paths at each release tag

Stack frames are mapped to repo paths only when the path exists at the
event's release (app.incidents.frames).

Revision ID: b3f1c2d4e5a6
Revises: aa40d7ade3a7
Create Date: 2026-12-09
"""

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision = "b3f1c2d4e5a6"
down_revision = "aa40d7ade3a7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "release_file",
        sa.Column("org", sa.Text(), primary_key=True),
        sa.Column("version", sa.Text(), primary_key=True),
        sa.Column("path", sa.Text(), primary_key=True),
    )


def downgrade() -> None:
    op.drop_table("release_file")
