#!/bin/bash
# =====================================================================
# Nexora.AI - Postgres first-run setup
#
# Runs ONCE, the first time the Postgres data volume is created
# (the official image runs every script in /docker-entrypoint-initdb.d/).
# To run it again: docker compose down -v   (WARNING: deletes all local data)
#
# Creates:
#   - extension "vector" (pgvector) in schema public
#   - role nexora_app: LOGIN, NOSUPERUSER, NOBYPASSRLS, NOCREATEDB, NOCREATEROLE
#     (superusers ignore Row-Level Security, so services must never use one)
#   - schemas core, chat, voice, forms, ingestion, owned by nexora_app
#     (one schema per service so each service's Django tables don't clash)
#   - database time zone UTC
# =====================================================================
set -e

APP_USER="${DB_USER:-nexora_app}"
APP_PASSWORD="${APP_DB_PASSWORD:?APP_DB_PASSWORD must be set in .env}"

echo "nexora-init: setting up database '${POSTGRES_DB}' for role '${APP_USER}'"

psql -v ON_ERROR_STOP=1 \
     --username "$POSTGRES_USER" \
     --dbname "$POSTGRES_DB" \
     -v app_user="$APP_USER" \
     -v app_password="$APP_PASSWORD" \
     -v db_name="$POSTGRES_DB" <<'EOSQL'

-- 1. pgvector, installed once in public (every service can use it)
CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public;

-- 2. The only role the services use
CREATE ROLE :"app_user" WITH
    LOGIN
    NOSUPERUSER
    NOBYPASSRLS
    NOCREATEDB
    NOCREATEROLE
    NOREPLICATION
    PASSWORD :'app_password';

GRANT CONNECT ON DATABASE :"db_name" TO :"app_user";
GRANT USAGE ON SCHEMA public TO :"app_user";

-- 3. One schema per service, owned by nexora_app (so it can run migrations)
CREATE SCHEMA IF NOT EXISTS core      AUTHORIZATION :"app_user";
CREATE SCHEMA IF NOT EXISTS chat      AUTHORIZATION :"app_user";
CREATE SCHEMA IF NOT EXISTS voice     AUTHORIZATION :"app_user";
CREATE SCHEMA IF NOT EXISTS forms     AUTHORIZATION :"app_user";
CREATE SCHEMA IF NOT EXISTS ingestion AUTHORIZATION :"app_user";

-- 4. All times in UTC
ALTER DATABASE :"db_name" SET timezone TO 'UTC';

EOSQL

echo "nexora-init: done"