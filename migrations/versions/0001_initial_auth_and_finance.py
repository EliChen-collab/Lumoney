"""Initial Lumoney user, settings, transaction and session schema."""
from alembic import op
import sqlalchemy as sa
revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None
def upgrade():
    op.create_table("users", sa.Column("id",sa.String(36),primary_key=True),sa.Column("email",sa.String(320),nullable=False),sa.Column("password_hash",sa.String(512),nullable=False),sa.Column("email_verified",sa.Boolean(),nullable=False,server_default=sa.false()),sa.Column("is_active",sa.Boolean(),nullable=False,server_default=sa.true()),sa.Column("created_at",sa.DateTime(timezone=True),nullable=False),sa.Column("updated_at",sa.DateTime(timezone=True),nullable=False))
    op.create_index("ix_users_email","users",["email"],unique=True)
    op.create_table("user_settings",sa.Column("user_id",sa.String(36),sa.ForeignKey("users.id",ondelete="CASCADE"),primary_key=True),sa.Column("language",sa.String(16),nullable=False,server_default="en"),sa.Column("region",sa.String(2),nullable=False,server_default="CA"),sa.Column("currency",sa.String(3),nullable=False,server_default="CAD"),sa.Column("date_format",sa.String(24),nullable=False,server_default="YYYY-MM-DD"),sa.Column("number_format",sa.String(24),nullable=False,server_default="1,234.56"),sa.Column("timezone",sa.String(64),nullable=False,server_default="America/Vancouver"),sa.Column("theme",sa.String(16),nullable=False,server_default="system"))
    op.create_table("categories",sa.Column("id",sa.String(36),primary_key=True),sa.Column("user_id",sa.String(36),sa.ForeignKey("users.id",ondelete="CASCADE"),nullable=False),sa.Column("name",sa.String(80),nullable=False),sa.Column("kind",sa.String(16),nullable=False,server_default="expense"),sa.Column("created_at",sa.DateTime(timezone=True),nullable=False),sa.UniqueConstraint("user_id","name","kind",name="uq_category_user_name_kind"))
    op.create_index("ix_categories_user_id","categories",["user_id"])
    op.create_table("transactions",sa.Column("id",sa.String(36),primary_key=True),sa.Column("user_id",sa.String(36),sa.ForeignKey("users.id",ondelete="CASCADE"),nullable=False),sa.Column("external_id",sa.String(128),nullable=False),sa.Column("kind",sa.String(16),nullable=False,server_default="expense"),sa.Column("description",sa.String(500),nullable=False),sa.Column("merchant",sa.String(200),nullable=False,server_default=""),sa.Column("amount",sa.Numeric(20,6),nullable=False),sa.Column("currency",sa.String(3),nullable=False),sa.Column("transaction_date",sa.Date(),nullable=False),sa.Column("category",sa.String(80),nullable=False,server_default="Other"),sa.Column("status",sa.String(16),nullable=False,server_default="confirmed"),sa.Column("source",sa.String(24),nullable=False,server_default="manual"),sa.Column("created_at",sa.DateTime(timezone=True),nullable=False),sa.Column("updated_at",sa.DateTime(timezone=True),nullable=False),sa.UniqueConstraint("user_id","external_id",name="uq_transaction_user_external_id"))
    op.create_index("ix_transactions_user_date","transactions",["user_id","transaction_date"])
    op.create_index("ix_transactions_user_currency","transactions",["user_id","currency"])
    op.create_table("auth_sessions",sa.Column("id",sa.String(36),primary_key=True),sa.Column("user_id",sa.String(36),sa.ForeignKey("users.id",ondelete="CASCADE"),nullable=False),sa.Column("token_hash",sa.String(64),nullable=False),sa.Column("csrf_token",sa.String(64),nullable=False),sa.Column("created_at",sa.DateTime(timezone=True),nullable=False),sa.Column("expires_at",sa.DateTime(timezone=True),nullable=False),sa.Column("revoked_at",sa.DateTime(timezone=True)),sa.Column("user_agent_hash",sa.String(64),nullable=False,server_default=""),sa.UniqueConstraint("token_hash"))
    op.create_index("ix_auth_sessions_user_id","auth_sessions",["user_id"])
    op.create_table("email_action_tokens",sa.Column("id",sa.String(36),primary_key=True),sa.Column("user_id",sa.String(36),sa.ForeignKey("users.id",ondelete="CASCADE"),nullable=False),sa.Column("token_hash",sa.String(64),nullable=False,unique=True),sa.Column("purpose",sa.String(24),nullable=False),sa.Column("created_at",sa.DateTime(timezone=True),nullable=False),sa.Column("expires_at",sa.DateTime(timezone=True),nullable=False),sa.Column("used_at",sa.DateTime(timezone=True)))
    op.create_index("ix_email_action_tokens_user_id","email_action_tokens",["user_id"])
    op.create_table("legacy_imports",sa.Column("id",sa.String(36),primary_key=True),sa.Column("user_id",sa.String(36),sa.ForeignKey("users.id",ondelete="CASCADE"),nullable=False),sa.Column("source",sa.String(32),nullable=False),sa.Column("source_record_id",sa.String(128),nullable=False),sa.Column("imported_at",sa.DateTime(timezone=True),nullable=False),sa.UniqueConstraint("user_id","source","source_record_id",name="uq_legacy_import_source_record"))
def downgrade():
    op.drop_table("legacy_imports")
    op.drop_index("ix_email_action_tokens_user_id",table_name="email_action_tokens"); op.drop_table("email_action_tokens")
    op.drop_index("ix_auth_sessions_user_id",table_name="auth_sessions"); op.drop_table("auth_sessions")
    op.drop_index("ix_transactions_user_currency",table_name="transactions"); op.drop_index("ix_transactions_user_date",table_name="transactions"); op.drop_table("transactions")
    op.drop_index("ix_categories_user_id",table_name="categories"); op.drop_table("categories")
    op.drop_table("user_settings"); op.drop_index("ix_users_email",table_name="users"); op.drop_table("users")
