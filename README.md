# MarketMesh

[![CI](https://github.com/abhiram-naik/marketmesh/actions/workflows/ci.yml/badge.svg)](https://github.com/abhiram-naik/marketmesh/actions/workflows/ci.yml)

A transaction processing backend: accounts, a **double-entry ledger**, deposits,
withdrawals and transfers with **idempotency keys**, and **row-level locking**
(`SELECT ... FOR UPDATE`) so money can't be double-spent, even when many requests
hit the same account at the same moment.

**Live demo:** https://marketmesh-e9cf.onrender.com (interactive API docs with demo accounts; free tier, so the first load after idle can take ~50 s)

Backend only. Explore it through the interactive Swagger UI at `/docs`.

**Stack:** Python 3.12 · FastAPI · SQLAlchemy 2 · PostgreSQL 16 · Alembic · pytest · Docker · GitHub Actions

## Features

- **Accounts** in any ISO currency (`INR`, `USD`, ...). Balances can never go negative:
  checked in code under a row lock, and again by a database `CHECK` constraint.
- **Double-entry ledger.** Every money movement is one `transactions` row plus ledger
  entries whose signed amounts **sum to zero**. Deposits and withdrawals are booked
  against a per-currency *external* account, so the books always balance.
- **Transfers** between accounts of the same currency, all-or-nothing.
- **Idempotency keys.** Every money-moving `POST` requires an `Idempotency-Key` header.
  A retry with the same key returns the original response (with header
  `Idempotent-Replayed: true`) and moves no money. Reusing a key with a different body is a `409`.
- **Concurrency safety.** Accounts are locked with `SELECT ... FOR UPDATE` in a fixed
  (ascending id) order, which prevents both double-spends and deadlocks.
- **Account statements** with `balance_after` on every line and cursor pagination.
- **Ledger audit endpoint** (`GET /api/ledger/verify`) that recomputes everything from the
  entries and reports any transaction that doesn't balance or any balance that drifted.
- **Money as integers.** All amounts are `BIGINT` minor units (paise/cents): `12550` = 125.50. No floats.

## How a transfer works

```
POST /api/transfers   Idempotency-Key: 7f1c...
BEGIN
  INSERT INTO idempotency_keys ... ON CONFLICT DO NOTHING   -- claim the key
      (already committed by an earlier request? -> ROLLBACK, return the stored response)
  SELECT * FROM accounts WHERE id IN (A, B) ORDER BY id FOR UPDATE   -- lock both rows
  check: same currency, A.balance >= amount
  INSERT INTO transactions ...
  INSERT INTO ledger_entries (A, -amount), (B, +amount)      -- sums to zero
  UPDATE accounts SET balance = ...                          -- cached balances
  UPDATE idempotency_keys SET response_body = ...            -- store the result
COMMIT
```

The key, the entries and the balances commit **together or not at all**. If the
request fails (e.g. insufficient funds) everything rolls back, including the key, so
the client can fix the problem and retry with the same key.

## Proof: the concurrency tests

`tests/test_concurrency.py` starts many threads, each with its own database
connection, released at the same instant by a barrier:

| Test | What happens | Must hold |
|---|---|---|
| `test_no_double_spend_under_concurrent_transfers` | Balance 1000, 30 transfers of 100 at once | exactly 10 succeed, 20 get "Insufficient funds", balance ends at 0 |
| `test_same_idempotency_key_fired_concurrently_moves_money_once` | 15 identical requests, one key | one transaction, every caller sees the same id |
| `test_opposite_transfers_do_not_deadlock_and_conserve_money` | 40 transfers, half A→B and half B→A | all succeed, no deadlock, total money unchanged |

As a sanity check, removing `.with_for_update()` from the service makes the first test
fail with **all 30 transfers "succeeding"** from a balance that only covers 10.

## Quick start

Prerequisites: Python 3.12+ and PostgreSQL 16 (Docker is easiest).

```bash
docker compose up -d                 # Postgres with databases marketmesh + marketmesh_test
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
cp .env.example .env
alembic upgrade head                 # create tables
python -m app.seed                   # optional: demo accounts
uvicorn app.main:app --reload
```

Open http://localhost:8000/docs.

**Tests** (with Postgres running):

```bash
pytest -v
```

Tests use the `marketmesh_test` database (override with `TEST_DATABASE_URL`) and wipe it between tests.

## Try it with curl

```bash
# create two accounts
A=$(curl -s -X POST localhost:8000/api/accounts -H 'Content-Type: application/json' \
      -d '{"owner_name":"Asha","currency":"INR"}' | python -c 'import sys,json;print(json.load(sys.stdin)["id"])')
B=$(curl -s -X POST localhost:8000/api/accounts -H 'Content-Type: application/json' \
      -d '{"owner_name":"Ravi","currency":"INR"}' | python -c 'import sys,json;print(json.load(sys.stdin)["id"])')

# deposit 1,000.00 into A
curl -s -X POST localhost:8000/api/deposits -H 'Content-Type: application/json' \
     -H 'Idempotency-Key: dep-1' -d "{\"account_id\":\"$A\",\"amount\":100000}"

# transfer 250.00 A -> B; run it twice: the second call is replayed, money moves once
curl -si -X POST localhost:8000/api/transfers -H 'Content-Type: application/json' \
     -H 'Idempotency-Key: xfer-1' -d "{\"from_account_id\":\"$A\",\"to_account_id\":\"$B\",\"amount\":25000}"

curl -s localhost:8000/api/ledger/verify
```

## API overview

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/health` | Liveness check |
| POST | `/api/accounts` | Open an account `{owner_name, currency}` |
| GET | `/api/accounts` | List customer accounts (`limit`, `offset`) |
| GET | `/api/accounts/{id}` | Account with current balance |
| GET | `/api/accounts/{id}/statement` | Ledger lines, newest first (`limit`, `before` cursor) |
| POST | `/api/deposits` | Money in `{account_id, amount}`; needs `Idempotency-Key` |
| POST | `/api/withdrawals` | Money out `{account_id, amount}`; needs `Idempotency-Key` |
| POST | `/api/transfers` | `{from_account_id, to_account_id, amount}`; needs `Idempotency-Key` |
| GET | `/api/transactions/{id}` | One transaction with its ledger entries |
| GET | `/api/ledger/verify` | Audit: balanced transactions, cached balances match entries |

Errors are JSON: `{"detail": "...", ...extra}`. Status codes: `404` unknown account/transaction,
`409` idempotency key reused with a different body, `422` validation error, insufficient
funds, currency mismatch or invalid transfer.

## Data model

```
accounts          id, owner_name, currency, kind (customer|external), balance, created_at
                  CHECK (kind = 'external' OR balance >= 0)
transactions      id, kind (deposit|withdrawal|transfer), amount > 0, currency, description
ledger_entries    id (bigint, ordered), transaction_id, account_id, amount (signed, <> 0), balance_after
idempotency_keys  key (PK), endpoint, request_hash, response_status, response_body (JSONB), transaction_id
```

## Project structure

```
app/
  main.py            FastAPI app, error handler, routers
  config.py          settings from env (.env)
  db.py              engine + session
  models.py          SQLAlchemy tables
  schemas.py         Pydantic request/response models
  errors.py          domain errors -> HTTP status codes
  services/ledger.py the money-moving core (locking, idempotency, double entry)
  routers/           HTTP endpoints
  seed.py            demo data
alembic/             migrations
tests/               API tests + concurrency tests
Dockerfile, render.yaml, start.sh   deployment
```

## Deployment

The repo deploys to **Render** (free web service, from `render.yaml` + `Dockerfile`) with a
**Neon** free Postgres database. On start, the container runs `alembic upgrade head`,
loads demo data if the database is empty, and starts Uvicorn. The only setting is
`DATABASE_URL` (Neon's `postgresql://...` URL works as is).

## Design notes

See [INTERVIEW_NOTES.md](INTERVIEW_NOTES.md) for the reasoning behind each design choice,
the trade-offs, and what I'd do next at scale.
