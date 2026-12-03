"""users.sign_in_allowed: the Admin's decision on IAP sign-in access.

Revision ID: 0002
Revises: 0001
"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("sign_in_allowed", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        schema="ct",
    )


def downgrade() -> None:
    op.drop_column("users", "sign_in_allowed", schema="ct")
