-- =============================================================================
-- FPGA Cloud — migration 001_init
-- Target: Supabase PostgreSQL (also works on plain PostgreSQL 14+ for local dev;
-- the Supabase-only roles anon/authenticated are handled if present).
--
-- Run ONCE as a privileged role (Supabase 'postgres') in the SQL editor or psql.
-- It is not idempotent for tables; use 001_init_rollback.sql to reset a dev DB.
--
-- AFTER running, set the application role's password OUT OF BAND (never in git):
--     ALTER ROLE fpga_cloud_app WITH PASSWORD '<long random value>';
-- and in Supabase: Settings > API > make sure the 'fpga_cloud' schema is NOT in
-- "Exposed schemas".
--
-- Security model:
--   1. Tables live in a private schema, not reachable through the Data API.
--   2. The backend uses a dedicated login role with column-level INSERT/UPDATE
--      grants, no DELETE, no DDL, no BYPASSRLS, no superuser.
--   3. RLS is enabled as defence in depth. The policy below grants the app role
--      access; it does NOT provide per-user isolation. Per-user isolation is
--      enforced by owner filters in every query. Do not rely on RLS alone.
-- =============================================================================

BEGIN;

CREATE SCHEMA IF NOT EXISTS fpga_cloud;

-- ---- Restricted application role (no password here; see header) -------------
-- All privileged attributes (SUPERUSER, CREATEDB, CREATEROLE, REPLICATION,
-- BYPASSRLS) default to OFF. The backend verifies this again at startup.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'fpga_cloud_app') THEN
        CREATE ROLE fpga_cloud_app LOGIN NOINHERIT CONNECTION LIMIT 30;
    END IF;
END
$$;

-- ---- Sequences for human-readable IDs ----------------------------------------
CREATE SEQUENCE fpga_cloud.project_seq AS bigint START WITH 1 MINVALUE 1;
CREATE SEQUENCE fpga_cloud.device_seq  AS bigint START WITH 1 MINVALUE 1;

-- ---- updated_at trigger ---------------------------------------------------------
CREATE FUNCTION fpga_cloud.set_updated_at() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    NEW.updated_at := now();
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION fpga_cloud.set_updated_at() FROM PUBLIC;

-- ---- projects (soft delete via deleted_at) -----------------------------------------
CREATE TABLE fpga_cloud.projects (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    public_id   text NOT NULL UNIQUE
                DEFAULT ('PRJ-' || lpad(nextval('fpga_cloud.project_seq')::text, 6, '0')),
    owner_id    uuid NOT NULL REFERENCES auth.users (id) ON DELETE CASCADE,
    name        text NOT NULL,
    description text,
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now(),
    deleted_at  timestamptz,
    CONSTRAINT projects_public_id_format CHECK (public_id ~ '^PRJ-[0-9]{6,12}$'),
    CONSTRAINT projects_name_length CHECK (char_length(name) BETWEEN 1 AND 100),
    CONSTRAINT projects_description_length CHECK (description IS NULL OR char_length(description) <= 500)
);
CREATE INDEX projects_owner_active_idx
    ON fpga_cloud.projects (owner_id, created_at DESC, id DESC)
    WHERE deleted_at IS NULL;
CREATE TRIGGER projects_set_updated_at BEFORE UPDATE ON fpga_cloud.projects
    FOR EACH ROW EXECUTE FUNCTION fpga_cloud.set_updated_at();

-- ---- devices ---------------------------------------------------------------------------
CREATE TABLE fpga_cloud.devices (
    id                    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    public_id             text NOT NULL UNIQUE
                          DEFAULT ('DEV-' || lpad(nextval('fpga_cloud.device_seq')::text, 6, '0')),
    project_id            uuid NOT NULL REFERENCES fpga_cloud.projects (id) ON DELETE CASCADE,
    name                  text NOT NULL,
    description           text,

    -- Hardware the user DECLARED at registration (validated against the catalogue in code)
    esp32_model           text NOT NULL,
    declared_fpga_board   text NOT NULL,
    declared_fpga_family  text NOT NULL,
    declared_fpga_part    text NOT NULL,

    -- One-time device credential: only the SHA-256 hex digest is stored
    credential_hash       text NOT NULL UNIQUE,
    credential_issued_at  timestamptz NOT NULL DEFAULT now(),

    -- Live state reported by the ESP32
    first_seen_at         timestamptz,
    last_seen_at          timestamptz,
    firmware_version      text,
    wifi_connected        boolean,
    fpga_connected        boolean,
    running_fpga_version  text,

    -- FPGA identity as REPORTED (never trusted over the declared hardware)
    fpga_board            text,
    fpga_family           text,
    fpga_part             text,
    fpga_id               text,
    fpga_board_id         text,
    fpga_hw_revision      text,
    fpga_design_version   text,
    fpga_protocol_version text,
    identity_source       text,
    identity_reported_at  timestamptz,
    identity_status       text NOT NULL DEFAULT 'unreported',

    created_at            timestamptz NOT NULL DEFAULT now(),
    updated_at            timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT devices_public_id_format CHECK (public_id ~ '^DEV-[0-9]{6,12}$'),
    CONSTRAINT devices_name_length CHECK (char_length(name) BETWEEN 1 AND 100),
    CONSTRAINT devices_description_length CHECK (description IS NULL OR char_length(description) <= 500),
    CONSTRAINT devices_credential_hash_format CHECK (credential_hash ~ '^[0-9a-f]{64}$'),
    CONSTRAINT devices_identity_status_valid
        CHECK (identity_status IN ('unreported', 'matched', 'partial', 'mismatch')),
    CONSTRAINT devices_identity_source_valid
        CHECK (identity_source IS NULL OR identity_source IN ('heartbeat', 'identify')),
    CONSTRAINT devices_reported_lengths CHECK (
        (firmware_version      IS NULL OR char_length(firmware_version)      BETWEEN 1 AND 32) AND
        (running_fpga_version  IS NULL OR char_length(running_fpga_version)  BETWEEN 1 AND 32) AND
        (fpga_board            IS NULL OR char_length(fpga_board)            BETWEEN 1 AND 64) AND
        (fpga_family           IS NULL OR char_length(fpga_family)           BETWEEN 1 AND 64) AND
        (fpga_part             IS NULL OR char_length(fpga_part)             BETWEEN 1 AND 64) AND
        (fpga_id               IS NULL OR char_length(fpga_id)               BETWEEN 1 AND 64) AND
        (fpga_board_id         IS NULL OR char_length(fpga_board_id)         BETWEEN 1 AND 64) AND
        (fpga_hw_revision      IS NULL OR char_length(fpga_hw_revision)      BETWEEN 1 AND 64) AND
        (fpga_design_version   IS NULL OR char_length(fpga_design_version)   BETWEEN 1 AND 64) AND
        (fpga_protocol_version IS NULL OR char_length(fpga_protocol_version) BETWEEN 1 AND 64)
    )
);
CREATE INDEX devices_project_idx ON fpga_cloud.devices (project_id, created_at DESC, id DESC);
CREATE TRIGGER devices_set_updated_at BEFORE UPDATE ON fpga_cloud.devices
    FOR EACH ROW EXECUTE FUNCTION fpga_cloud.set_updated_at();

-- ---- device_commands (lease + retry state machine) ------------------------------------------
CREATE TABLE fpga_cloud.device_commands (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    device_id        uuid NOT NULL REFERENCES fpga_cloud.devices (id) ON DELETE CASCADE,
    command_type     text NOT NULL,
    payload          jsonb NOT NULL DEFAULT '{}'::jsonb,
    status           text NOT NULL DEFAULT 'pending',
    attempts         integer NOT NULL DEFAULT 0,
    max_attempts     integer NOT NULL DEFAULT 3,
    available_at     timestamptz NOT NULL DEFAULT now(),
    leased_at        timestamptz,
    lease_expires_at timestamptz,
    completed_at     timestamptz,
    result           jsonb,
    last_error       text,
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT device_commands_type_format CHECK (command_type ~ '^[a-z][a-z0-9_]{1,63}$'),
    CONSTRAINT device_commands_status_valid
        CHECK (status IN ('pending', 'leased', 'succeeded', 'failed')),
    CONSTRAINT device_commands_attempts_range CHECK (attempts >= 0 AND attempts <= max_attempts),
    CONSTRAINT device_commands_max_attempts_range CHECK (max_attempts BETWEEN 1 AND 10),
    CONSTRAINT device_commands_leased_has_lease
        CHECK (status <> 'leased' OR (leased_at IS NOT NULL AND lease_expires_at IS NOT NULL)),
    CONSTRAINT device_commands_terminal_has_completion
        CHECK (status NOT IN ('succeeded', 'failed') OR completed_at IS NOT NULL),
    CONSTRAINT device_commands_payload_size CHECK (octet_length(payload::text) <= 4096),
    CONSTRAINT device_commands_result_size CHECK (result IS NULL OR octet_length(result::text) <= 4096),
    CONSTRAINT device_commands_error_length CHECK (last_error IS NULL OR char_length(last_error) <= 500)
);
CREATE INDEX device_commands_open_idx
    ON fpga_cloud.device_commands (device_id, created_at, id)
    WHERE status IN ('pending', 'leased');
CREATE TRIGGER device_commands_set_updated_at BEFORE UPDATE ON fpga_cloud.device_commands
    FOR EACH ROW EXECUTE FUNCTION fpga_cloud.set_updated_at();

-- ---- schema version marker ------------------------------------------------------------------------
CREATE TABLE fpga_cloud.schema_migrations (
    version    text PRIMARY KEY,
    applied_at timestamptz NOT NULL DEFAULT now()
);
INSERT INTO fpga_cloud.schema_migrations (version) VALUES ('001_init');

-- ---- Lock out the Supabase Data API roles (if this is a Supabase database) ------------------------
DO $$
DECLARE r text;
BEGIN
    FOREACH r IN ARRAY ARRAY['anon', 'authenticated'] LOOP
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
            EXECUTE format('REVOKE ALL ON SCHEMA fpga_cloud FROM %I', r);
            EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA fpga_cloud FROM %I', r);
            EXECUTE format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA fpga_cloud FROM %I', r);
            EXECUTE format('REVOKE ALL ON ALL FUNCTIONS IN SCHEMA fpga_cloud FROM %I', r);
            EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA fpga_cloud REVOKE ALL ON TABLES FROM %I', r);
        END IF;
    END LOOP;
END
$$;
REVOKE ALL ON SCHEMA fpga_cloud FROM PUBLIC;

-- ---- Least-privilege grants for the application role ----------------------------------------------
GRANT USAGE ON SCHEMA fpga_cloud TO fpga_cloud_app;
GRANT USAGE ON SEQUENCE fpga_cloud.project_seq, fpga_cloud.device_seq TO fpga_cloud_app;

GRANT SELECT ON fpga_cloud.projects, fpga_cloud.devices, fpga_cloud.device_commands,
                fpga_cloud.schema_migrations TO fpga_cloud_app;

-- INSERT: only the columns the application supplies (ids, timestamps come from defaults).
GRANT INSERT (owner_id, name, description) ON fpga_cloud.projects TO fpga_cloud_app;
GRANT INSERT (project_id, name, description, esp32_model, declared_fpga_board,
              declared_fpga_family, declared_fpga_part, credential_hash)
      ON fpga_cloud.devices TO fpga_cloud_app;
GRANT INSERT (device_id, command_type, payload, max_attempts)
      ON fpga_cloud.device_commands TO fpga_cloud_app;

-- UPDATE: only mutable columns. credential_hash, public ids, owner_id, project_id and the
-- declared hardware can never be changed by the application role. updated_at is maintained
-- by the trigger. There is deliberately NO DELETE privilege anywhere (soft delete only).
GRANT UPDATE (name, description, deleted_at) ON fpga_cloud.projects TO fpga_cloud_app;
GRANT UPDATE (first_seen_at, last_seen_at, firmware_version, wifi_connected, fpga_connected,
              running_fpga_version, fpga_board, fpga_family, fpga_part, fpga_id, fpga_board_id,
              fpga_hw_revision, fpga_design_version, fpga_protocol_version, identity_source,
              identity_reported_at, identity_status)
      ON fpga_cloud.devices TO fpga_cloud_app;
GRANT UPDATE (status, attempts, available_at, leased_at, lease_expires_at, completed_at,
              result, last_error)
      ON fpga_cloud.device_commands TO fpga_cloud_app;

-- ---- Row-level security (defence in depth, see header) --------------------------------------------
ALTER TABLE fpga_cloud.projects          ENABLE ROW LEVEL SECURITY;
ALTER TABLE fpga_cloud.devices           ENABLE ROW LEVEL SECURITY;
ALTER TABLE fpga_cloud.device_commands   ENABLE ROW LEVEL SECURITY;
ALTER TABLE fpga_cloud.schema_migrations ENABLE ROW LEVEL SECURITY;

CREATE POLICY projects_app_access ON fpga_cloud.projects
    AS PERMISSIVE FOR ALL TO fpga_cloud_app USING (true) WITH CHECK (true);
CREATE POLICY devices_app_access ON fpga_cloud.devices
    AS PERMISSIVE FOR ALL TO fpga_cloud_app USING (true) WITH CHECK (true);
CREATE POLICY device_commands_app_access ON fpga_cloud.device_commands
    AS PERMISSIVE FOR ALL TO fpga_cloud_app USING (true) WITH CHECK (true);
CREATE POLICY schema_migrations_app_read ON fpga_cloud.schema_migrations
    AS PERMISSIVE FOR SELECT TO fpga_cloud_app USING (true);

COMMIT;
