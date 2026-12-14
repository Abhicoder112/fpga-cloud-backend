"""Package contents and hygiene checks (pure Python). Run from a source tree or from an extracted
delivery ZIP: they confirm the required deliverables are present and that nothing unsafe shipped."""

import re
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent

REQUIRED = [
    # application
    "backend/app/main.py", "backend/app/config.py", "backend/app/errors.py", "backend/app/middleware.py",
    "backend/app/db/session.py", "backend/app/core/jwt_verifier.py", "backend/app/core/security.py",
    "backend/app/api/deps.py", "backend/app/api/device_auth.py", "backend/app/api/v1/projects.py",
    "backend/app/api/v1/devices.py", "backend/app/api/v1/device_comm.py", "backend/app/services/commands.py",
    "backend/app/repositories/commands.py", "backend/app/repositories/device_comm.py",
    # tests: unit, API, integration
    "backend/tests/conftest.py", "backend/tests/test_commands_service.py", "backend/tests/test_commands_api.py",
    "backend/tests/test_contract_conformance.py", "backend/tests/integration/conftest.py",
    "backend/tests/integration/test_commands_sql.py", "backend/tests/integration/test_end_to_end.py",
    "backend/tests/integration/local_auth_stub.sql", "backend/tests/integration/README.md",
    # database, dependencies, configuration, tooling
    "backend/migrations/001_init.sql", "backend/migrations/001_init_rollback.sql",
    "backend/requirements.txt", "backend/requirements-dev.txt", "backend/.env.example", "backend/pytest.ini",
    "backend/docker-compose.test.yml", "backend/scripts/verify.ps1", "backend/scripts/verify.sh",
    "backend/scripts/summarize_junit.py", "backend/scripts/export_openapi.py", "backend/README.md",
    # documentation
    "documentation/WINDOWS_INTEGRATION_GUIDE.md", "documentation/INTEGRATION_RESULTS_TEMPLATE.md",
    "documentation/TEST_REPORT.md", "documentation/DELIVERY_CHECKLIST.md", "documentation/integration-guide.md",
    "documentation/api/endpoint-schemas.md", "documentation/api/examples.md", "documentation/api/database-assumptions.md",
    # deployment and CI
    "render.yaml", ".github/workflows/backend.yml", ".gitattributes",
]


def read(relative):
    return (ROOT / relative).read_text(encoding="utf-8")


def test_all_required_deliverables_are_present():
    missing = [p for p in REQUIRED if not (ROOT / p).is_file()]
    assert not missing, missing


def test_no_secrets_or_local_state_ship():
    assert not (BACKEND / ".env").exists() and not (ROOT / ".env").exists()
    example = read("backend/.env.example")
    assert "CHANGE_ME" in example
    assert not re.search(r"eyJ[A-Za-z0-9_-]{20,}|-----BEGIN|sk_live|service_role\s*[:=]\s*\S", example)
    for line in example.splitlines():
        if re.match(r"^[A-Z_]*(SECRET|PASSWORD|TOKEN|KEY)[A-Z_]*=\S", line):
            assert "CHANGE_ME" in line, f".env.example line looks like a real secret: {line.split('=')[0]}"
    for path in ROOT.rglob("*"):
        if path.is_file() and path.suffix in {".yml", ".yaml", ".sh", ".ps1", ".md", ".py", ".sql", ".txt", ".example"}:
            text = path.read_text(encoding="utf-8")
            assert not re.search(r"eyJ[A-Za-z0-9_-]{30,}\.[A-Za-z0-9_-]{10,}", text) or path.name.startswith("test_jwt"), path


def test_every_text_file_is_utf8_and_scripts_use_lf():
    for path in ROOT.rglob("*"):
        if path.is_file() and path.suffix in {".py", ".md", ".sql", ".yml", ".yaml", ".sh", ".ps1", ".txt", ".example", ".ini"}:
            path.read_bytes().decode("utf-8")
    assert b"\r" not in (BACKEND / "scripts" / "verify.sh").read_bytes()


def test_verify_ps1_is_ascii_powershell_5_1_safe():
    raw = (BACKEND / "scripts" / "verify.ps1").read_bytes()
    assert all(b < 128 for b in raw), "PowerShell 5.1 reads BOM-less scripts as ANSI: keep it ASCII"
    text = raw.decode("ascii")
    assert text.count("{") == text.count("}") and text.count("(") == text.count(")")
    for token in ("&&", "||", "??", "-Parallel", "$IsWindows"):
        assert token not in text, f"PowerShell 7-only construct {token!r}"
    assert "Set-StrictMode" in text and "$LASTEXITCODE" in text and "finally" in text


def test_the_test_database_listens_on_loopback_only():
    compose = read("backend/docker-compose.test.yml")
    assert '"127.0.0.1:55432:5432"' in compose and '"55432:5432"' not in compose


def test_documentation_covers_every_team_and_states_what_was_not_executed():
    guide = read("documentation/integration-guide.md")
    for heading in ("## 2. Frontend team", "## 3. ESP32 firmware team", "## 4. FPGA team", "## 5. Database team"):
        assert heading in guide, heading
    assert "idempotent" in guide
    assert "NOT EXECUTED" in read("documentation/TEST_REPORT.md")
    assert "NOT GENERATED" in read("documentation/DELIVERY_CHECKLIST.md")
    readme = read("backend/README.md")
    assert "NOT production-ready" in readme and "WINDOWS_INTEGRATION_GUIDE.md" in readme
    windows = read("documentation/WINDOWS_INTEGRATION_GUIDE.md")
    assert "NOT EXECUTED" in windows and "PowerShell 5.1" in windows and "verify.ps1" in windows
