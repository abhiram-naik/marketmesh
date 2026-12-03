from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse

from app.errors import DomainError
from app.routers import accounts, payments

app = FastAPI(
    title="MarketMesh API",
    version="0.1.0",
    description=(
        "Transaction processing backend: accounts, a double-entry ledger, deposits, "
        "withdrawals and transfers with idempotency keys and row-level locking.\n\n"
        "Amounts are integers in minor units (12550 = 125.50). Every POST that moves "
        "money needs an `Idempotency-Key` header."
    ),
)


@app.exception_handler(DomainError)
async def domain_error_handler(_: Request, exc: DomainError):
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.message, **exc.details})


@app.get("/", include_in_schema=False)
def root():
    return RedirectResponse("/docs")


@app.get("/api/health", tags=["meta"])
def health():
    return {"status": "ok"}


app.include_router(accounts.router, prefix="/api")
app.include_router(payments.router, prefix="/api")
