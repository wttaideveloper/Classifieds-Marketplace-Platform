"""Enterprises created by approving an individual provider were stored as status 'approved', which the Enterprise API cannot return (500)

Revision ID: p5a9c3e7f1b4
Revises: o4f8d2b6e1a3
"""
from typing import Sequence, Union

from alembic import op

revision: str = "p5a9c3e7f1b4"
down_revision: Union[str, None] = "o4f8d2b6e1a3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("UPDATE enterprises SET status = 'active' WHERE status = 'approved'")


def downgrade() -> None:
    pass                                    # the old value was a mistake; there is nothing to restore
