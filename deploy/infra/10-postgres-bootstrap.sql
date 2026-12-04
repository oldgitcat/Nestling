-- Create the app login and databases on Nestling's PostgreSQL.
--
-- The image bootstrap created only the `postgres` superuser, which never
-- leaves the pod (pg_hba.conf rejects it on the network). This adds:
--   - role `nestling` (plain login) and its database for app and DBOS
--   - database `substrate` for Substrate's control plane
--
-- Run once per fresh volume, before installing Substrate (see DEPLOYMENT.md).
-- The local socket is trusted, so this needs no password:
--
--   PW=$(kubectl -n nestling get secret nestling-secrets \
--     -o jsonpath='{.data.POSTGRES_PASSWORD}' | base64 -d)
--   cat deploy/infra/10-postgres-bootstrap.sql | kubectl -n nestling exec -i \
--     deploy/nestling-postgres -- psql -U postgres -d postgres \
--     -v ON_ERROR_STOP=1 -v pw="$PW"
--
-- Idempotent; safe to re-run, for example to rotate the app password.
--
-- The roles, schema and grants inside the database `substrate` are
-- provisioned by Substrate's own setup.sql (substrate/pkg/postgressetup/
-- setup.sql in the pinned checkout), run against that database; Substrate
-- itself provisions nothing: "External databases are never provisioned by
-- ateapi or ate-setup."

SELECT 'CREATE ROLE nestling LOGIN'
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'nestling')\gexec

ALTER ROLE nestling PASSWORD :'pw';

SELECT 'CREATE DATABASE nestling OWNER nestling'
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'nestling')\gexec

SELECT 'CREATE DATABASE substrate'
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'substrate')\gexec
