#!/usr/bin/env bash

# psql wrapper - connects as the Postgres superuser

export PGPASSWORD=$POSTGRES_PASSWORD
psql \
    -h $POSTGRES_HOST \
    -p $POSTGRES_PORT \
    -U $POSTGRES_USER \
    "$@"
