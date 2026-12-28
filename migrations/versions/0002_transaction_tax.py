"""Persist transaction sales-tax details."""
from alembic import op
import sqlalchemy as sa
revision = "0002_transaction_tax"
down_revision = "0001_initial"
branch_labels = None
depends_on = None
def upgrade():
    op.add_column("transactions", sa.Column("tax_amount", sa.Numeric(20,6), nullable=False, server_default="0"))
    op.add_column("transactions", sa.Column("tax_details", sa.Text(), nullable=True))
    op.add_column("user_settings", sa.Column("tax_profile", sa.Text(), nullable=True, server_default="{}"))
def downgrade():
    op.drop_column("user_settings", "tax_profile")
    op.drop_column("transactions", "tax_details")
    op.drop_column("transactions", "tax_amount")
