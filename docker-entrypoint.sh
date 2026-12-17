#!/bin/sh
# Starts as root only to make the mounted data folder writable (a platform volume arrives owned by root),
# then serves as the unprivileged "app" user. set -e: if this fails, the server does not start as root.
set -e
[ -d /data ] && chown -R app:app /data
exec setpriv --reuid=app --regid=app --init-groups uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}" --workers 1
