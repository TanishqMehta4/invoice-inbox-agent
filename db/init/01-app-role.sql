-- Runs once when the Postgres container is first created (docker-entrypoint-initdb.d).
-- The application connects as this role. It is NOT a superuser and does NOT have
-- BYPASSRLS, so row-level security applies to every query it runs.
-- These are local development credentials; use a secret manager anywhere else.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'inbox_app') THEN
        CREATE ROLE inbox_app LOGIN PASSWORD 'inbox_app' NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
    END IF;
END $$;
