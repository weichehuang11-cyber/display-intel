#!/bin/sh
# 周報 NAS 網頁版：第一次安裝，以及升級到資安加強版時再跑一次（NAS SSH，sudo sh setup.sh）。只動 /volume1/homes/display-intel。
# 資料夾：
#   repo/         程式和資料（容器 /repo，容器內使用者 10001 要能 git 更新，所以擁有者改成 10001）
#   web-state/    已看紀錄、網頁更正、sessions.json、pydeps（容器 /state，擁有者 10001）
#   web-secrets/  .env（登入密碼、WEB_GITHUB_TOKEN）；root 擁有、700/600，不掛進容器，只由 compose 讀成環境變數
set -eu
umask 077
HERE=$(cd -P "$(dirname "$0")" && pwd -P)
BASE=$(cd -P "$HERE/../../.." && pwd -P)
# 不用 -P 的話，repo 若是符號連結會被解析掉，底下的符號連結檢查就看不出來
# 從 $0 的路徑往上逐層看有沒有符號連結（工作目錄可能已被解析成實際路徑，所以不用 pwd -L）
case "$0" in
  /*) P=$0 ;;                       # 用完整路徑執行：從這個路徑往上查
  *)  P=${PWD:-$(pwd -P)}/$0 ;;     # 用相對路徑執行：從 shell 記下的工作目錄（可能含符號連結）往上查
esac
while [ "$P" != "/" ] && [ -n "$P" ]; do
  if [ -L "$P" ]; then
    echo "❌ $P 是符號連結，沒有動任何東西。請回報"
    exit 1
  fi
  P=$(dirname "$P")
done
case "$BASE" in
  /volume1/homes/display-intel|/volume1/homes/panel-radar) ;;
  *) if [ "${DI_SETUP_TEST:-}" = 1 ] && [ "$(id -u)" != 0 ]; then :   # 只給自動測試用（非 root）。用 sudo 或以 root 執行時 id -u 是 0，這個開關完全沒有作用
     else echo "❌ 這個 repo 要放在 /volume1/homes/display-intel/repo 或 /volume1/homes/panel-radar/repo（現在在 $BASE/repo），沒有動任何東西"; exit 1; fi ;;
esac
DOCKER=$(command -v docker || true)
[ -z "$DOCKER" ] && [ -x /usr/local/bin/docker ] && DOCKER=/usr/local/bin/docker
[ -z "$DOCKER" ] && [ -x /var/packages/ContainerManager/target/usr/bin/docker ] && DOCKER=/var/packages/ContainerManager/target/usr/bin/docker
[ -z "$DOCKER" ] && { echo "❌ 找不到 docker，請先在套件中心裝 Container Manager"; exit 1; }
APP_UID=10001   # 和 nas/web/Dockerfile 的 diweb 一致
STATE="$BASE/web-state"
SECRETS="$BASE/web-secrets"
# 符號連結檢查：任何一個路徑是符號連結就停，避免 root 跟著連結去改到別的檔案
for P in "$BASE" "$BASE/repo" "$STATE" "$SECRETS" "$STATE/.env" "$SECRETS/.env" "$STATE/.env.new" "$SECRETS/.env.new"; do
  if [ -L "$P" ]; then
    echo "❌ $P 是符號連結，沒有動任何東西。請回報"
    exit 1
  fi
done
mkdir -p "$STATE" "$SECRETS"
chmod 700 "$STATE"
chown root:root "$SECRETS" 2>/dev/null || true
chmod 700 "$SECRETS"

# 舊版把 .env 放在 web-state/（整個資料夾掛進容器）。搬到 web-secrets/，容器就碰不到這個檔案。
if [ -f "$STATE/.env" ]; then
  if [ -f "$SECRETS/.env" ]; then
    echo "❌ $STATE/.env 和 $SECRETS/.env 都存在，不知道要用哪一個，沒有動。請回報"
    exit 1
  fi
  mv "$STATE/.env" "$SECRETS/.env"
  echo "✅ 已把 .env 從 web-state/ 搬到 web-secrets/"
fi
if [ -f "$STATE/.env.new" ]; then rm -f "$STATE/.env.new"; fi

if [ ! -f "$SECRETS/.env" ]; then
  echo "設定網頁版的登入密碼（只有你知道，至少 10 個字；畫面不會顯示）"
  trap 'stty echo 2>/dev/null || true' EXIT INT TERM
  while :; do
    printf "密碼："; stty -echo; read -r P1; stty echo; echo
    printf "再輸入一次："; stty -echo; read -r P2; stty echo; echo
    [ "$P1" = "$P2" ] && [ ${#P1} -ge 10 ] && break
    echo "兩次不一樣或少於 10 個字，再來一次"
  done
  printf 'WEB_PASSWORD=%s\nWEB_SYNC_HOURS=2\n' "$P1" > "$SECRETS/.env"
  P1=""; P2=""
  echo "✅ 密碼存在 $SECRETS/.env（權限 600）"
else
  echo "✅ 已有 $SECRETS/.env，沒改"
fi
chown root:root "$SECRETS/.env" 2>/dev/null || true
chmod 600 "$SECRETS/.env"

# 容器改成非 root（UID 10001）執行：讓它能寫 web-state/，並能在 repo/ 裡 git 更新
if [ "$(id -u)" = 0 ]; then
  chown -R "$APP_UID:$APP_UID" "$STATE" "$BASE/repo"
else
  echo "（不是 root，略過 chown；NAS 上請用 sudo 跑）"
fi
chmod 700 "$STATE"

cd "$HERE"
# 本機 8792 被別的程式佔走就停下來（小手畫畫曾遇到 8088 被 DSM 自己的 nginx 佔用）
if ! "$DOCKER" ps --format '{{.Names}}' | grep -qx display-intel-web; then
  if python3 -c "import socket,sys;s=socket.socket();sys.exit(0 if s.connect_ex(('127.0.0.1',8792))==0 else 1)" 2>/dev/null; then
    echo "❌ 本機 8792 已經被別的程式用了，沒有啟動。把 sudo netstat -tlnp | grep 8792 的結果給 Claude"
    exit 1
  fi
fi
"$DOCKER" compose up -d --build
echo "等網頁服務起來（第一次約 1～3 分鐘）…"
i=0
while [ $i -lt 60 ]; do
  if curl -fsS http://127.0.0.1:8792/healthz >/dev/null 2>&1; then
    echo "✅ 網頁服務在 http://127.0.0.1:8792（版本：$(curl -fsS http://127.0.0.1:8792/version.json)）"
    exit 0
  fi
  i=$((i + 1)); sleep 5
done
echo "❌ 5 分鐘內沒起來，看紀錄：sudo $DOCKER logs --tail 50 display-intel-web"
exit 1
