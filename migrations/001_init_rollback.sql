-- =============================================================================
-- FPGA Cloud — rollback of 001_init.   !!! DESTROYS ALL FPGA CLOUD DATA !!!
-- For local/dev databases only. Never run against production data.
-- =============================================================================
BEGIN;

DROP SCHEMA IF EXISTS fpga_cloud CASCADE;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'fpga_cloud_app') THEN
        DROP OWNED BY fpga_cloud_app;
        DROP ROLE fpga_cloud_app;
    END IF;
END
$$;

COMMIT;
