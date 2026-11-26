"""Database tables (schema `vp`). Changes go through Alembic migrations, never create_all() in production."""
import uuid
from datetime import datetime

from sqlalchemy import (BigInteger, Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text,
                        func, text)
from sqlalchemy.dialects.postgresql import INET, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base

SCHEMA = "vp"


def _now():
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        Index("users_email_lower_uq", func.lower(text("email")), unique=True),
        CheckConstraint("role in ('user','admin')", name="users_role_ck"),
        CheckConstraint("credits >= 0", name="users_credits_ck"),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(254), nullable=False)
    name: Mapped[str | None] = mapped_column(String(80))
    password_hash: Mapped[str | None] = mapped_column(String(255))          # null = Google-only account
    google_sub: Mapped[str | None] = mapped_column(String(64), unique=True)
    role: Mapped[str] = mapped_column(String(10), nullable=False, server_default="user")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    email_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    free_used: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    credits: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    failed_logins: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    lock_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _now()
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AuthSession(Base):
    """Server-side sessions: the cookie holds a random token, the DB only its SHA-256, so a DB leak can't log anyone in."""
    __tablename__ = "sessions"
    __table_args__ = (Index("sessions_user_idx", "user_id"), {"schema": SCHEMA})
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey(f"{SCHEMA}.users.id", ondelete="CASCADE"), nullable=False)
    csrf_token: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = _now()
    last_seen_at: Mapped[datetime] = _now()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ip: Mapped[str | None] = mapped_column(INET)
    user_agent: Mapped[str | None] = mapped_column(String(300))
    user: Mapped[User] = relationship(lazy="joined")


class EmailToken(Base):
    """One-time links (verify email, reset password). Stored hashed, single use, short expiry."""
    __tablename__ = "email_tokens"
    __table_args__ = (CheckConstraint("purpose in ('verify','reset')", name="email_tokens_purpose_ck"),
                      {"schema": SCHEMA})
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey(f"{SCHEMA}.users.id", ondelete="CASCADE"), nullable=False)
    purpose: Mapped[str] = mapped_column(String(10), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _now()


class Take(Base):
    """One uploaded vocal and its renders. Owned by a user, or by a guest cookie until that guest signs in."""
    __tablename__ = "takes"
    __table_args__ = (Index("takes_owner_idx", "user_id", "created_at"), Index("takes_guest_idx", "guest_hash"),
                      Index("takes_expiry_idx", "expires_at"), {"schema": SCHEMA})
    id: Mapped[str] = mapped_column(String(32), primary_key=True)          # 128-bit random hex, unguessable
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey(f"{SCHEMA}.users.id", ondelete="CASCADE"))
    guest_hash: Mapped[str | None] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(String(80), nullable=False, server_default="vocal")
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    charged: Mapped[str | None] = mapped_column(String(10))                # 'free' | 'credit' | 'admin' once paid for
    state: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))  # server-only
    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime] = _now()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class CreditLedger(Base):
    """Append-only record of every credit change (free use, purchase, admin grant, refund)."""
    __tablename__ = "credit_ledger"
    __table_args__ = (Index("credit_ledger_user_idx", "user_id", "created_at"), {"schema": SCHEMA})
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey(f"{SCHEMA}.users.id", ondelete="CASCADE"), nullable=False)
    delta: Mapped[int] = mapped_column(Integer, nullable=False)
    reason: Mapped[str] = mapped_column(String(20), nullable=False)
    ref: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = _now()


class Plan(Base):
    """Credit packs shown in the paywall. Prices in paise (₹1 = 100 paise), so no float money anywhere."""
    __tablename__ = "plans"
    __table_args__ = (CheckConstraint("price_paise > 0 and credits > 0", name="plans_positive_ck"), {"schema": SCHEMA})
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(40), nullable=False)
    credits: Mapped[int] = mapped_column(Integer, nullable=False)
    price_paise: Mapped[int] = mapped_column(Integer, nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    sort: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")


class Payment(Base):
    __tablename__ = "payments"
    __table_args__ = (CheckConstraint("status in ('created','paid','failed')", name="payments_status_ck"),
                      Index("payments_user_idx", "user_id"), {"schema": SCHEMA})
    order_id: Mapped[str] = mapped_column(String(64), primary_key=True)    # provider order id
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey(f"{SCHEMA}.users.id", ondelete="RESTRICT"), nullable=False)
    plan_id: Mapped[str] = mapped_column(String(32), nullable=False)
    provider: Mapped[str] = mapped_column(String(16), nullable=False, server_default="razorpay")
    amount_paise: Mapped[int] = mapped_column(Integer, nullable=False)
    credits: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False, server_default="created")
    payment_id: Mapped[str | None] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = _now()
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AuditLog(Base):
    """Security-relevant events (logins, lockouts, role changes, payments). Never holds passwords or tokens."""
    __tablename__ = "audit_log"
    __table_args__ = (Index("audit_at_idx", "at"), Index("audit_user_idx", "user_id"), {"schema": SCHEMA})
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = _now()
    user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    ip: Mapped[str | None] = mapped_column(INET)
    action: Mapped[str] = mapped_column(String(40), nullable=False)
    detail: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
