-- ONLY for a plain local PostgreSQL (not Supabase): create the minimal auth.users table
-- that migrations/001_init.sql references. Run as a privileged role BEFORE 001_init.sql.
CREATE SCHEMA IF NOT EXISTS auth;
CREATE TABLE IF NOT EXISTS auth.users (id uuid PRIMARY KEY);
