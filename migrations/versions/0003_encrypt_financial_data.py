"""Encrypt private transaction fields and tax profiles at rest with AES-256-GCM."""
from alembic import op
import sqlalchemy as sa
import json
from data_encryption import encrypt_json
revision = "0003_encrypt_financial_data"
down_revision = "0002_transaction_tax"
branch_labels = None
depends_on = None
def upgrade():
    op.add_column("transactions", sa.Column("encrypted_payload", sa.Text(), nullable=True))
    op.add_column("user_settings", sa.Column("encrypted_tax_profile", sa.Text(), nullable=True))
    op.add_column("user_settings", sa.Column("encrypted_budgets", sa.Text(), nullable=True))
    bind=op.get_bind()
    rows=bind.execute(sa.text("SELECT id,user_id,external_id,kind,description,merchant,amount,currency,transaction_date,category,tax_amount,tax_details,status,created_at FROM transactions")).mappings().all()
    for row in rows:
        try: tax=json.loads(row["tax_details"]) if row["tax_details"] else None
        except (TypeError,ValueError): tax=None
        payload={"type":row["kind"],"reason":row["description"],"merchant":row["merchant"],"amount":float(row["amount"] or 0),"currency":row["currency"],"date":row["transaction_date"].isoformat() if hasattr(row["transaction_date"],"isoformat") else str(row["transaction_date"]),"category":row["category"],"taxAmount":float(row["tax_amount"] or 0),"taxDetails":tax,"status":row["status"],"createdAt":row["created_at"].isoformat() if hasattr(row["created_at"],"isoformat") else str(row["created_at"])}
        encrypted=encrypt_json(payload,f"transaction:{row['id']}:{row['user_id']}")
        bind.execute(sa.text("UPDATE transactions SET encrypted_payload=:enc,kind='encrypted',description='[encrypted]',merchant='',amount=0,currency='XXX',transaction_date='1970-01-01',category='Encrypted',tax_amount=0,tax_details=NULL,status='encrypted' WHERE id=:id"),{"enc":encrypted,"id":row["id"]})
    settings=bind.execute(sa.text("SELECT user_id,tax_profile FROM user_settings WHERE tax_profile IS NOT NULL AND tax_profile NOT IN ('{}','')")).mappings().all()
    for row in settings:
        try: profile=json.loads(row["tax_profile"] or "{}")
        except (TypeError,ValueError): profile={}
        encrypted=encrypt_json(profile,f"settings:{row['user_id']}:tax_profile")
        bind.execute(sa.text("UPDATE user_settings SET encrypted_tax_profile=:enc,tax_profile='{}' WHERE user_id=:uid"),{"enc":encrypted,"uid":row["user_id"]})
def downgrade():
    raise RuntimeError("Downgrade is intentionally blocked: encrypted private data must not be silently discarded or restored as plaintext.")
