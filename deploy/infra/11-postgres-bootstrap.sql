-- Demote the bootstrap login after Substrate's setup.sql has run.
--
-- The postgres image creates POSTGRES_USER=nestling as a superuser; the app
-- connects with that same login, so it must not stay one. This runs last in
-- the bootstrap, from the same trusted local socket:
--
--   cat deploy/infra/11-postgres-bootstrap.sql | kubectl -n nestling exec -i \
--     deploy/nestling-postgres -- psql -U nestling -d postgres -v ON_ERROR_STOP=1
--
-- Re-running the full bootstrap on an already-bootstrapped volume fails
-- loudly here (a plain role cannot create roles), which is intended.

ALTER ROLE nestling NOSUPERUSER NOCREATEDB NOCREATEROLE;
