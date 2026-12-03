import uuid

from tests.conftest import key


def post(client, path, body, idem=None):
    return client.post(path, json=body, headers={"Idempotency-Key": idem or key()})


def test_health(client):
    assert client.get("/api/health").json() == {"status": "ok"}


def test_root_redirects_to_docs(client):
    r = client.get("/", follow_redirects=False)
    assert r.status_code in (302, 307) and r.headers["location"] == "/docs"


# ---------------------------------------------------------------- accounts

def test_create_and_get_account(client):
    r = client.post("/api/accounts", json={"owner_name": "  Asha  ", "currency": "usd"})
    assert r.status_code == 201
    acct = r.json()
    assert acct["owner_name"] == "Asha" and acct["currency"] == "USD" and acct["balance"] == 0
    assert client.get(f"/api/accounts/{acct['id']}").json()["id"] == acct["id"]


def test_account_validation(client):
    assert client.post("/api/accounts", json={"owner_name": " ", "currency": "INR"}).status_code == 422
    assert client.post("/api/accounts", json={"owner_name": "x", "currency": "RUPEE"}).status_code == 422


def test_unknown_account_404(client):
    assert client.get(f"/api/accounts/{uuid.uuid4()}").status_code == 404


def test_list_accounts_hides_external(client, make_account):
    make_account("A", balance=100)  # deposit creates the external INR account
    names = [a["owner_name"] for a in client.get("/api/accounts").json()]
    assert names == ["A"]


# ---------------------------------------------------------------- deposits / withdrawals

def test_deposit_creates_balanced_entries(client, make_account, balance):
    acct = make_account()
    r = post(client, "/api/deposits", {"account_id": acct["id"], "amount": 12550})
    assert r.status_code == 201
    txn = r.json()
    assert txn["kind"] == "deposit" and txn["amount"] == 12550
    assert sum(e["amount"] for e in txn["entries"]) == 0
    assert len(txn["entries"]) == 2
    assert balance(acct["id"]) == 12550


def test_amount_must_be_positive_integer(client, make_account):
    acct = make_account()
    for bad in (0, -5, 1.5, "abc"):
        assert post(client, "/api/deposits", {"account_id": acct["id"], "amount": bad}).status_code == 422


def test_withdrawal_and_insufficient_funds(client, make_account, balance):
    acct = make_account(balance=1000)
    assert post(client, "/api/withdrawals", {"account_id": acct["id"], "amount": 400}).status_code == 201
    r = post(client, "/api/withdrawals", {"account_id": acct["id"], "amount": 601})
    assert r.status_code == 422
    assert r.json()["detail"] == "Insufficient funds" and r.json()["balance"] == 600
    assert balance(acct["id"]) == 600


# ---------------------------------------------------------------- transfers

def test_transfer_moves_money(client, make_account, balance):
    a, b = make_account("A", balance=1000), make_account("B")
    r = post(client, "/api/transfers", {"from_account_id": a["id"], "to_account_id": b["id"],
                                        "amount": 250, "description": "rent"})
    assert r.status_code == 201, r.text
    entries = {e["account_id"]: e for e in r.json()["entries"]}
    assert entries[a["id"]]["amount"] == -250 and entries[a["id"]]["balance_after"] == 750
    assert entries[b["id"]]["amount"] == 250 and entries[b["id"]]["balance_after"] == 250
    assert balance(a["id"]) == 750 and balance(b["id"]) == 250


def test_transfer_insufficient_funds_moves_nothing(client, make_account, balance):
    a, b = make_account("A", balance=100), make_account("B")
    r = post(client, "/api/transfers", {"from_account_id": a["id"], "to_account_id": b["id"], "amount": 101})
    assert r.status_code == 422
    assert balance(a["id"]) == 100 and balance(b["id"]) == 0


def test_transfer_to_self_rejected(client, make_account):
    a = make_account(balance=100)
    r = post(client, "/api/transfers", {"from_account_id": a["id"], "to_account_id": a["id"], "amount": 1})
    assert r.status_code == 422


def test_transfer_currency_mismatch(client, make_account):
    a, b = make_account("A", "INR", balance=100), make_account("B", "USD")
    r = post(client, "/api/transfers", {"from_account_id": a["id"], "to_account_id": b["id"], "amount": 1})
    assert r.status_code == 422 and r.json()["detail"] == "Currency mismatch"


def test_transfer_unknown_account(client, make_account):
    a = make_account(balance=100)
    r = post(client, "/api/transfers", {"from_account_id": a["id"], "to_account_id": str(uuid.uuid4()),
                                        "amount": 1})
    assert r.status_code == 404


def test_cannot_transfer_from_external_account(client, make_account, db):
    from app.models import Account, AccountKind
    a = make_account(balance=100)
    ext = db.query(Account).filter_by(kind=AccountKind.external).one()
    r = post(client, "/api/transfers", {"from_account_id": str(ext.id), "to_account_id": a["id"], "amount": 1})
    assert r.status_code == 422


# ---------------------------------------------------------------- idempotency

def test_idempotency_key_required(client, make_account):
    a = make_account()
    r = client.post("/api/deposits", json={"account_id": a["id"], "amount": 5})
    assert r.status_code == 422


def test_retry_with_same_key_replays_without_moving_money(client, make_account, balance):
    a, b = make_account("A", balance=1000), make_account("B")
    body = {"from_account_id": a["id"], "to_account_id": b["id"], "amount": 300}
    first = post(client, "/api/transfers", body, idem="order-42")
    second = post(client, "/api/transfers", body, idem="order-42")
    assert first.status_code == second.status_code == 201
    assert second.headers.get("Idempotent-Replayed") == "true"
    assert first.json() == second.json()
    assert balance(a["id"]) == 700 and balance(b["id"]) == 300


def test_same_key_different_body_conflicts(client, make_account, balance):
    a, b = make_account("A", balance=1000), make_account("B")
    post(client, "/api/transfers", {"from_account_id": a["id"], "to_account_id": b["id"], "amount": 300},
         idem="k1")
    r = post(client, "/api/transfers", {"from_account_id": a["id"], "to_account_id": b["id"], "amount": 999},
             idem="k1")
    assert r.status_code == 409
    r = post(client, "/api/deposits", {"account_id": a["id"], "amount": 300}, idem="k1")
    assert r.status_code == 409
    assert balance(a["id"]) == 700


def test_failed_request_releases_key_for_retry(client, make_account, balance):
    a, b = make_account("A", balance=100), make_account("B")
    body = {"from_account_id": a["id"], "to_account_id": b["id"], "amount": 150}
    assert post(client, "/api/transfers", body, idem="k2").status_code == 422
    post(client, "/api/deposits", {"account_id": a["id"], "amount": 100})
    assert post(client, "/api/transfers", body, idem="k2").status_code == 201
    assert balance(a["id"]) == 50 and balance(b["id"]) == 150


# ---------------------------------------------------------------- reads / audit

def test_get_transaction(client, make_account):
    a = make_account()
    txn = post(client, "/api/deposits", {"account_id": a["id"], "amount": 7}).json()
    assert client.get(f"/api/transactions/{txn['id']}").json() == txn
    assert client.get(f"/api/transactions/{uuid.uuid4()}").status_code == 404


def test_statement_is_paginated_newest_first(client, make_account):
    a = make_account()
    for amt in range(1, 6):
        post(client, "/api/deposits", {"account_id": a["id"], "amount": amt})
    page1 = client.get(f"/api/accounts/{a['id']}/statement?limit=2").json()
    assert [e["amount"] for e in page1["entries"]] == [5, 4]
    assert page1["entries"][0]["balance_after"] == 15
    page2 = client.get(f"/api/accounts/{a['id']}/statement?limit=2&before={page1['next_cursor']}").json()
    assert [e["amount"] for e in page2["entries"]] == [3, 2]
    page3 = client.get(f"/api/accounts/{a['id']}/statement?limit=2&before={page2['next_cursor']}").json()
    assert [e["amount"] for e in page3["entries"]] == [1] and page3["next_cursor"] is None


def test_ledger_verify(client, make_account):
    a, b = make_account("A", balance=1000), make_account("B", balance=50)
    post(client, "/api/transfers", {"from_account_id": a["id"], "to_account_id": b["id"], "amount": 10})
    post(client, "/api/withdrawals", {"account_id": b["id"], "amount": 20})
    check = client.get("/api/ledger/verify").json()
    assert check["ok"] is True
    assert check["transactions_checked"] == 4
    assert check["total_by_currency"] == {"INR": 0}


def test_ledger_verify_detects_tampering(client, make_account, db):
    from sqlalchemy import text
    a = make_account(balance=1000)
    db.execute(text("UPDATE accounts SET balance = balance + 1 WHERE id = :id"), {"id": a["id"]})
    db.commit()
    check = client.get("/api/ledger/verify").json()
    assert check["ok"] is False and check["mismatched_accounts"] == [a["id"]]


def test_database_rejects_overdraft_even_if_code_had_a_bug(db, make_account):
    import pytest
    from sqlalchemy import text
    from sqlalchemy.exc import IntegrityError
    a = make_account(balance=10)
    with pytest.raises(IntegrityError):
        db.execute(text("UPDATE accounts SET balance = -1 WHERE id = :id"), {"id": a["id"]})
    db.rollback()
