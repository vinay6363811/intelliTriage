-- Least-Privilege PostgreSQL Roles for IntelliTriage
-- Run as PostgreSQL superuser during production database provisioning:
--   psql -U postgres -d intellitriage -f backend/scripts/init_db_roles.sql

-- 1. Schema Migrator Role (used ONLY during CI/CD Alembic migrations)
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'intellitriage_migrator') THEN
        CREATE ROLE intellitriage_migrator WITH LOGIN PASSWORD 'REPLACE_WITH_STRONG_MIGRATOR_PASSWORD'
            NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT;
    END IF;
END
$$;

-- 2. Application Runtime Role (used by FastAPI Uvicorn workers: DML only, NO DDL)
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'intellitriage_app') THEN
        CREATE ROLE intellitriage_app WITH LOGIN PASSWORD 'REPLACE_WITH_STRONG_RUNTIME_PASSWORD'
            NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT;
    END IF;
END
$$;

-- Restrict public schema creation by default
REVOKE CREATE ON SCHEMA public FROM PUBLIC;

-- Allow migrator to run Alembic migrations on schema public
GRANT USAGE, CREATE ON SCHEMA public TO intellitriage_migrator;

-- Restrict runtime role to USAGE + row-level DML (SELECT, INSERT, UPDATE, DELETE)
GRANT USAGE ON SCHEMA public TO intellitriage_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO intellitriage_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO intellitriage_app;

-- Automatically grant DML (never TRUNCATE/ALTER/DROP) on future tables created by migrator
ALTER DEFAULT PRIVILEGES FOR ROLE intellitriage_migrator IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO intellitriage_app;

ALTER DEFAULT PRIVILEGES FOR ROLE intellitriage_migrator IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO intellitriage_app;
