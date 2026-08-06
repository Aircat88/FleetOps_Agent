from pathlib import Path


def test_nginx_restore_helper_supports_bind_mounts_and_detaches_startup():
    script = Path(
        "infra/demo/images/node/fleetops-restore-nginx-config.sh"
    ).read_text(encoding="utf-8")

    assert "install " not in script
    assert (
        "cat /run/fleetops/nginx.conf.known-good > /etc/nginx/nginx.conf"
        in script
    )
    assert (
        "/usr/sbin/nginx -c /etc/nginx/nginx.conf "
        "</dev/null >/dev/null 2>&1"
        in script
    )
