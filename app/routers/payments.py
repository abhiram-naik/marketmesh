"""Money-moving endpoints. All of them REQUIRE an Idempotency-Key header."""
import uuid

from fastapi import APIRouter, Depends, Header
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app import schemas
from app.db import get_db
from app.services import ledger

router = APIRouter(tags=["payments"])

IdemKey = Header(
    ..., alias="Idempotency-Key", min_length=1, max_length=255,
    description="Unique per logical operation (e.g. a UUID). Retrying with the same key "
    "returns the original result instead of moving money twice.",
)


def _respond(fn, db, key, data):
    try:
        body = fn(db, key, data)
        return JSONResponse(status_code=201, content=body)
    except ledger.Replay as r:
        return JSONResponse(status_code=r.status, content=r.body,
                            headers={"Idempotent-Replayed": "true"})


@router.post("/deposits", status_code=201, response_model=schemas.TransactionOut)
def deposit(data: schemas.DepositIn, idempotency_key: str = IdemKey, db: Session = Depends(get_db)):
    return _respond(ledger.deposit, db, idempotency_key, data)


@router.post("/withdrawals", status_code=201, response_model=schemas.TransactionOut)
def withdraw(data: schemas.WithdrawalIn, idempotency_key: str = IdemKey,
             db: Session = Depends(get_db)):
    return _respond(ledger.withdraw, db, idempotency_key, data)


@router.post("/transfers", status_code=201, response_model=schemas.TransactionOut)
def transfer(data: schemas.TransferIn, idempotency_key: str = IdemKey,
             db: Session = Depends(get_db)):
    return _respond(ledger.transfer, db, idempotency_key, data)


@router.get("/transactions/{txn_id}", response_model=schemas.TransactionOut, tags=["ledger"])
def get_transaction(txn_id: uuid.UUID, db: Session = Depends(get_db)):
    return ledger.get_transaction(db, txn_id)


@router.get("/ledger/verify", response_model=schemas.LedgerCheck, tags=["ledger"])
def verify(db: Session = Depends(get_db)):
    """Audit the books: every transaction sums to zero, every cached balance matches its entries."""
    return ledger.verify_ledger(db)
