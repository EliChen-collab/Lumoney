"""SQLAlchemy persistence layer for Lumoney (SQLite development, PostgreSQL production)."""
from __future__ import annotations
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from dotenv import load_dotenv
load_dotenv(Path(__file__).resolve().parent / ".env")

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Index, Numeric, String, Text, UniqueConstraint, create_engine, event
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker
APP_ENV = os.getenv("APP_ENV", "development").lower()
DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./data/lumoney.db")
class Base(DeclarativeBase):
    pass
class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(512), nullable=False)
    email_verified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc), nullable=False)
    settings: Mapped["UserSettings"] = relationship(back_populates="user", cascade="all, delete-orphan", uselist=False)
    transactions: Mapped[list["Transaction"]] = relationship(back_populates="user", cascade="all, delete-orphan")
    categories: Mapped[list["Category"]] = relationship(back_populates="user", cascade="all, delete-orphan")
class UserSettings(Base):
    __tablename__ = "user_settings"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    language: Mapped[str] = mapped_column(String(16), default="en", nullable=False)
    region: Mapped[str] = mapped_column(String(2), default="CA", nullable=False)
    currency: Mapped[str] = mapped_column(String(3), default="CAD", nullable=False)
    date_format: Mapped[str] = mapped_column(String(24), default="YYYY-MM-DD", nullable=False)
    number_format: Mapped[str] = mapped_column(String(24), default="1,234.56", nullable=False)
    timezone: Mapped[str] = mapped_column(String(64), default="America/Vancouver", nullable=False)
    theme: Mapped[str] = mapped_column(String(16), default="system", nullable=False)
    tax_profile: Mapped[Optional[str]] = mapped_column(Text, default="{}", nullable=True)
    encrypted_tax_profile: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    encrypted_budgets: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    user: Mapped[User] = relationship(back_populates="settings")
class Category(Base):
    __tablename__ = "categories"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), default="expense", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)
    user: Mapped[User] = relationship(back_populates="categories")
    __table_args__ = (UniqueConstraint("user_id", "name", "kind", name="uq_category_user_name_kind"),)
class Transaction(Base):
    __tablename__ = "transactions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    external_id: Mapped[str] = mapped_column(String(128), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), default="expense", nullable=False)
    description: Mapped[str] = mapped_column(String(500), nullable=False)
    merchant: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    amount: Mapped[float] = mapped_column(Numeric(20, 6), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    transaction_date: Mapped[datetime] = mapped_column(Date, nullable=False)
    category: Mapped[str] = mapped_column(String(80), default="Other", nullable=False)
    tax_amount: Mapped[float] = mapped_column(Numeric(20, 6), default=0, nullable=False)
    tax_details: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    encrypted_payload: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="confirmed", nullable=False)
    source: Mapped[str] = mapped_column(String(24), default="manual", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc), nullable=False)
    user: Mapped[User] = relationship(back_populates="transactions")
    __table_args__ = (UniqueConstraint("user_id", "external_id", name="uq_transaction_user_external_id"), Index("ix_transactions_user_date", "user_id", "transaction_date"), Index("ix_transactions_user_currency", "user_id", "currency"))
class AuthSession(Base):
    __tablename__ = "auth_sessions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    csrf_token: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    user_agent_hash: Mapped[str] = mapped_column(String(64), default="", nullable=False)
class EmailActionToken(Base):
    __tablename__ = "email_action_tokens"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    purpose: Mapped[str] = mapped_column(String(24), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
class LegacyImport(Base):
    __tablename__ = "legacy_imports"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    source_record_id: Mapped[str] = mapped_column(String(128), nullable=False)
    imported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)
    __table_args__ = (UniqueConstraint("user_id", "source", "source_record_id", name="uq_legacy_import_source_record"),)
def _make_engine(url: str):
    if url.startswith("sqlite:///"):
        Path(url.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
        engine = create_engine(url, connect_args={"check_same_thread": False}, pool_pre_ping=True)
        @event.listens_for(engine, "connect")
        def _sqlite_foreign_keys(dbapi_connection, _):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()
        return engine
    return create_engine(url, pool_pre_ping=True, pool_recycle=1800)
engine = _make_engine(DATABASE_URL)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
def configure_database(url: str, create_schema: bool = False):
    global engine, SessionLocal
    engine.dispose()
    engine = _make_engine(url)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    if create_schema:
        Base.metadata.create_all(engine)
    return engine
def init_development_database():
    if APP_ENV == "production":
        raise RuntimeError("Production schema must be managed with Alembic migrations.")
    if DATABASE_URL.startswith("sqlite:///"):
        Base.metadata.create_all(engine)
        from sqlalchemy import inspect, text
        columns={column["name"] for column in inspect(engine).get_columns("transactions")}
        with engine.begin() as connection:
            if "tax_amount" not in columns:
                connection.execute(text("ALTER TABLE transactions ADD COLUMN tax_amount NUMERIC(20, 6) NOT NULL DEFAULT 0"))
            if "tax_details" not in columns:
                connection.execute(text("ALTER TABLE transactions ADD COLUMN tax_details TEXT"))
            if "encrypted_payload" not in columns:
                connection.execute(text("ALTER TABLE transactions ADD COLUMN encrypted_payload TEXT"))
        settings_columns={column["name"] for column in inspect(engine).get_columns("user_settings")}
        with engine.begin() as connection:
            if "tax_profile" not in settings_columns:
                connection.execute(text("ALTER TABLE user_settings ADD COLUMN tax_profile TEXT DEFAULT '{}'"))
            if "encrypted_tax_profile" not in settings_columns:
                connection.execute(text("ALTER TABLE user_settings ADD COLUMN encrypted_tax_profile TEXT"))
            if "encrypted_budgets" not in settings_columns:
                connection.execute(text("ALTER TABLE user_settings ADD COLUMN encrypted_budgets TEXT"))
        # One-time encrypt-and-scrub migration for existing SQLite development records.
        from data_encryption import encrypt_json
        import json
        with engine.begin() as connection:
            rows=connection.execute(text("SELECT id,user_id,external_id,kind,description,merchant,amount,currency,transaction_date,category,tax_amount,tax_details,status,created_at FROM transactions WHERE encrypted_payload IS NULL")).mappings().all()
            for row in rows:
                try: tax_details=json.loads(row["tax_details"]) if row["tax_details"] else None
                except (TypeError,ValueError): tax_details=None
                payload={"type":row["kind"],"reason":row["description"],"merchant":row["merchant"],"amount":float(row["amount"] or 0),"currency":row["currency"],"date":row["transaction_date"].isoformat() if hasattr(row["transaction_date"],"isoformat") else str(row["transaction_date"]),"category":row["category"],"taxAmount":float(row["tax_amount"] or 0),"taxDetails":tax_details,"status":row["status"],"createdAt":row["created_at"].isoformat() if hasattr(row["created_at"],"isoformat") else str(row["created_at"])}
                encrypted=encrypt_json(payload,f"transaction:{row['id']}:{row['user_id']}")
                connection.execute(text("UPDATE transactions SET encrypted_payload=:enc,kind='encrypted',description='[encrypted]',merchant='',amount=0,currency='XXX',transaction_date='1970-01-01',category='Encrypted',tax_amount=0,tax_details=NULL,status='encrypted' WHERE id=:id"),{"enc":encrypted,"id":row["id"]})
            settings=connection.execute(text("SELECT user_id,tax_profile FROM user_settings WHERE encrypted_tax_profile IS NULL AND tax_profile IS NOT NULL AND tax_profile NOT IN ('{}','')")).mappings().all()
            for row in settings:
                try: profile=json.loads(row["tax_profile"] or "{}")
                except (TypeError,ValueError): profile={}
                encrypted=encrypt_json(profile,f"settings:{row['user_id']}:tax_profile")
                connection.execute(text("UPDATE user_settings SET encrypted_tax_profile=:enc,tax_profile='{}' WHERE user_id=:uid"),{"enc":encrypted,"uid":row["user_id"]})
def db_session():
    return SessionLocal()
