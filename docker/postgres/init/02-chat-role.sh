#!/bin/bash
# =====================================================================
# Nexora.AI - read-only database role for chat-service (B16 / B20)
#
# Runs with 01-init.sh the first time the Postgres volume is created. For a database that
# already exists, run it once by hand (no data is lost; safe to run again):
#   docker compose exec postgres bash /docker-entrypoint-initdb.d/02-chat-role.sh
#
# Creates (or updates the password of):
#   - role nexora_chat_reader: LOGIN, NOSUPERUSER, NOBYPASSRLS, NOCREATEDB, NOCREATEROLE, NOINHERIT
#     It reads chunks for retrieval (B20) and never writes. Row-Level Security applies to it
#     like to nexora_app.
#   - CONNECT on the app database; USAGE on schemas public (pgvector types), ingestion and
#     core, in the app database and in template1 (so test databases get the same)
#   - SELECT on ingestion.chunks and core.knowledge_active_versions if they already exist.
#     The worker's migration (chunks) and core's migration (the view) also grant it when the
#     role exists, so it works in any order (decision 0004).
#
# Skipped (with a note) when CHAT_DB_PASSWORD is empty: the other services work without it.
# =====================================================================
set -e

CHAT_USER="${CHAT_DB_USER:-nexora_chat_reader}"
CHAT_PASSWORD="${CHAT_DB_PASSWORD:-}"
DB_NAME="${POSTGRES_DB:?POSTGRES_DB must be set}"
PG_USER="${POSTGRES_USER:?POSTGRES_USER must be set}"

if [ -z "$CHAT_PASSWORD" ]; then
    echo "nexora-init: CHAT_DB_PASSWORD is empty - role '${CHAT_USER}' not created (chat retrieval needs it)"
    exit 0
fi

echo "nexora-init: creating or updating role '${CHAT_USER}'"

# 1. The role (roles are shared by all databases). \gexec runs the generated statement.
psql -v ON_ERROR_STOP=1 \
     --username "$PG_USER" \
     --dbname "$DB_NAME" \
     -v chat_user="$CHAT_USER" \
     -v chat_password="$CHAT_PASSWORD" <<'EOSQL'
SELECT format(
    'CREATE ROLE %I WITH LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION PASSWORD %L',
    :'chat_user', :'chat_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'chat_user')
\gexec
SELECT format('ALTER ROLE %I WITH PASSWORD %L', :'chat_user', :'chat_password')
\gexec
EOSQL

# 2. Schema access, in the app database and in the template for test databases
for database in "$DB_NAME" template1; do
    psql -v ON_ERROR_STOP=1 \
         --username "$PG_USER" \
         --dbname "$database" \
         -v chat_user="$CHAT_USER" <<'EOSQL'
GRANT USAGE ON SCHEMA public TO :"chat_user";
GRANT USAGE ON SCHEMA ingestion TO :"chat_user";
GRANT USAGE ON SCHEMA core TO :"chat_user";
EOSQL
done

# 3. The two relations it reads, if their migrations already ran (only these two)
psql -v ON_ERROR_STOP=1 \
     --username "$PG_USER" \
     --dbname "$DB_NAME" \
     -v chat_user="$CHAT_USER" <<'EOSQL'
SELECT format('GRANT SELECT ON %s TO %I', relation, :'chat_user')
FROM unnest(ARRAY['ingestion.chunks', 'core.knowledge_active_versions']) AS relation
WHERE to_regclass(relation) IS NOT NULL
\gexec
EOSQL

psql -v ON_ERROR_STOP=1 \
     --username "$PG_USER" \
     --dbname "$DB_NAME" \
     -v chat_user="$CHAT_USER" \
     -v db_name="$DB_NAME" <<'EOSQL'
GRANT CONNECT ON DATABASE :"db_name" TO :"chat_user";
EOSQL

echo "nexora-init: role '${CHAT_USER}' ready"
