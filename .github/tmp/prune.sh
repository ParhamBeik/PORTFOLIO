# Real Docker, real script, throwaway machine. `docker exec` (the databases) is skipped.
set -eu
mkdir -p "$HOME/bin"; real="$(command -v docker)"
printf '#!/bin/bash\n[ "$1" = exec ] && exit 0\nexec %s "$@"\n' "$real" >"$HOME/bin/docker"; chmod +x "$HOME/bin/docker"
for script in old new; do
  i=0
  for base in 3.16 3.17 3.18 3.19; do
    i=$((i+1)); docker pull -q "alpine:$base" >/dev/null
    docker tag "alpine:$base" "ghcr.io/parhambeik/portfolio-backend:r$i"; docker tag "alpine:$base" "ghcr.io/parhambeik/portfolio-frontend:r$i"
    docker rmi "alpine:$base" >/dev/null
  done
  docker tag ghcr.io/parhambeik/portfolio-frontend:r4 ghcr.io/parhambeik/portfolio-frontend:r5   # unchanged site
  docker pull -q busybox:1.35 >/dev/null
  docker run -d --name running ghcr.io/parhambeik/portfolio-backend:r4 sleep 600 >/dev/null
  file=portfolio-saas/ops/host/vps-self-optimize.sh
  [ $script = new ] || { git fetch -q --depth 1 origin batch/portfolio-2; git show "FETCH_HEAD:$file" >/tmp/old.sh; file=/tmp/old.sh; }
  echo "=== $script, before"; docker images --format '{{.Repository}}:{{.Tag}}  {{.CreatedAt}}' | grep -E "parhambeik|busybox"
  sudo env PATH="$HOME/bin:$PATH" bash "$file"
  echo "=== $script, after"; docker images --format '{{.Repository}}:{{.Tag}}' | grep -E "parhambeik|busybox" || true
  echo "containers left: $(docker ps -aq | wc -l)"
  docker rm -f running >/dev/null
done
# rerun
