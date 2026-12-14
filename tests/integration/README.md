# Integration tests (real PostgreSQL)

**Status: written, never executed.** They are skipped unless both variables are set.

## One-time setup (local PostgreSQL 14+)

```bash
createdb fpga_cloud_test
psql fpga_cloud_test -f tests/integration/local_auth_stub.sql   # skip on Supabase: auth.users exists
psql fpga_cloud_test -f migrations/001_init.sql
psql fpga_cloud_test -c "ALTER ROLE fpga_cloud_app WITH PASSWORD 'test-only-password'"
```

## Run

```bash
export TEST_DATABASE_URL='postgresql+asyncpg://fpga_cloud_app:test-only-password@localhost:5432/fpga_cloud_test'
export TEST_ADMIN_DATABASE_URL='postgresql+asyncpg://postgres:<admin password>@localhost:5432/fpga_cloud_test'
export TEST_DATABASE_SSL_MODE=disable      # local only; default is "require"
pytest -m integration
```

- `TEST_DATABASE_URL` must be the **restricted** `fpga_cloud_app` login: the tests also prove
  that role cannot DELETE, change owner, or read other users' rows via the repositories.
- `TEST_ADMIN_DATABASE_URL` is used only to create/remove rows in `auth.users` and to inspect tables.
- Never point these at a production database. The tests insert and delete rows.
- Against Supabase, inserting a bare `(id)` row into `auth.users` may be rejected if your project
  has extra NOT NULL columns; adjust `make_user` in `conftest.py` if so.

## What is covered

| File | Covers |
|---|---|
| `test_database_role.py` | restricted role: no elevated attributes, forbidden statements denied |
| `test_projects_sql.py` | project SQL: ownership isolation, soft delete, paging, constraints |
| `test_devices_sql.py` | device registration, owner-scoped reads, status from the DB clock, unique credential hash |
| `test_device_comm_sql.py` | credential lookup, heartbeat/identify semantics, concurrency, row-lock behaviour |
| `test_commands_sql.py` | enqueue, lease/expiry/retry/sweep, `SKIP LOCKED` under concurrency, grants, cascade |
| `test_end_to_end.py` | services + real SQL: register, heartbeat, identify, enqueue, poll, ack, soft-delete lockout |

`pytest -m integration` runs only these. Plain `pytest` skips them when the variables are not set.
Run them against a throwaway database: they create and delete rows.
