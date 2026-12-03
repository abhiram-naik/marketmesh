#!/bin/sh
# Container entrypoint: apply migrations, load demo data if the DB is empty, start the API.
set -e
alembic upgrade head
python -m app.seed
exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}"
