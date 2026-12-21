"""Product and Service wishlists.

Revision ID: s8d3f6b1c4a9
Revises: r7c2e5a9b3d6
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "s8d3f6b1c4a9"
down_revision = "r7c2e5a9b3d6"
branch_labels = None
depends_on = None


def upgrade():
    for kind in ("product", "service"):
        table = f"{kind}_wishlist_items"
        op.create_table(
            table,
            sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
            sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
            sa.Column(f"{kind}_id", postgresql.UUID(as_uuid=True), sa.ForeignKey(f"{kind}s.id", ondelete="CASCADE"), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("user_id", f"{kind}_id", name=f"uq_{kind}_wishlist_user_{kind}"),
        )
        op.create_index(f"ix_{table}_user_id", table, ["user_id"])
        op.create_index(f"ix_{table}_{kind}_id", table, [f"{kind}_id"])


def downgrade():
    for kind in ("service", "product"):
        table = f"{kind}_wishlist_items"
        op.drop_index(f"ix_{table}_{kind}_id", table_name=table)
        op.drop_index(f"ix_{table}_user_id", table_name=table)
        op.drop_table(table)
