-- Create the Substrate control-plane database on Nestling's PostgreSQL.
--
-- Run once per fresh volume, before installing Substrate (see DEPLOYMENT.md).
-- The local socket is trusted, so this needs no password:
--
--   cat deploy/infra/10-postgres-bootstrap.sql | kubectl -n nestling exec -i \
--     deploy/nestling-postgres -- psql -U nestling -d postgres -v ON_ERROR_STOP=1
--
-- The roles, schema and grants inside the database are provisioned by
-- Substrate's own setup.sql (substrate/pkg/postgressetup/setup.sql in the
-- pinned checkout), run against this database; the demotion of the
-- bootstrap login lives in 11-postgres-bootstrap.sql. Substrate itself
-- provisions nothing: "External databases are never provisioned by ateapi
-- or ate-setup."

SELECT 'CREATE DATABASE substrate'
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'substrate')\gexec
