-- Create Nestling's role and database on Substrate's PostgreSQL.
--
-- Run once per cluster, after applying 40-postgres-nestling.yaml:
--
--   PW=$(kubectl -n nestling get secret nestling-secrets \
--     -o jsonpath='{.data.POSTGRES_PASSWORD}' | base64 -d)
--   kubectl -n ate-system exec -i postgres-0 -c postgres -- \
--     psql -U postgres -v ON_ERROR_STOP=1 -v pw="$PW" < deploy/substrate/postgres-nestling.sql
--
-- The local socket is trusted, so this needs no password. Idempotent.

SELECT 'CREATE ROLE nestling LOGIN'
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'nestling')\gexec

ALTER ROLE nestling LOGIN PASSWORD :'pw';

SELECT 'CREATE DATABASE nestling OWNER nestling'
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'nestling')\gexec
