"""The money-moving core.

Every public function here runs ONE database transaction that:
  1. claims the Idempotency-Key (INSERT ... ON CONFLICT DO NOTHING),
  2. locks the accounts involved with SELECT ... FOR UPDATE, in a fixed order,
  3. checks the business rules against the locked, up-to-date balances,
  4. writes a transaction row + balanced ledger entries and updates the cached balances,
  5. stores the response under the idempotency key, then commits.

If anything fails, the whole thing rolls back: no money moves and the key is
released, so the client can safely retry.
"""
import hashlib
import json
import uuid

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, selectinload

from app import schemas
from app.errors import IdempotencyConflict, InsufficientFunds, InvalidTransfer, NotFound
from app.models import Account, AccountKind, IdempotencyKey, LedgerEntry, Transaction, TxnKind


class Replay(Exception):
    """Raised internally when a request is a retry of one that already succeeded."""

    def __init__(self, status: int, body: dict):
        self.status = status
        self.body = body


# ---------------------------------------------------------------- accounts

def create_account(db: Session, data: schemas.AccountCreate) -> Account:
    acct = Account(owner_name=data.owner_name, currency=data.currency, kind=AccountKind.customer)
    db.add(acct)
    db.commit()
    return acct


def get_account(db: Session, account_id: uuid.UUID) -> Account:
    acct = db.get(Account, account_id)
    if acct is None:
        raise NotFound("Account not found", account_id=str(account_id))
    return acct


def list_accounts(db: Session, limit: int, offset: int) -> list[Account]:
    stmt = (
        select(Account)
        .where(Account.kind == AccountKind.customer)
        .order_by(Account.created_at, Account.id)
        .limit(limit)
        .offset(offset)
    )
    return list(db.scalars(stmt))


def statement(db: Session, account_id: uuid.UUID, limit: int, before: int | None):
    acct = get_account(db, account_id)
    stmt = select(LedgerEntry).where(LedgerEntry.account_id == account_id)
    if before is not None:
        stmt = stmt.where(LedgerEntry.id < before)
    rows = list(db.scalars(stmt.order_by(LedgerEntry.id.desc()).limit(limit + 1)))
    next_cursor = rows[limit - 1].id if len(rows) > limit else None
    return acct, rows[:limit], next_cursor


def get_transaction(db: Session, txn_id: uuid.UUID) -> Transaction:
    txn = db.scalar(
        select(Transaction).where(Transaction.id == txn_id).options(selectinload(Transaction.entries))
    )
    if txn is None:
        raise NotFound("Transaction not found", transaction_id=str(txn_id))
    return txn


# ---------------------------------------------------------------- helpers

def request_fingerprint(endpoint: str, payload: dict) -> str:
    canonical = json.dumps({"endpoint": endpoint, "payload": payload}, sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


def _claim_key(db: Session, key: str, endpoint: str, req_hash: str) -> None:
    """Reserve the idempotency key inside the current transaction.

    If another request holding the same key is still in flight, Postgres makes this
    INSERT wait on the unique index until that request commits or rolls back:
      - it committed  -> conflict, we replay its stored response (raise Replay)
      - it rolled back -> our INSERT succeeds and we do the work ourselves
    """
    inserted = db.execute(
        pg_insert(IdempotencyKey)
        .values(key=key, endpoint=endpoint, request_hash=req_hash, response_status=0, response_body={})
        .on_conflict_do_nothing(index_elements=[IdempotencyKey.key])
        .returning(IdempotencyKey.key)
    ).first()
    if inserted is not None:
        return
    existing = db.get(IdempotencyKey, key)
    db.rollback()
    if existing.endpoint != endpoint or existing.request_hash != req_hash:
        raise IdempotencyConflict(
            "Idempotency-Key was already used with a different request", idempotency_key=key
        )
    raise Replay(existing.response_status, existing.response_body)


def _lock_accounts(db: Session, ids: list[uuid.UUID]) -> dict[uuid.UUID, Account]:
    """SELECT ... FOR UPDATE the accounts, always in ascending id order.

    A fixed lock order means two opposite transfers (A->B and B->A) can never each
    hold one lock and wait for the other, so they cannot deadlock.
    """
    rows = db.scalars(
        select(Account)
        .where(Account.id.in_(ids))
        .order_by(Account.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    found = {a.id: a for a in rows}
    for i in ids:
        if i not in found:
            raise NotFound("Account not found", account_id=str(i))
    return found


def _external_account(db: Session, currency: str) -> Account:
    """The per-currency 'outside world' account, created on first use."""
    db.execute(
        pg_insert(Account)
        .values(id=uuid.uuid4(), owner_name=f"External {currency}", currency=currency,
                kind=AccountKind.external, balance=0)
        .on_conflict_do_nothing(index_elements=[Account.currency],
                                index_where=Account.kind == AccountKind.external)
    )
    return db.scalar(
        select(Account).where(Account.currency == currency, Account.kind == AccountKind.external)
    )


def _post(db: Session, kind: TxnKind, amount: int, currency: str, description: str | None,
          legs: list[tuple[Account, int]]) -> Transaction:
    """Write one balanced journal transaction. legs = [(locked account, signed amount)]."""
    assert sum(a for _, a in legs) == 0, "double-entry legs must sum to zero"
    txn = Transaction(kind=kind, amount=amount, currency=currency, description=description)
    db.add(txn)
    db.flush()
    for acct, delta in legs:
        acct.balance += delta
        db.add(LedgerEntry(transaction_id=txn.id, account_id=acct.id, amount=delta,
                           balance_after=acct.balance))
    db.flush()
    return txn


def _finish(db: Session, key: str, txn: Transaction, status: int) -> dict:
    db.refresh(txn, attribute_names=["entries"])
    body = schemas.TransactionOut.model_validate(txn).model_dump(mode="json")
    row = db.get(IdempotencyKey, key)
    row.response_status = status
    row.response_body = body
    row.transaction_id = txn.id
    db.commit()
    return body


def _run(db: Session, fn):
    try:
        return fn()
    except Replay:
        raise
    except Exception:
        db.rollback()
        raise


# ---------------------------------------------------------------- money movement

def deposit(db: Session, key: str, data: schemas.DepositIn) -> dict:
    def work():
        _claim_key(db, key, "deposit", request_fingerprint("deposit", data.model_dump()))
        acct = get_account(db, data.account_id)
        if acct.kind != AccountKind.customer:
            raise InvalidTransfer("Cannot deposit into an external account")
        ext = _external_account(db, acct.currency)
        locked = _lock_accounts(db, [acct.id, ext.id])
        txn = _post(db, TxnKind.deposit, data.amount, acct.currency, data.description,
                    [(locked[ext.id], -data.amount), (locked[acct.id], data.amount)])
        return _finish(db, key, txn, 201)
    return _run(db, work)


def withdraw(db: Session, key: str, data: schemas.WithdrawalIn) -> dict:
    def work():
        _claim_key(db, key, "withdrawal", request_fingerprint("withdrawal", data.model_dump()))
        acct = get_account(db, data.account_id)
        if acct.kind != AccountKind.customer:
            raise InvalidTransfer("Cannot withdraw from an external account")
        ext = _external_account(db, acct.currency)
        locked = _lock_accounts(db, [acct.id, ext.id])
        src = locked[acct.id]
        if src.balance < data.amount:
            raise InsufficientFunds("Insufficient funds", balance=src.balance, requested=data.amount)
        txn = _post(db, TxnKind.withdrawal, data.amount, acct.currency, data.description,
                    [(src, -data.amount), (locked[ext.id], data.amount)])
        return _finish(db, key, txn, 201)
    return _run(db, work)


def transfer(db: Session, key: str, data: schemas.TransferIn) -> dict:
    def work():
        _claim_key(db, key, "transfer", request_fingerprint("transfer", data.model_dump()))
        locked = _lock_accounts(db, [data.from_account_id, data.to_account_id])
        src, dst = locked[data.from_account_id], locked[data.to_account_id]
        if src.kind != AccountKind.customer or dst.kind != AccountKind.customer:
            raise InvalidTransfer("Transfers are only allowed between customer accounts")
        if src.currency != dst.currency:
            raise InvalidTransfer("Currency mismatch", from_currency=src.currency,
                                  to_currency=dst.currency)
        # This check is safe ONLY because src is row-locked: no other transaction can
        # change src.balance between this line and our COMMIT.
        if src.balance < data.amount:
            raise InsufficientFunds("Insufficient funds", balance=src.balance, requested=data.amount)
        txn = _post(db, TxnKind.transfer, data.amount, src.currency, data.description,
                    [(src, -data.amount), (dst, data.amount)])
        return _finish(db, key, txn, 201)
    return _run(db, work)


# ---------------------------------------------------------------- audit

def verify_ledger(db: Session) -> schemas.LedgerCheck:
    unbalanced = list(db.scalars(
        select(LedgerEntry.transaction_id)
        .group_by(LedgerEntry.transaction_id)
        .having(func.sum(LedgerEntry.amount) != 0)
    ))
    entry_sums = (
        select(LedgerEntry.account_id, func.sum(LedgerEntry.amount).label("total"))
        .group_by(LedgerEntry.account_id)
        .subquery()
    )
    mismatched = list(db.scalars(
        select(Account.id)
        .outerjoin(entry_sums, entry_sums.c.account_id == Account.id)
        .where(Account.balance != func.coalesce(entry_sums.c.total, 0))
    ))
    totals = {c: int(t) for c, t in db.execute(
        select(Account.currency, func.sum(Account.balance)).group_by(Account.currency)
    )}
    return schemas.LedgerCheck(
        ok=not unbalanced and not mismatched and all(t == 0 for t in totals.values()),
        transactions_checked=db.scalar(select(func.count()).select_from(Transaction)),
        accounts_checked=db.scalar(select(func.count()).select_from(Account)),
        unbalanced_transactions=unbalanced,
        mismatched_accounts=mismatched,
        total_by_currency=totals,
    )
