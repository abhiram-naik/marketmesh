"""Load a few demo accounts and transactions if the database has none.

Run with:  python -m app.seed
Safe to run on every start: it does nothing once accounts exist.
"""
from sqlalchemy import func, select

from app import schemas
from app.db import SessionLocal
from app.models import Account
from app.services import ledger


def main() -> None:
    db = SessionLocal()
    try:
        if db.scalar(select(func.count()).select_from(Account)):
            print("seed: accounts already exist, skipping")
            return
        alice = ledger.create_account(db, schemas.AccountCreate(owner_name="Alice Traders", currency="INR"))
        bob = ledger.create_account(db, schemas.AccountCreate(owner_name="Bob Wholesale", currency="INR"))
        carol = ledger.create_account(db, schemas.AccountCreate(owner_name="Carol Imports", currency="USD"))
        ledger.deposit(db, "seed-dep-alice", schemas.DepositIn(account_id=alice.id, amount=500000,
                                                               description="Opening balance"))
        ledger.deposit(db, "seed-dep-bob", schemas.DepositIn(account_id=bob.id, amount=150000,
                                                             description="Opening balance"))
        ledger.deposit(db, "seed-dep-carol", schemas.DepositIn(account_id=carol.id, amount=20000,
                                                               description="Opening balance"))
        ledger.transfer(db, "seed-xfer-1", schemas.TransferIn(
            from_account_id=alice.id, to_account_id=bob.id, amount=125050, description="Invoice #1001"))
        ledger.withdraw(db, "seed-wd-bob", schemas.WithdrawalIn(account_id=bob.id, amount=20000,
                                                                description="Payout"))
        print("seed: created 3 demo accounts")
    finally:
        db.close()


if __name__ == "__main__":
    main()
