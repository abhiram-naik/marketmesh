"""Database tables.

Money is stored as BIGINT minor units (paise/cents), never floats.

Double-entry: every money movement is one `transactions` row plus two or more
`ledger_entries` rows whose signed amounts sum to zero. A positive amount is a
credit to the account (balance goes up), a negative amount is a debit.

`accounts.balance` is a cached running total of that account's entries. It is
updated in the same database transaction as the entries, under a row lock, so it
can never drift; GET /api/ledger/verify recomputes it from the entries to prove it.
"""
import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


class AccountKind(str, enum.Enum):
    customer = "customer"
    # One per currency. Money entering or leaving the system is booked against it,
    # so the books always balance. Its balance is allowed to go negative.
    external = "external"


class TxnKind(str, enum.Enum):
    deposit = "deposit"
    withdrawal = "withdrawal"
    transfer = "transfer"


class Account(Base):
    __tablename__ = "accounts"
    __table_args__ = (
        CheckConstraint("kind = 'external' OR balance >= 0", name="ck_accounts_no_overdraft"),
        CheckConstraint("currency ~ '^[A-Z]{3}$'", name="ck_accounts_currency_iso"),
        # At most one external account per currency.
        Index("uq_accounts_external_currency", "currency", unique=True,
              postgresql_where=text("kind = 'external'")),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    owner_name: Mapped[str] = mapped_column(String(120))
    currency: Mapped[str] = mapped_column(String(3))
    kind: Mapped[AccountKind] = mapped_column(
        Enum(AccountKind, name="account_kind"), default=AccountKind.customer
    )
    balance: Mapped[int] = mapped_column(BigInteger, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Transaction(Base):
    __tablename__ = "transactions"
    __table_args__ = (CheckConstraint("amount > 0", name="ck_transactions_amount_positive"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    kind: Mapped[TxnKind] = mapped_column(Enum(TxnKind, name="txn_kind"))
    amount: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    description: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    entries: Mapped[list["LedgerEntry"]] = relationship(
        back_populates="transaction", order_by="LedgerEntry.id"
    )


class LedgerEntry(Base):
    __tablename__ = "ledger_entries"
    __table_args__ = (
        CheckConstraint("amount <> 0", name="ck_ledger_entries_amount_nonzero"),
        Index("ix_ledger_entries_account_id_id", "account_id", "id"),
    )

    # BIGINT identity keeps a strict insertion order, handy for statements.
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    transaction_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("transactions.id"), index=True)
    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("accounts.id"))
    amount: Mapped[int] = mapped_column(BigInteger)  # signed: + credit, - debit
    balance_after: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    transaction: Mapped[Transaction] = relationship(back_populates="entries")


class IdempotencyKey(Base):
    """Stored result of a money-moving request, keyed by the client's Idempotency-Key.

    The row is inserted in the SAME database transaction as the money movement, so
    either both commit or neither does. A retry with the same key gets the stored
    response back instead of moving money twice.
    """

    __tablename__ = "idempotency_keys"

    key: Mapped[str] = mapped_column(String(255), primary_key=True)
    endpoint: Mapped[str] = mapped_column(String(50))
    request_hash: Mapped[str] = mapped_column(String(64))
    response_status: Mapped[int] = mapped_column(Integer)
    response_body: Mapped[dict] = mapped_column(JSONB)
    transaction_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("transactions.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
