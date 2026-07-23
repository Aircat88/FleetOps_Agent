#!/bin/sh
set -eu

service_only=false
if [ "${1:-}" = "--service-only" ]; then
    service_only=true
fi

case "${NODE_ROLE:-}" in
    gateway)
        curl --fail --silent --max-time 2 http://127.0.0.1:8080/health >/dev/null
        ;;
    application)
        curl --fail --silent --max-time 2 http://127.0.0.1:8080/health >/dev/null
        ;;
    data)
        test "$(redis-cli -h 127.0.0.1 -p 6379 ping)" = "PONG"
        ;;
    *)
        exit 1
        ;;
esac

if [ "$service_only" = false ]; then
    pgrep -x sshd >/dev/null
fi
