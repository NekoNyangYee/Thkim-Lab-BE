#!/usr/bin/env bash
set -euo pipefail

revision=${1:?Expected the commit SHA}
archive=$(realpath -- "${2:?Expected the image archive}")
if [[ ! "$revision" =~ ^[0-9a-f]{40}$ ]]; then
  echo "Expected a full commit SHA." >&2
  exit 1
fi

release_image="thkim-lab-chat:$revision"
active_image=thkim-lab-chat:latest
cd "$HOME/apps/thkim-lab"
exec 9>.backend-deploy.lock
flock -n 9
mountpoint -q /srv/nekochat
compose=(docker compose -p thkim-lab -f compose.yaml -f compose.storage.yaml)
replace=(up -d --no-deps --no-build --pull never --force-recreate chat)
container=$("${compose[@]}" ps -q --all chat)
previous=$(docker inspect --format '{{.Image}}' "$container")
docker image load --input "$archive"

healthcheck() {
  local current
  current=$("${compose[@]}" ps -q chat)
  [[ -n "$current" ]] &&
    [[ "$(docker inspect --format '{{.Image}}' "$current")" == "$1" ]] &&
    curl --fail --silent --show-error --max-time 2 --retry 15 \
      --retry-delay 1 --retry-all-errors http://127.0.0.1:18100/api/health
}

candidate=$(docker image inspect --format '{{.Id}}' "$release_image")
[[ "$(docker image inspect --format '{{.Os}}/{{.Architecture}}' "$candidate")" == linux/arm64 ]]
[[ "$(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$candidate")" == "$revision" ]]
if [[ "$candidate" == "$previous" ]] && healthcheck "$candidate"; then
  docker image rm "$release_image" >/dev/null
  exit 0
fi

expired_rollback=$(docker image inspect --format '{{.Id}}' thkim-lab-chat:rollback 2>/dev/null || true)
docker image tag "$previous" thkim-lab-chat:rollback
docker image tag "$candidate" "$active_image"
if "${compose[@]}" "${replace[@]}" && healthcheck "$candidate"; then
  docker image rm "$release_image" >/dev/null
  if [[ -n "$expired_rollback" && "$expired_rollback" != "$previous" && "$expired_rollback" != "$candidate" ]]; then
    docker image rm "$expired_rollback" >/dev/null || echo "Older image remains referenced."
  fi
  echo "Deployed backend $revision"
  exit 0
fi

echo "New container failed. Restoring the previous image." >&2
docker image tag "$previous" "$active_image"
"${compose[@]}" "${replace[@]}"
healthcheck "$previous"
docker image rm "$release_image" >/dev/null
exit 1
