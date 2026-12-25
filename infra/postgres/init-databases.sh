#!/bin/bash
# Runs once, when the pg-data volume is first initialised.
# Connects as POSTGRES_USER (any name), who owns the databases created here.
set -e
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
     -v mpi_pass="$MPI_DB_PASS" <<-'EOSQL'
  SELECT 'CREATE DATABASE ehr' WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname='ehr')\gexec
  SELECT 'CREATE DATABASE hapi_fhir' WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname='hapi_fhir')\gexec

  SELECT 'CREATE DATABASE mpi' WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname='mpi')\gexec
  SELECT format('CREATE USER mpi WITH PASSWORD %L', :'mpi_pass')
    WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'mpi')\gexec
  GRANT ALL PRIVILEGES ON DATABASE mpi TO mpi;
EOSQL

# Grant mpi user CREATE on the public schema inside the mpi database.
# PostgreSQL 15 revoked CREATE on public from PUBLIC by default, so this
# must be done with a connection scoped to the mpi database.
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname mpi <<-EOSQL
  GRANT ALL ON SCHEMA public TO mpi;
EOSQL
