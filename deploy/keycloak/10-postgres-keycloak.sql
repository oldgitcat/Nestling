-- Create the Keycloak role and database on Nestling's PostgreSQL.
--
-- Idempotent: safe to run on a fresh volume and on an existing cluster.
-- The local socket is trusted, so this needs no password:
--
--   PW=$(openssl rand -hex 16)
--   kubectl -n keycloak create secret generic keycloak-secrets \
--     --from-literal=DB_PASSWORD="$PW" \
--     --from-literal=BOOTSTRAP_ADMIN_PASSWORD="$(openssl rand -hex 12)"
--   cat deploy/keycloak/10-postgres-keycloak.sql | kubectl -n nestling exec -i \
--     deploy/nestling-postgres -- psql -U postgres -d postgres \
--     -v ON_ERROR_STOP=1 -v pw="$PW"
--
-- Keycloak is optional infrastructure: do not run this (or apply
-- 00-keycloak.yaml below) when pointing the OIDC gate at an external
-- Keycloak instead (see DEPLOYMENT.md).

SELECT 'CREATE ROLE keycloak LOGIN'
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'keycloak')\gexec

ALTER ROLE keycloak PASSWORD :'pw';

SELECT 'CREATE DATABASE keycloak OWNER keycloak'
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'keycloak')\gexec
