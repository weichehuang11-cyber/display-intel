#!/bin/sh
# 選用：讓網頁版的「送到 GitHub」能用（NAS SSH，sudo sh set-token.sh）。
# 權杖：GitHub → Settings → Developer settings → Fine-grained tokens，只選 display-intel 這一個 repo，
#       Repository permissions 只開 Contents: Read and write，其他都不給；到期日設一年。
# 不想用了：sudo sh set-token.sh --remove
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
ENV="$(cd "$HERE/../../.." && pwd)/web-state/.env"
[ -f "$ENV" ] || { echo "❌ 找不到 $ENV，先跑 setup.sh"; exit 1; }
grep -v '^WEB_GITHUB_TOKEN=' "$ENV" > "$ENV.new" || true
if [ "${1:-}" != "--remove" ]; then
  printf "貼上權杖（畫面不會顯示）："; stty -echo; read -r T; stty echo; echo
  case "$T" in github_pat_*|ghp_*) ;; *) rm -f "$ENV.new"; echo "❌ 看起來不是 GitHub 權杖，沒改"; exit 1 ;; esac
  printf 'WEB_GITHUB_TOKEN=%s\n' "$T" >> "$ENV.new"; T=""
fi
chmod 600 "$ENV.new"; mv "$ENV.new" "$ENV"
DOCKER=$(command -v docker || echo /usr/local/bin/docker)
cd "$HERE" && "$DOCKER" compose up -d --force-recreate
echo "✅ 已更新，網頁服務重開中（約 30 秒）"
