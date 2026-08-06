#!/bin/sh
set -eu

cat /run/fleetops/nginx.conf.known-good > /etc/nginx/nginx.conf
chown root:root /etc/nginx/nginx.conf
chmod 0644 /etc/nginx/nginx.conf
/usr/sbin/nginx -t -c /etc/nginx/nginx.conf
if pgrep -x nginx >/dev/null 2>&1; then
    /usr/sbin/nginx -s reload
else
    /usr/sbin/nginx -c /etc/nginx/nginx.conf </dev/null >/dev/null 2>&1
fi
