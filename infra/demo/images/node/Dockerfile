FROM debian:bookworm-slim

ENV DEBIAN_FRONTEND=noninteractive

RUN printf '#!/bin/sh\nexit 101\n' > /usr/sbin/policy-rc.d \
    && chmod +x /usr/sbin/policy-rc.d \
    && apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        iproute2 \
        netcat-openbsd \
        nginx-light \
        openssh-server \
        procps \
        python3 \
        redis-server \
        redis-tools \
        sudo \
        supervisor \
        tini \
    && rm -f /usr/sbin/policy-rc.d \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --shell /bin/bash fleetops \
    && passwd --delete fleetops \
    && usermod --append --groups adm fleetops \
    && mkdir -p /run/sshd /run/fleetops /var/log/fleetops-demo \
    && chown fleetops:fleetops /run/fleetops /var/log/fleetops-demo

COPY sshd_config /etc/ssh/sshd_config
COPY app.py /opt/fleetops-demo/app.py
COPY demo-entrypoint.sh /usr/local/bin/demo-entrypoint
COPY demo-health.sh /usr/local/bin/demo-health
COPY fleetops-repair-app-permissions.sh /usr/local/sbin/fleetops-repair-app-permissions
COPY fleetops-restore-nginx-config.sh /usr/local/sbin/fleetops-restore-nginx-config

RUN chmod 0755 \
    /usr/local/bin/demo-entrypoint \
    /usr/local/bin/demo-health \
    /opt/fleetops-demo/app.py \
    /usr/local/sbin/fleetops-repair-app-permissions \
    /usr/local/sbin/fleetops-restore-nginx-config

EXPOSE 22 8080 6379

ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/demo-entrypoint"]
