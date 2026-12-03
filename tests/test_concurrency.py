"""Concurrency tests: many threads, each with its OWN database session/connection,
hitting the service layer at the same moment. This is what proves the locking works;
a single-threaded test would pass even without SELECT ... FOR UPDATE.
"""
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import func, select

from app import schemas
from app.db import SessionLocal
from app.errors import InsufficientFunds
from app.models import Transaction
from app.services import ledger


def run_concurrently(n, fn):
    """Start n calls of fn(i) at (as close as possible to) the same instant."""
    barrier = threading.Barrier(n)

    def wrapped(i):
        db = SessionLocal()
        try:
            barrier.wait()
            return fn(db, i)
        finally:
            db.close()

    with ThreadPoolExecutor(max_workers=n) as pool:
        return list(pool.map(wrapped, range(n)))


def new_account(balance=0, name="acct"):
    db = SessionLocal()
    try:
        acct = ledger.create_account(db, schemas.AccountCreate(owner_name=name, currency="INR"))
        if balance:
            ledger.deposit(db, str(uuid.uuid4()), schemas.DepositIn(account_id=acct.id, amount=balance))
        return acct.id
    finally:
        db.close()


def balance_of(account_id):
    db = SessionLocal()
    try:
        return db.get(ledger.Account, account_id).balance
    finally:
        db.close()


def test_no_double_spend_under_concurrent_transfers():
    """Balance covers exactly 10 transfers of 100. Fire 30 at once: exactly 10 must win."""
    src = new_account(1000, "src")
    dst = new_account(0, "dst")

    def attempt(db, i):
        try:
            ledger.transfer(db, f"spend-{i}", schemas.TransferIn(
                from_account_id=src, to_account_id=dst, amount=100))
            return "ok"
        except InsufficientFunds:
            return "insufficient"

    results = run_concurrently(30, attempt)
    assert results.count("ok") == 10
    assert results.count("insufficient") == 20
    assert balance_of(src) == 0
    assert balance_of(dst) == 1000

    db = SessionLocal()
    try:
        assert ledger.verify_ledger(db).ok
    finally:
        db.close()


def test_same_idempotency_key_fired_concurrently_moves_money_once():
    """A client retries aggressively: 15 identical requests with ONE key, all at once."""
    src = new_account(1000, "src")
    dst = new_account(0, "dst")
    body = schemas.TransferIn(from_account_id=src, to_account_id=dst, amount=250)

    def attempt(db, i):
        try:
            return ledger.transfer(db, "same-key", body)["id"]
        except ledger.Replay as r:
            return r.body["id"]

    ids = run_concurrently(15, attempt)
    assert len(set(ids)) == 1, "every caller must see the SAME transaction"
    assert balance_of(src) == 750 and balance_of(dst) == 250

    db = SessionLocal()
    try:
        n = db.scalar(select(func.count()).select_from(Transaction).where(Transaction.kind == "transfer"))
        assert n == 1
    finally:
        db.close()


def test_opposite_transfers_do_not_deadlock_and_conserve_money():
    """A->B and B->A at the same time. Without a fixed lock order this deadlocks."""
    a = new_account(10_000, "a")
    b = new_account(10_000, "b")

    def attempt(db, i):
        src, dst = (a, b) if i % 2 == 0 else (b, a)
        ledger.transfer(db, f"swap-{i}", schemas.TransferIn(
            from_account_id=src, to_account_id=dst, amount=7))
        return "ok"

    results = run_concurrently(40, attempt)
    assert results == ["ok"] * 40
    assert balance_of(a) + balance_of(b) == 20_000
    assert balance_of(a) == 10_000  # 20 each way of the same amount
