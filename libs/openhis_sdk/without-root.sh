#!/bin/sh
# Starts a service with an account that has no rights (10001), not with the one of root.
# In the volumes, what the versions up to 0.8 wrote belongs to root: it changes owner first.
set -e
if [ "$(id -u)" = 0 ]; then
    mkdir -p /data
    find /data ! -user 10001 -exec chown -h 10001:10001 {} +
    exec setpriv --reuid=10001 --regid=10001 --clear-groups --bounding-set=-all --no-new-privs \
        env HOME=/tmp "$@"
fi
exec "$@"
