# MarketMesh: interview notes

Short answers to the questions an interviewer is likely to ask about this project.
Read the code alongside: almost everything interesting is in `app/services/ledger.py`.

## 1. The 30-second pitch

"MarketMesh is a transaction processing backend in FastAPI and PostgreSQL. It keeps a
double-entry ledger, so every transfer writes balanced debit and credit entries. Money
endpoints need an idempotency key so client retries never move money twice, and accounts
are locked with SELECT FOR UPDATE in a fixed order so concurrent transfers can't
double-spend or deadlock. I proved that with a test that fires 30 transfers at once
against a balance that only covers 10: exactly 10 succeed."

## 2. Why double-entry?

- Every movement is recorded twice: a debit on one account and a credit on another,
  summing to zero. Money is never created or destroyed by a bug; it can only move.
- It gives a built-in consistency check: `SUM(amount)` per transaction must be 0, and the
  sum of all balances per currency must be 0. `GET /api/ledger/verify` checks both.
- Deposits and withdrawals aren't special: they're transfers to/from an **external**
  account per currency (the "outside world"). That account goes negative as money enters.
- The ledger is the source of truth; `accounts.balance` is a **cache** of it, updated in
  the same transaction. I keep the cache so balance checks are O(1) and so there's a row
  to lock.

## 3. Why integers for money?

Floats can't represent 0.1 exactly (`0.1 + 0.2 != 0.3`). Storing BIGINT minor units
(paise) makes every sum exact. `NUMERIC` would also work; integers are simpler and faster.
BIGINT max is ~9.2e18 paise, far beyond any realistic balance.

## 4. The race condition (the key question)

Naive transfer:

```
balance = SELECT balance FROM accounts WHERE id = A      -- both requests read 100
if balance >= 100: UPDATE accounts SET balance = 0 ...    -- both pass the check
```

Two requests read the same balance, both pass the check, both spend. Classic
**check-then-act** / lost-update race. PostgreSQL's default isolation (READ COMMITTED)
does not stop this.

**Fix:** `SELECT ... FOR UPDATE` takes a row lock. The second request blocks at that
SELECT until the first commits, then reads the *new* balance (0) and fails the check.

I verified the test really catches this: commenting out `.with_for_update()` made all
30 concurrent transfers succeed from a balance that only covered 10.

**Why does the DB CHECK (balance >= 0) not save you without locks?** Because with the
ORM each request writes an absolute value (`balance = 0`) computed from its stale read,
so every write is "valid" on its own; the updates overwrite each other (lost update).
The CHECK is a last line of defence, not the concurrency control.

## 5. Deadlocks

Transfer A→B locks A then B; a simultaneous B→A locks B then A: each waits for the other.
Postgres detects it and kills one, but that's an error to the user.

**Fix:** always lock in a global order (ascending account id), regardless of direction.
Both requests now try to lock the lower id first, so one simply waits.
`test_opposite_transfers_do_not_deadlock_and_conserve_money` runs 40 opposite transfers at once.

## 6. Idempotency keys

Problem: the client sends a transfer, the network drops the response, the client retries.
Without protection, money moves twice.

Design (like Stripe's API):

1. Client sends a unique `Idempotency-Key` header per logical operation.
2. In the **same DB transaction** as the transfer, insert the key with
   `INSERT ... ON CONFLICT DO NOTHING`.
3. At the end, store the response body under the key, then commit.
4. A later request with that key hits the conflict, reads the stored response and returns
   it (header `Idempotent-Replayed: true`).

Edge cases handled:

- **Two identical requests at the same instant.** The second INSERT blocks on the unique
  index until the first transaction finishes. If the first committed, the second sees the
  conflict and replays. If the first rolled back, the second's INSERT succeeds and it does
  the work. Tested with 15 concurrent requests sharing one key.
- **Same key, different body.** I store a SHA-256 hash of the endpoint + request body.
  A mismatch returns `409 Conflict` instead of silently replaying the wrong thing.
- **Failed request.** Insufficient funds rolls everything back, including the key, so the
  client can top up and retry with the same key. (Trade-off: Stripe stores failures too.
  Mine only remembers successes; simpler, and safe because a failure moved no money.)
- **Why in the same transaction?** If the key were stored separately, a crash between
  "money moved" and "key saved" would allow a double move on retry.

Not done (would be next): expiring old keys (e.g. a nightly delete of keys > 24h old),
and scoping keys per API client.

## 7. Why a row lock instead of SERIALIZABLE or optimistic locking?

| Option | How | Trade-off |
|---|---|---|
| `SELECT FOR UPDATE` (chosen) | pessimistic row lock | simple, predictable; requests on one hot account queue up |
| Optimistic (version column) | `UPDATE ... WHERE version = n`, retry on 0 rows | no waiting, but lots of retries under contention |
| `SERIALIZABLE` isolation | DB detects conflicts | must catch serialization failures and retry everything |
| Atomic `UPDATE ... SET balance = balance - x WHERE balance >= x` | single statement | great for one account, but you still need ordering for multi-row + ledger writes |

For money with contention on the same account, pessimistic locking is the standard answer.

## 8. Testing approach

- Tests hit a **real PostgreSQL** (in CI via a service container), not SQLite: row locks,
  partial unique indexes, JSONB and CHECK constraints are Postgres behaviour.
- API tests via FastAPI's `TestClient`: validation, 404/409/422 paths, replays, statements.
- Concurrency tests call the service layer from 15–40 threads, each with its **own**
  session and connection, synchronised with `threading.Barrier` so they really collide.
- An audit test tampers with a balance via raw SQL and checks `/api/ledger/verify` catches it.
- CI also checks migrations apply and roll back, and that the Docker image builds.

## 9. What I'd do at scale

- **Hot accounts:** every deposit locks the single external account row, so deposits are
  serialised. Fix: shard the external account (N rows, pick one at random) or don't keep a
  cached balance for it.
- **Read scaling:** statements and verify can go to a read replica.
- **Async processing:** accept transfers into an outbox/queue and process them by worker,
  returning `202 Accepted`; publish ledger events (Kafka) for other services.
- **Auth:** API keys / OAuth, per-tenant idempotency key scope, rate limits.
- **Multi-currency transfers:** FX rate table and a 4-leg transaction through FX accounts.
- **Immutability:** a trigger blocking UPDATE/DELETE on `ledger_entries`; corrections are
  new reversing transactions, never edits.
- **Observability:** structured logs with request/transaction ids, metrics for lock wait time.

## 10. Numbers to remember

- 27 tests (24 API/audit, 3 concurrency).
- 30 concurrent transfers vs a balance for 10 → exactly 10 succeed.
- 15 concurrent retries with one key → exactly 1 transaction.
- 40 opposite-direction transfers → 0 deadlocks, total conserved.
