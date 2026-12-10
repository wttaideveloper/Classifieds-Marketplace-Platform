"""Digital or physical products, the countries a product ships to, and a business's base currency.

Revision ID: f5c9a2e7b1d4
Revises: e4b8d1f6a3c9

products.product_kind             "physical" (every existing product) or "digital"
products.shipping_countries       NULL = ships everywhere (every existing product), else ",IN,US,"
enterprises.base_currency         NULL until the business chooses one

New nullable or defaulted columns only; nothing a buyer sees changes until a seller sets them.
"""
import sqlalchemy as sa
from alembic import op

revision = "f5c9a2e7b1d4"
down_revision = "e4b8d1f6a3c9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("products", sa.Column("product_kind", sa.String(10), nullable=False, server_default="physical"))
    op.add_column("products", sa.Column("shipping_countries", sa.Text))
    op.add_column("enterprises", sa.Column("base_currency", sa.String(3)))


def downgrade() -> None:
    op.drop_column("enterprises", "base_currency")
    op.drop_column("products", "shipping_countries")
    op.drop_column("products", "product_kind")
