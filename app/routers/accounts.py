import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app import schemas
from app.db import get_db
from app.services import ledger

router = APIRouter(prefix="/accounts", tags=["accounts"])


@router.post("", response_model=schemas.AccountOut, status_code=201)
def create_account(data: schemas.AccountCreate, db: Session = Depends(get_db)):
    return ledger.create_account(db, data)


@router.get("", response_model=list[schemas.AccountOut])
def list_accounts(limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
                  db: Session = Depends(get_db)):
    return ledger.list_accounts(db, limit, offset)


@router.get("/{account_id}", response_model=schemas.AccountOut)
def get_account(account_id: uuid.UUID, db: Session = Depends(get_db)):
    return ledger.get_account(db, account_id)


@router.get("/{account_id}/statement", response_model=schemas.StatementOut)
def get_statement(account_id: uuid.UUID, limit: int = Query(50, ge=1, le=200),
                  before: int | None = Query(None, description="Cursor from a previous page"),
                  db: Session = Depends(get_db)):
    acct, entries, next_cursor = ledger.statement(db, account_id, limit, before)
    return {"account": acct, "entries": entries, "next_cursor": next_cursor}
