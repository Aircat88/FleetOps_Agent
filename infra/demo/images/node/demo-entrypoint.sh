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
        nginx -c /etc/nginx/nginx.conf -g 'daemon off;' \
            >> /var/log/fleetops-demo/gateway.log 2>&1 &
        ;;
    application)
        su -s /bin/sh fleetops -c \
            "NODE_ID='$NODE_ID' SERVICE_VERSION='${SERVICE_VERSION:-unknown}' python3 /opt/fleetops-demo/app.py" \
            >> /var/log/fleetops-demo/order-service.log 2>&1 &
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
