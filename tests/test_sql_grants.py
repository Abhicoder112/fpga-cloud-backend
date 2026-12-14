"""Static check: every column the repositories INSERT or UPDATE is covered by the restricted
role's column-level grants in migrations/001_init.sql. A mismatch would surface in production
as 'permission denied'. This inspects text only; it does not replace the integration tests."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MIGRATION = (ROOT / "migrations" / "001_init.sql").read_text(encoding="utf-8")


def grant_columns(kind: str, table: str) -> set[str]:
    match = re.search(rf"GRANT {kind} \(([^)]*)\)\s+ON fpga_cloud\.{table} TO fpga_cloud_app", MIGRATION)
    assert match, f"no column-level {kind} grant for {table}"
    return {c.strip() for c in match.group(1).split(",")}


def set_columns(sql: str) -> set[str]:
    set_clause = re.search(r"\bSET\b(.*?)\bWHERE\b", sql, re.S).group(1)
    return set(re.findall(r"\b(\w+)\s*=\s*", set_clause))


def insert_columns(source: str, table: str) -> set[str]:
    match = re.search(rf"INSERT INTO fpga_cloud\.{table}\s*\((.*?)\)", source, re.S)
    assert match, f"no INSERT into {table} found"
    return {c.strip() for c in match.group(1).split(",")}


def test_device_comm_updates_are_granted():
    from app.repositories.device_comm import HEARTBEAT_SQL, HEARTBEAT_WITH_IDENTITY_SQL, IDENTIFY_SQL

    granted = grant_columns("UPDATE", "devices")
    for name, sql in [("heartbeat", HEARTBEAT_SQL), ("heartbeat+identity", HEARTBEAT_WITH_IDENTITY_SQL),
                      ("identify", IDENTIFY_SQL)]:
        columns = set_columns(sql)
        assert columns, name
        assert columns <= granted, (name, sorted(columns - granted))


def test_never_writes_columns_the_app_role_must_not_change():
    from app.repositories.device_comm import HEARTBEAT_SQL, HEARTBEAT_WITH_IDENTITY_SQL, IDENTIFY_SQL

    forbidden = {"credential_hash", "public_id", "project_id", "declared_fpga_board", "declared_fpga_family",
                 "declared_fpga_part", "esp32_model", "id", "created_at"}
    for sql in (HEARTBEAT_SQL, HEARTBEAT_WITH_IDENTITY_SQL, IDENTIFY_SQL):
        assert not (set_columns(sql) & forbidden)


def test_project_and_device_inserts_are_granted():
    projects_src = (ROOT / "app" / "repositories" / "projects.py").read_text(encoding="utf-8")
    devices_src = (ROOT / "app" / "repositories" / "devices.py").read_text(encoding="utf-8")
    assert insert_columns(projects_src, "projects") == grant_columns("INSERT", "projects")
    assert insert_columns(devices_src, "devices") == grant_columns("INSERT", "devices")


def test_project_updates_are_granted():
    from app.repositories.projects import build_update_sql

    granted = grant_columns("UPDATE", "projects")
    assert set_columns(build_update_sql({"name": "x", "description": None})) <= granted
    assert "deleted_at" in granted  # used by the soft-delete statement in repositories/projects.py
    assert "SET deleted_at = now()" in (ROOT / "app" / "repositories" / "projects.py").read_text(encoding="utf-8")


def test_command_updates_are_granted_and_exclude_protected_columns():
    from app.repositories.commands import CLAIM_SQL, COMPLETE_SQL, RETRY_SQL, SWEEP_SQL

    granted = grant_columns("UPDATE", "device_commands")
    forbidden = {"id", "device_id", "command_type", "payload", "max_attempts", "created_at"}
    for name, sql in [("sweep", SWEEP_SQL), ("claim", CLAIM_SQL), ("complete", COMPLETE_SQL), ("retry", RETRY_SQL)]:
        columns = set_columns(sql)
        assert columns, name
        assert columns <= granted, (name, sorted(columns - granted))
        assert not (columns & forbidden), name


def test_command_insert_is_granted():
    source = (ROOT / "app" / "repositories" / "commands.py").read_text(encoding="utf-8")
    assert insert_columns(source, "device_commands") == grant_columns("INSERT", "device_commands")


def test_claim_takes_the_device_lock_before_checking_whether_a_command_is_in_flight():
    import inspect
    from app.repositories import commands

    assert "FOR NO KEY UPDATE" in commands.LOCK_DEVICE_SQL
    source = inspect.getsource(commands.SqlCommandRepository.claim_next)
    assert source.index("LOCK_DEVICE_SQL") < source.index("CLAIM_SQL")
    assert "NOT EXISTS" in commands.CLAIM_SQL and "lease_expires_at > now()" in commands.CLAIM_SQL
    assert "SKIP LOCKED" in commands.CLAIM_SQL


def test_no_repository_statement_deletes_or_truncates():
    for path in (ROOT / "app" / "repositories").glob("*.py"):
        source = path.read_text(encoding="utf-8").upper()
        assert "DELETE FROM" not in source and "TRUNCATE" not in source, path.name
