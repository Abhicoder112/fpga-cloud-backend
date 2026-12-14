#!/usr/bin/env bash
# Runs EVERYTHING that the build sandbox could not run: the FastAPI/Pydantic test suites, the
# PostgreSQL integration tests (SKIP LOCKED, concurrency, leases, retries, acknowledgment,
# transactions) and the OpenAPI export. Needs: python3.11+, docker with compose v2.
# Writes JUnit reports to backend/reports/. Exit status is non-zero if anything fails.
set -euo pipefail
cd "$(dirname "$0")/.."

COMPOSE="docker compose -f docker-compose.test.yml"
cleanup() { $COMPOSE down -v >/dev/null 2>&1 || true; }
trap cleanup EXIT

python3 -m venv .venv
# shellcheck disable=SC1091
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements-dev.txt
mkdir -p reports

echo "== 1/4 unit and API tests (no database) =="
pytest -m "not integration" -ra --junitxml=reports/unit.xml

echo "== 2/4 starting a throwaway PostgreSQL and applying the migration =="
$COMPOSE down -v >/dev/null 2>&1 || true
$COMPOSE up -d --wait
psql_exec() { $COMPOSE exec -T db psql -U postgres -d fpga_cloud_test -v ON_ERROR_STOP=1 "$@"; }
psql_exec < tests/integration/local_auth_stub.sql
psql_exec < migrations/001_init.sql
psql_exec -c "ALTER ROLE fpga_cloud_app WITH PASSWORD 'test-only-password'"

echo "== 3/4 integration tests against real PostgreSQL =="
export TEST_DATABASE_URL='postgresql+asyncpg://fpga_cloud_app:test-only-password@localhost:55432/fpga_cloud_test'
export TEST_ADMIN_DATABASE_URL='postgresql+asyncpg://postgres:admin-test-only@localhost:55432/fpga_cloud_test'
export TEST_DATABASE_SSL_MODE=disable
pytest -m integration -ra --junitxml=reports/integration.xml

echo "== 4/4 OpenAPI export =="
python scripts/export_openapi.py

echo
echo "ALL STEPS PASSED. Reports: backend/reports/unit.xml, backend/reports/integration.xml"
echo "Commit documentation/api/openapi.json, then update documentation/TEST_REPORT.md with the real results."
