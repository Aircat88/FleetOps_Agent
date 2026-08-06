#!/bin/sh
set -eu

: "${NODE_ID:?NODE_ID is required}"
: "${NODE_ROLE:?NODE_ROLE is required}"

key_dir=/var/lib/fleetops-demo/ssh
authorized_key=/run/fleetops/id_ed25519.pub

if [ ! -s "$authorized_key" ]; then
    echo "The demo controller public key is missing: $authorized_key" >&2
    exit 1
fi

mkdir -p "$key_dir" /run/sshd /home/fleetops/.ssh /etc/fleetops-demo
if [ ! -s "$key_dir/ssh_host_ed25519_key" ]; then
    ssh-keygen -q -t ed25519 -N '' -f "$key_dir/ssh_host_ed25519_key"
fi
chmod 0700 "$key_dir"
chmod 0600 "$key_dir/ssh_host_ed25519_key"
chmod 0644 "$key_dir/ssh_host_ed25519_key.pub"

install -o fleetops -g fleetops -m 0600 "$authorized_key" /home/fleetops/.ssh/authorized_keys
chown fleetops:fleetops /home/fleetops/.ssh
chmod 0700 /home/fleetops/.ssh

cat > /etc/fleetops-demo/service.conf <<EOF
node_id=$NODE_ID
role=$NODE_ROLE
service_name=${SERVICE_NAME:-none}
service_version=${SERVICE_VERSION:-none}
EOF
chmod 0644 /etc/fleetops-demo/service.conf

case "$NODE_ROLE" in
    gateway)
        install -o root -g root -m 0644 \
            /etc/nginx/nginx.conf /run/fleetops/nginx.conf.known-good
        printf '%s\n' \
            'fleetops ALL=(root) NOPASSWD: /usr/sbin/nginx -s reload, /usr/local/sbin/fleetops-restore-nginx-config' \
            > /etc/sudoers.d/fleetops-demo-nginx
        chmod 0440 /etc/sudoers.d/fleetops-demo-nginx
        nginx -c /etc/nginx/nginx.conf -g 'daemon off;' \
            >> /var/log/fleetops-demo/gateway.log 2>&1 &
        ;;
    application)
        printf '%s\n' \
            'fleetops ALL=(root) NOPASSWD: /usr/local/sbin/fleetops-repair-app-permissions' \
            > /etc/sudoers.d/fleetops-demo-app
        chmod 0440 /etc/sudoers.d/fleetops-demo-app
        cat > /run/fleetops/supervisord.conf <<EOF
[unix_http_server]
file=/run/fleetops/supervisor.sock

[supervisord]
logfile=/var/log/fleetops-demo/supervisord.log
pidfile=/run/fleetops/supervisord.pid
nodaemon=false

[rpcinterface:supervisor]
supervisor.rpcinterface_factory=supervisor.rpcinterface:make_main_rpcinterface

[supervisorctl]
serverurl=unix:///run/fleetops/supervisor.sock

[program:order-service]
command=/usr/bin/env NODE_ID=$NODE_ID SERVICE_VERSION=${SERVICE_VERSION:-unknown} /usr/bin/python3 /opt/fleetops-demo/app.py
autostart=true
autorestart=false
stdout_logfile=/var/log/fleetops-demo/order-service.log
stderr_logfile=/var/log/fleetops-demo/order-service.log
EOF
        chown fleetops:fleetops /run/fleetops/supervisord.conf
        su -s /bin/sh fleetops -c \
            "/usr/bin/supervisord -c /run/fleetops/supervisord.conf"
        ;;
    data)
        redis-server /etc/redis/redis.conf --daemonize no \
            >> /var/log/fleetops-demo/redis.log 2>&1 &
        ;;
    *)
        echo "Unsupported NODE_ROLE: $NODE_ROLE" >&2
        exit 1
        ;;
esac

chmod 0644 /var/log/fleetops-demo/*.log 2>/dev/null || true

attempt=0
until /usr/local/bin/demo-health --service-only; do
    attempt=$((attempt + 1))
    if [ "$attempt" -ge 30 ]; then
        echo "Demo service did not become healthy for $NODE_ID" >&2
        exit 1
    fi
    sleep 1
done

exec /usr/sbin/sshd -D -e -f /etc/ssh/sshd_config
