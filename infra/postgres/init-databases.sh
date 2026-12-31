#!/bin/bash
# Creates the databases and the roles that are missing, and gives the roles the
# passwords of .env. Runs when the pg-data volume is first initialised, then at
# each `make up` (service postgres-init): an existing site gets what is new.
# Connects as POSTGRES_USER (any name), who owns the databases created here.
set -e
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres \
     -v mpi_pass="$MPI_DB_PASS" -v keycloak_pass="$KEYCLOAK_DB_PASSWORD" <<-'EOSQL'
  SELECT 'CREATE DATABASE ehr' WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname='ehr')\gexec
  SELECT 'CREATE DATABASE hapi_fhir' WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname='hapi_fhir')\gexec

  SELECT 'CREATE DATABASE mpi' WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname='mpi')\gexec
  SELECT 'CREATE USER mpi' WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'mpi')\gexec
  ALTER USER mpi WITH PASSWORD :'mpi_pass';
  GRANT ALL PRIVILEGES ON DATABASE mpi TO mpi;

  SELECT 'CREATE USER keycloak' WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'keycloak')\gexec
  ALTER USER keycloak WITH PASSWORD :'keycloak_pass';
  SELECT 'CREATE DATABASE keycloak' WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname='keycloak')\gexec
  GRANT ALL PRIVILEGES ON DATABASE keycloak TO keycloak;
EOSQL

# PostgreSQL 15 revoked CREATE on the public schema from PUBLIC by default: it is
# given inside each database.
for name in mpi keycloak; do
    psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$name" \
         -c "GRANT ALL ON SCHEMA public TO $name"
done
