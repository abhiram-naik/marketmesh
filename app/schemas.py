import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.config import settings
from app.models import AccountKind, TxnKind

Amount = Field(gt=0, le=settings.max_amount, description="Amount in minor units (paise/cents). 12550 = 125.50")


class AccountCreate(BaseModel):
    owner_name: str = Field(min_length=1, max_length=120)
    currency: str = Field(default="INR", description="ISO 4217 code, e.g. INR, USD")

    @field_validator("owner_name")
    @classmethod
    def strip_name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("owner_name must not be blank")
        return v

    @field_validator("currency")
    @classmethod
    def upper_currency(cls, v: str) -> str:
        v = v.strip().upper()
        if len(v) != 3 or not v.isalpha() or not v.isascii():
            raise ValueError("currency must be a 3-letter ISO code like INR")
        return v


class AccountOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    owner_name: str
    currency: str
    kind: AccountKind
    balance: int
    created_at: datetime


class DepositIn(BaseModel):
    account_id: uuid.UUID
    amount: int = Amount
    description: str | None = Field(default=None, max_length=255)


class WithdrawalIn(DepositIn):
    pass


class TransferIn(BaseModel):
    from_account_id: uuid.UUID
    to_account_id: uuid.UUID
    amount: int = Amount
    description: str | None = Field(default=None, max_length=255)

    @model_validator(mode="after")
    def different_accounts(self):
        if self.from_account_id == self.to_account_id:
            raise ValueError("from_account_id and to_account_id must differ")
        return self


class EntryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    transaction_id: uuid.UUID
    account_id: uuid.UUID
    amount: int
    balance_after: int
    created_at: datetime


class TransactionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    kind: TxnKind
    amount: int
    currency: str
    description: str | None
    created_at: datetime
    entries: list[EntryOut]


class StatementOut(BaseModel):
    account: AccountOut
    entries: list[EntryOut]
    next_cursor: int | None = Field(description="Pass as ?before= to get the next (older) page")


class LedgerCheck(BaseModel):
    ok: bool
    transactions_checked: int
    accounts_checked: int
    unbalanced_transactions: list[uuid.UUID]
    mismatched_accounts: list[uuid.UUID]
    total_by_currency: dict[str, int] = Field(
        description="Sum of all balances per currency, including external accounts. Always 0 when the books balance."
    )
