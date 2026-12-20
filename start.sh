#!/bin/bash
# يشغّل PostgreSQL مؤقتاً داخل الحاوية ثم البوت. كل تشغيل = قاعدة فارغة جديدة.
set -e

PGBIN=$(ls -d /usr/lib/postgresql/*/bin | sort -V | tail -n 1)
PGDATA=/tmp/pgdata
PGPORT=5432

rm -rf "$PGDATA"
mkdir -p "$PGDATA"
chown postgres:postgres "$PGDATA"
chmod 700 "$PGDATA"

runuser -u postgres -- "$PGBIN/initdb" -D "$PGDATA" -A trust -E UTF8 >/dev/null
runuser -u postgres -- "$PGBIN/pg_ctl" -D "$PGDATA" -o "-c listen_addresses=127.0.0.1 -c port=$PGPORT -c max_connections=200 -c fsync=off -c synchronous_commit=off -c unix_socket_directories=/tmp" -w -t 60 start >/dev/null

runuser -u postgres -- "$PGBIN/createdb" -h 127.0.0.1 -p $PGPORT botdb

# يتجاهل أي DATABASE_URL قديم من Railway
export DATABASE_URL="postgresql://postgres@127.0.0.1:$PGPORT/botdb"
unset POSTGRES_URL POSTGRESQL_URL DB_FILE
echo "✅ PostgreSQL المؤقت جاهز (قاعدة فارغة)"

exec python bot.py
