# FPGA Cloud backend (BE-01 to BE-03)

FastAPI backend for the FPGA Cloud MVP: user/project/device management, ESP32 heartbeat and FPGA
identification, status, and a leased/at-least-once command queue.

> **Status: NOT production-ready and NOT integration-verified.** This module has never been started as a
> server, deployed, connected to a real Supabase project or PostgreSQL, or used from a browser or ESP32.
> What was actually executed (and what was not) is in [`../documentation/TEST_REPORT.md`](../documentation/TEST_REPORT.md).
> Read it before relying on anything here. Hardware behaviour is entirely unverified.
>
> **Windows 10/11 with PowerShell 5.1:** follow [`../documentation/WINDOWS_INTEGRATION_GUIDE.md`](../documentation/WINDOWS_INTEGRATION_GUIDE.md) and use `scripts\verify.ps1` (Linux/macOS/WSL: `scripts/verify.sh`).

## 1. What it provides

| Area | Endpoints |
|---|---|
| Health | `GET /health`, `GET /health/ready` |
| Core (user token) | `GET /api/v1/users/me`, `GET /api/v1/system/info` |
| Projects (user token) | `POST/GET /api/v1/projects`, `GET/PATCH/DELETE /api/v1/projects/{project_id}` (DELETE is a soft delete) |
| Devices (user token) | `POST/GET /api/v1/projects/{project_id}/devices`, `GET /api/v1/devices`, `GET /api/v1/devices/{device_id}`, `GET /api/v1/devices/{device_id}/status` |
| Device communication (device credential) | `POST /api/v1/devices/heartbeat`, `POST /api/v1/devices/{device_id}/identify`, `GET /api/v1/devices/{device_id}/commands/next`, `POST /api/v1/devices/{device_id}/commands/{command_id}/ack` |

Full request/response schemas: [`../documentation/api/endpoint-schemas.md`](../documentation/api/endpoint-schemas.md) (the approved contract).
Examples: [`../documentation/api/examples.md`](../documentation/api/examples.md).
Integration guide for the other teams: [`../documentation/integration-guide.md`](../documentation/integration-guide.md).

Not part of this module: frontend, ESP32 firmware, FPGA design, bitstream upload/storage and remote update.

## 2. Architecture in one minute

`router → service → repository → PostgreSQL`. Routers only handle HTTP; services hold the rules and are plain Python (database and
repositories are injected, which is what makes them unit-testable); repositories hold all SQL (SQLAlchemy Core + asyncpg, bound parameters only).

- **User auth:** Supabase JWT verified against the project's JWKS with an explicit algorithm allowlist (default `ES256,RS256`; `none` never; HS256 only if configured with a secret).
- **Device auth:** a one-time credential (`dc_` + 256 random bits). Only its SHA-256 is stored. A credential must belong to the device named in the request; the device ID alone never authenticates.
- **Database role:** the backend connects as `fpga_cloud_app` (no superuser, no `BYPASSRLS`, no DELETE, column-level INSERT/UPDATE grants). In production it refuses to start with a more powerful role. The tables are in a private schema `fpga_cloud`.
- **Commands:** at-least-once delivery with leases; **at most one in-flight command per device**; retry with backoff; acknowledgments are idempotent.

## 3. Requirements

Python 3.11+ (developed against 3.12), PostgreSQL 14+ (Supabase uses 15+), a Supabase project for user authentication.
Docker is only needed for the integration-test database.

## 4. Local setup

```bash
cd backend
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt          # exact pins are unverified against PyPI; run pip-audit
cp .env.example .env                         # then edit; never commit .env
```

**Database.** On Supabase, run `migrations/001_init.sql` in the SQL editor as `postgres`, then set the application role's password
**outside the repository**:

```sql
ALTER ROLE fpga_cloud_app WITH PASSWORD '<long random value>';
```

Then, in the Supabase dashboard, make sure the `fpga_cloud` schema is **not** listed under Exposed schemas (Data API).
On a plain local PostgreSQL, first run `tests/integration/local_auth_stub.sql` (creates the minimal `auth.users` table), then the migration.
Use `migrations/001_init_rollback.sql` only to reset a throwaway development database: it destroys all data.

**Run:**

```bash
uvicorn app.main:create_app --factory --reload            # development
gunicorn "app.main:create_app()" -k uvicorn.workers.UvicornWorker --bind 0.0.0.0:8000 --workers 2   # production style
```

The app needs a real Supabase `SUPABASE_URL` to verify user tokens (JWKS). Interactive docs are at `/docs` (disable with `ENABLE_DOCS=false`).

## 5. Configuration

All settings are environment variables (see `.env.example` for comments). Invalid combinations fail at startup.

| Variable | Default | Notes |
|---|---|---|
| `APP_ENV` | `production` | `local`, `test` or `production`. Production enables the strict checks below |
| `LOG_LEVEL` | `INFO` | Request bodies and `Authorization` headers are never logged |
| `ENABLE_DOCS` | `true` | Serves `/docs`, `/redoc`, `/openapi.json` |
| `CORS_ORIGINS` | *(empty)* | Comma-separated exact origins; `*` refused in production. Empty = no browser origin allowed |
| `MAX_REQUEST_BODY_BYTES` | `65536` | 1024–1048576. Enforced via `Content-Length` |
| `SUPABASE_URL` | **required** | `https://<ref>.supabase.co`; https required in production |
| `SUPABASE_JWKS_URL` / `SUPABASE_JWT_ISSUER` | derived | Defaults: `<url>/auth/v1/.well-known/jwks.json`, `<url>/auth/v1` |
| `SUPABASE_JWT_AUDIENCE` | `authenticated` | |
| `JWT_ALLOWED_ALGORITHMS` | `ES256,RS256` | Allowlist of `ES256 ES384 RS256 RS384 RS512 EdDSA HS256` |
| `SUPABASE_JWT_SECRET` | *(unset)* | Only for HS256 (legacy shared secret), 32+ characters |
| `JWT_LEEWAY_SECONDS` | `5` | Clock-skew tolerance (0–120) |
| `JWKS_CACHE_TTL_SECONDS` / `JWKS_MIN_REFRESH_INTERVAL_SECONDS` / `JWKS_FETCH_TIMEOUT_SECONDS` | `600` / `30` / `5` | |
| `DATABASE_URL` | **required** | `postgresql+asyncpg://fpga_cloud_app:<password>@host:5432/postgres` |
| `DATABASE_SSL_MODE` | `require` | `disable` (not in production), `require`, `verify-full` |
| `DATABASE_SSL_ROOT_CERT` | *(unset)* | CA file for `verify-full` |
| `DATABASE_POOL_SIZE` / `DATABASE_MAX_OVERFLOW` / `DATABASE_POOL_TIMEOUT_SECONDS` | `5` / `5` / `10` | Per worker process |
| `DATABASE_STATEMENT_TIMEOUT_MS` | `10000` | Applied per transaction |
| `DATABASE_DISABLE_PREPARED_STATEMENTS` | `false` | `true` only behind a transaction-mode pooler (port 6543) |
| `ALLOW_PRIVILEGED_DB_ROLE` | `false` | Local development escape hatch; refused in production |
| `COMMAND_LEASE_SECONDS` | `60` | 10–600 |
| `COMMAND_MAX_ATTEMPTS` | `3` | 1–10, stored per command when it is created |
| `COMMAND_RETRY_BACKOFF_SECONDS` | `15` | Delay = value × attempt |

Fixed by the master brief (not configurable): heartbeat interval 30 s, online threshold 90 s.

## 6. Testing

```bash
pytest -m "not integration"        # unit + API tests (no database)
pytest -m integration              # needs a PostgreSQL test database; see tests/integration/README.md
./scripts/verify.sh                # Linux/macOS/WSL: venv, unit/API tests, throwaway PostgreSQL via docker, integration tests, OpenAPI export
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\verify.ps1   # Windows PowerShell 5.1 equivalent (see the Windows guide)
python scripts/summarize_junit.py reports/unit.xml reports/integration.xml       # PASSED / FAILED / NOT EXECUTED counts (skipped is never 'passed')
```

`.github/workflows/backend.yml` runs the same steps in CI with a PostgreSQL service container.

| Suite | Needs | Verified how |
|---|---|---|
| Services, state machine, JWT verification, security helpers, SQL-grant coverage, static contract/import/package checks | nothing | Executed in the build sandbox (162 test functions passed) with an ad hoc runner |
| API tests (`TestClient`, in-memory fakes), config, middleware, session helpers | FastAPI, Pydantic | **NOT EXECUTED** |
| Integration tests (real PostgreSQL) | PostgreSQL | **NOT EXECUTED** |

The in-memory fakes mirror the SQL rules but cannot prove that the SQL works. Only the integration tests do.

## 7. OpenAPI

`python scripts/export_openapi.py` writes `../documentation/api/openapi.json` from the running application (no DB or network needed);
`--check` fails if the committed file is stale. **The file has not been generated yet** (FastAPI could not be installed where this was built).
Generate it, commit it, and add `--check` to CI.

## 8. Deploying to Render (not done)

1. **Supabase:** apply `migrations/001_init.sql`, set the `fpga_cloud_app` password, keep `fpga_cloud` unexposed, note the project URL and the **session pooler** connection string
   (user `fpga_cloud_app.<project-ref>`). Prefer the session pooler if Render cannot reach the direct host over IPv6 (unverified).
2. **Render:** create a Blueprint from `render.yaml` (repo root) or a manual Python web service with root directory `backend`, the build/start commands from that file, health check `/health`.
3. **Environment:** set `SUPABASE_URL`, `DATABASE_URL`, `CORS_ORIGINS` (your Vercel origin); leave the rest as in `render.yaml`. Never set the Supabase service-role key or the `postgres` password.
4. **Check:** open `/health` (200), then `/health/ready` (200 means the database is reachable and the startup role/schema checks passed; the process exits at startup if they fail).
5. Use an always-on plan: sleeping instances make every device look offline.

## 9. Security notes

- Secrets only in environment variables; `.env` is git-ignored. Passwords, device credentials and tokens are never returned by reads, never logged, and never echoed in validation errors.
- Authentication failures on device endpoints are indistinguishable from each other (no enumeration of device or project IDs).
- Ownership is enforced in every SQL statement (`owner_id`) as well as by the restricted role; RLS is defence in depth only.
- The restricted role cannot delete rows, change credentials, owners or declared hardware, or run DDL; `tests/test_sql_grants.py` statically checks the SQL against the grants and the integration tests check the database itself.
- No rate limiting is implemented (see limitations).

## 10. Known limitations

- **Never run end to end** (see the status box). Parts needing FastAPI/Pydantic/SQLAlchemy/PostgreSQL are unexecuted; hardware behaviour is unverified; dependency pins are unverified.
- `documentation/api/openapi.json` is not generated yet.
- No credential rotation or revocation (lost credential = register a new device); no public endpoint to create commands (internal service function only); no project restore/purge; no device edit/delete; no heartbeat history or update logs; no bitstream handling.
- No rate limiting. A request without `Content-Length` and with chunked encoding is refused (411). 500 responses produced by the server's outermost layer carry no CORS headers.
- Command delivery is at-least-once with one command in flight per device; handlers on the ESP32 must be idempotent (unverified in firmware). `pending_commands` keeps counting a leased command whose lease expired with no attempts left until the next poll marks it failed.
- A heartbeat never clears the identify-only fields; if the FPGA is swapped, the firmware should call identify again.
- Each worker process keeps its own JWKS cache and connection pool.
- `PyJWT` behaviour was only exercised on version 2.7.0 in the build sandbox, while `requirements.txt` pins 2.10.1.

## 11. Files

```
fpga-cloud/
├── .github/
│   └── workflows/
│       └── backend.yml
├── backend/
│   ├── app/
│   │   ├── api/
│   │   │   ├── v1/
│   │   │   │   ├── __init__.py
│   │   │   │   ├── device_comm.py
│   │   │   │   ├── devices.py
│   │   │   │   ├── projects.py
│   │   │   │   ├── router.py
│   │   │   │   ├── system.py
│   │   │   │   └── users.py
│   │   │   ├── __init__.py
│   │   │   ├── deps.py
│   │   │   ├── device_auth.py
│   │   │   ├── health.py
│   │   │   ├── pagination.py
│   │   │   ├── path_params.py
│   │   │   └── responses.py
│   │   ├── core/
│   │   │   ├── __init__.py
│   │   │   ├── command_state.py
│   │   │   ├── device_status.py
│   │   │   ├── identity.py
│   │   │   ├── ids.py
│   │   │   ├── jwt_verifier.py
│   │   │   └── security.py
│   │   ├── db/
│   │   │   ├── __init__.py
│   │   │   └── session.py
│   │   ├── repositories/
│   │   │   ├── __init__.py
│   │   │   ├── commands.py
│   │   │   ├── device_comm.py
│   │   │   ├── devices.py
│   │   │   ├── projects.py
│   │   │   └── rows.py
│   │   ├── schemas/
│   │   │   ├── __init__.py
│   │   │   ├── commands.py
│   │   │   ├── common.py
│   │   │   ├── device.py
│   │   │   ├── device_comm.py
│   │   │   ├── project.py
│   │   │   ├── system.py
│   │   │   ├── text_rules.py
│   │   │   ├── types.py
│   │   │   └── user.py
│   │   ├── services/
│   │   │   ├── __init__.py
│   │   │   ├── commands.py
│   │   │   ├── device_comm.py
│   │   │   ├── devices.py
│   │   │   ├── hardware_catalog.py
│   │   │   └── projects.py
│   │   ├── __init__.py
│   │   ├── config.py
│   │   ├── constants.py
│   │   ├── errors.py
│   │   ├── logging_config.py
│   │   ├── main.py
│   │   └── middleware.py
│   ├── migrations/
│   │   ├── 001_init.sql
│   │   └── 001_init_rollback.sql
│   ├── scripts/
│   │   ├── __init__.py
│   │   ├── export_openapi.py
│   │   ├── summarize_junit.py
│   │   ├── verify.ps1
│   │   └── verify.sh
│   ├── tests/
│   │   ├── integration/
│   │   │   ├── README.md
│   │   │   ├── __init__.py
│   │   │   ├── conftest.py
│   │   │   ├── helpers.py
│   │   │   ├── local_auth_stub.sql
│   │   │   ├── test_commands_sql.py
│   │   │   ├── test_database_role.py
│   │   │   ├── test_device_comm_sql.py
│   │   │   ├── test_devices_sql.py
│   │   │   ├── test_end_to_end.py
│   │   │   └── test_projects_sql.py
│   │   ├── __init__.py
│   │   ├── conftest.py
│   │   ├── fakes.py
│   │   ├── test_api_part2.py
│   │   ├── test_command_state.py
│   │   ├── test_commands_api.py
│   │   ├── test_commands_service.py
│   │   ├── test_config.py
│   │   ├── test_contract_conformance.py
│   │   ├── test_db_session.py
│   │   ├── test_device_comm_api.py
│   │   ├── test_device_comm_service.py
│   │   ├── test_device_status.py
│   │   ├── test_devices_api.py
│   │   ├── test_devices_service.py
│   │   ├── test_errors_middleware.py
│   │   ├── test_hardware_catalog.py
│   │   ├── test_hardware_resolution.py
│   │   ├── test_identity.py
│   │   ├── test_ids.py
│   │   ├── test_json_limits.py
│   │   ├── test_jwt_verifier.py
│   │   ├── test_package_hygiene.py
│   │   ├── test_projects_api.py
│   │   ├── test_projects_service.py
│   │   ├── test_projects_sql_builder.py
│   │   ├── test_security.py
│   │   ├── test_sql_grants.py
│   │   ├── test_static_imports.py
│   │   └── test_text_rules.py
│   ├── .env.example
│   ├── .gitignore
│   ├── README.md
│   ├── docker-compose.test.yml
│   ├── pytest.ini
│   ├── requirements-dev.txt
│   └── requirements.txt
├── documentation/
│   ├── api/
│   │   ├── database-assumptions.md
│   │   ├── endpoint-schemas.md
│   │   └── examples.md
│   ├── DELIVERY_CHECKLIST.md
│   ├── INTEGRATION_RESULTS_TEMPLATE.md
│   ├── TEST_REPORT.md
│   ├── WINDOWS_INTEGRATION_GUIDE.md
│   └── integration-guide.md
├── .gitattributes
└── render.yaml
```

## 12. Troubleshooting

| Symptom | Likely cause |
|---|---|
| Process exits at startup: "elevated attributes" | `DATABASE_URL` uses `postgres`/a privileged role; use `fpga_cloud_app` |
| Process exits at startup: "schema is missing or not accessible" | Migration not applied, or applied to a different database |
| `503 auth_unavailable` | The JWKS URL is unreachable and no key is cached; check `SUPABASE_URL` |
| Every token is `invalid_token` | Wrong `SUPABASE_URL`/issuer/audience, or the project signs with HS256 (set `JWT_ALLOWED_ALGORITHMS=HS256` and `SUPABASE_JWT_SECRET`) |
| `prepared statement ... already exists` errors | Transaction-mode pooler: set `DATABASE_DISABLE_PREPARED_STATEMENTS=true` |
| Browser calls fail with CORS errors | The exact frontend origin is missing from `CORS_ORIGINS` |
