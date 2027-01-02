#!/bin/sh
# 選用：讓網頁版的「送到 GitHub」能用（NAS SSH，sudo sh set-token.sh）。
# 權杖：GitHub → Settings → Developer settings → Fine-grained tokens，只選 display-intel 這一個 repo（GitHub 改名後改選 panel-radar），
#       Repository permissions 開 Contents: Read and write 和 Pull requests: Read and write，其他都不給；到期日設一年。
#       只接受 github_pat_ 開頭的 fine-grained 權杖（ghp_ 開頭的 classic 權杖不收）。
#       送出的更正會放上 corrections/web-* 分支並開 Pull Request，由 Wei Che 在 GitHub 手動合併；不會直接寫 main。
#       前提：main 已開啟分支保護（或 ruleset），而且設定如下，才會擋住直接寫入 main：
#         - Require a pull request before merging（一定要經過 PR）
#         - Require approvals，至少 1 位審查者
#         - Do not allow bypassing the above settings（ruleset 則讓 bypass list 保持空白）
#         - 不允許 force push（Allow force pushes 不勾）
#         - 不允許刪除 main（Allow deletions 不勾）
#       沒有全部開啟時，有寫入權限的權杖或帳號仍可能直接改 main。
#       只讀寫 web-secrets/.env；不會改舊位置 web-state/.env。
# 不想用了：sudo sh set-token.sh --remove
set -eu
umask 077
HERE=$(cd "$(dirname "$0")" && pwd)
BASE="$(cd "$HERE/../../.." && pwd)"
SECRETS="$BASE/web-secrets"
ENV="$SECRETS/.env"
for P in "$SECRETS" "$ENV" "$SECRETS/.env.new"; do
  [ -L "$P" ] && { echo "❌ $P 是符號連結，沒有動任何東西。請回報"; exit 1; }
done
[ -d "$SECRETS" ] || { echo "❌ 找不到 $SECRETS，先跑 sudo sh setup.sh，沒有動任何東西"; exit 1; }
if [ ! -f "$ENV" ]; then
  if [ -f "$BASE/web-state/.env" ]; then
    echo "❌ 找不到 $ENV，但舊位置 $BASE/web-state/.env 還在。先跑 sudo sh setup.sh 讓它搬過去，沒有動任何東西"
  else
    echo "❌ 找不到 $ENV，先跑 sudo sh setup.sh，沒有動任何東西"
  fi
  exit 1
fi
grep -v '^WEB_GITHUB_TOKEN=' "$ENV" > "$ENV.new" || true
if [ "${1:-}" != "--remove" ]; then
  trap 'stty echo 2>/dev/null || true' EXIT INT TERM
  printf "貼上權杖（畫面不會顯示）："; stty -echo; read -r T; stty echo; echo
  case "$T" in
    github_pat_*) ;;
    ghp_*) T=""; rm -f "$ENV.new"; echo "❌ 這是 classic 權杖（ghp_），不收；請改用 github_pat_ 開頭的 fine-grained 權杖，沒改"; exit 1 ;;
    *) T=""; rm -f "$ENV.new"; echo "❌ 看起來不是 GitHub fine-grained 權杖（要 github_pat_ 開頭），沒改"; exit 1 ;;
  esac
  printf 'WEB_GITHUB_TOKEN=%s\n' "$T" >> "$ENV.new"; T=""
fi
chmod 600 "$ENV.new"; mv "$ENV.new" "$ENV"
DOCKER=$(command -v docker || echo /usr/local/bin/docker)
cd "$HERE" && "$DOCKER" compose up -d --force-recreate
echo "✅ 已更新，網頁服務重開中（約 30 秒）"
