#!/usr/bin/env bash
# Unified lifecycle for the container-managed Linux lab.
set -euo pipefail

usage() {
  echo 'Usage: bash scripts/manage_container.sh build|start|stop|restart|status|logs|rollback'
  echo '       bash scripts/manage_container.sh deploy sre-lab-api:<version>'
}
case "${1:-}" in
  --help|-h) usage; exit 0 ;;
  build|start|stop|restart|status|logs|rollback) [[ $# == 1 ]] || { usage; exit 2; } ;;
  deploy) [[ $# == 2 && $2 =~ ^sre-lab-api:[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$ ]] || { usage; exit 2; } ;;
  *) usage >&2; exit 2 ;;
esac

export SRE_MANAGER_PROJECT_DIR
SRE_MANAGER_PROJECT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
cd -- "$SRE_MANAGER_PROJECT_DIR"
export DOCKER_HOST=unix:///var/run/docker.sock
unset DOCKER_CONTEXT
manager=(docker compose --project-name sre-lab-manager --env-file /dev/null -f compose.manager.yaml)

if [[ $1 == logs ]]; then
    exec "${manager[@]}" logs --tail 100 manager
fi
if [[ $1 == status ]]; then
    "${manager[@]}" ps --all manager
    exec "${manager[@]}" run --rm --no-deps -T manager python -m ops.stack status
fi

# Multiple shell invocations cannot update the image or toggle the manager
# concurrently. Release/healing operations also take the shared workload lock.
mkdir -p runtime
exec 9>runtime/manager-lifecycle.lock
flock -w 300 9 || { echo 'Another management command is still running.' >&2; exit 1; }

if [[ $1 == build ]]; then
    plugin=$(docker info --format '{{range .ClientInfo.Plugins}}{{if eq .Name "compose"}}{{.Path}}{{end}}{{end}}')
    [[ -n $plugin && -x $plugin ]] || { echo 'Install the Docker Compose CLI plugin first.' >&2; exit 1; }
    docker image inspect sre-lab-api:0.3.0 >/dev/null
    context=$(mktemp -d)
    trap 'rm -rf -- "$context"' EXIT
    install -m 0755 "$(command -v docker)" "$context/docker"
    install -m 0755 "$plugin" "$context/docker-compose"
    install -m 0644 Dockerfile.manager "$context/Dockerfile"
    mkdir "$context/ops"
    install -m 0644 ops/*.py "$context/ops/"
    docker build -t sre-lab-manager:local "$context"
    exit 0
fi

# An enabled legacy unit would start its own healer on the next boot.
if command -v systemctl >/dev/null && (
    systemctl is-active --quiet sre-lab.service ||
    systemctl is-active --quiet sre-lab-healer.service ||
    systemctl is-enabled --quiet sre-lab.service
); then
    echo 'Legacy sre-lab.service owns this stack. Stop and disable it before migrating.' >&2
    exit 1
fi

start() {
    if ! "${manager[@]}" up --wait --wait-timeout 240 -d manager; then
        # Docker's restart policy can keep retrying after Compose reports a
        # failed start. Leave the stop path usable, including orphan cleanup.
        echo 'Manager failed its startup check; stopping the lab. Inspect manager logs.' >&2
        stop
        return 1
    fi
}

stop() {
    "${manager[@]}" stop manager
    # Recover from a previously killed or absent manager that never handled SIGTERM.
    local running
    running=$(docker ps -q --filter label=com.docker.compose.project=sre-lab)
    if [[ -n $running ]]; then
        "${manager[@]}" run --rm --no-deps -T manager python -m ops.stack stop
    fi
}

case "$1" in
    start) start ;;
    stop) stop ;;
    restart) stop; start ;;
    deploy) "${manager[@]}" exec -T manager python -m ops.deploy deploy --image "$2" ;;
    rollback) "${manager[@]}" exec -T manager python -m ops.deploy rollback ;;
esac
