#!/bin/bash
# =====================================================================
# Nexora.AI - Postgres first-run setup
#
# Runs ONCE, the first time the Postgres data volume is created
# (the official image runs every script in /docker-entrypoint-initdb.d/).
# To run it again: docker compose down -v   (WARNING: deletes all local data)
#
# Creates:
#   - role nexora_app: LOGIN, NOSUPERUSER, NOBYPASSRLS, CREATEDB, NOCREATEROLE
#     (superusers ignore Row-Level Security, so services must never use one;
#      CREATEDB lets Django/pytest create the test database - it does not affect RLS)
#   - in the app database AND in template1 (every new database, e.g. the test
#     database test_nexora, is copied from template1):
#       - extension "vector" (pgvector) in schema public
#       - schemas core, chat, voice, forms, ingestion, owned by nexora_app
#   - app database time zone UTC
# =====================================================================
set -e

APP_USER="${DB_USER:-nexora_app}"
APP_PASSWORD="${APP_DB_PASSWORD:?APP_DB_PASSWORD must be set in .env}"

echo "nexora-init: creating role '${APP_USER}'"

# 1. The only role the services use (roles are shared by all databases)
psql -v ON_ERROR_STOP=1 \
     --username "$POSTGRES_USER" \
     --dbname "$POSTGRES_DB" \
     -v app_user="$APP_USER" \
     -v app_password="$APP_PASSWORD" <<'EOSQL'
CREATE ROLE :"app_user" WITH
    LOGIN
    NOSUPERUSER
    NOBYPASSRLS
    CREATEDB
    NOCREATEROLE
    NOREPLICATION
    PASSWORD :'app_password';
EOSQL

# 2. pgvector + one schema per service, in the given database
setup_database() {
    echo "nexora-init: setting up pgvector and schemas in database '$1'"
    psql -v ON_ERROR_STOP=1 \
         --username "$POSTGRES_USER" \
         --dbname "$1" \
         -v app_user="$APP_USER" <<'EOSQL'
CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public;
GRANT USAGE ON SCHEMA public TO :"app_user";

CREATE SCHEMA IF NOT EXISTS core      AUTHORIZATION :"app_user";
CREATE SCHEMA IF NOT EXISTS chat      AUTHORIZATION :"app_user";
CREATE SCHEMA IF NOT EXISTS voice     AUTHORIZATION :"app_user";
CREATE SCHEMA IF NOT EXISTS forms     AUTHORIZATION :"app_user";
CREATE SCHEMA IF NOT EXISTS ingestion AUTHORIZATION :"app_user";
EOSQL
}

setup_database "$POSTGRES_DB"   # the app database (nexora)
setup_database template1        # the template for new databases (e.g. test_nexora)

# 3. App database only: allow connections, all times in UTC
psql -v ON_ERROR_STOP=1 \
     --username "$POSTGRES_USER" \
     --dbname "$POSTGRES_DB" \
     -v app_user="$APP_USER" \
     -v db_name="$POSTGRES_DB" <<'EOSQL'
GRANT CONNECT ON DATABASE :"db_name" TO :"app_user";
ALTER DATABASE :"db_name" SET timezone TO 'UTC';
EOSQL

echo "nexora-init: done"