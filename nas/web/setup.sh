#!/bin/sh
# 周報 NAS 網頁版：第一次安裝（NAS SSH，sudo sh setup.sh）。只動 /volume1/homes/display-intel。
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
BASE=$(cd "$HERE/../../.." && pwd)
case "$BASE" in
  /volume1/homes/display-intel) ;;
  *) echo "❌ 這個 repo 要放在 /volume1/homes/display-intel/repo（現在在 $BASE/repo），沒有動任何東西"; exit 1 ;;
esac
DOCKER=$(command -v docker || true)
[ -z "$DOCKER" ] && [ -x /usr/local/bin/docker ] && DOCKER=/usr/local/bin/docker
[ -z "$DOCKER" ] && [ -x /var/packages/ContainerManager/target/usr/bin/docker ] && DOCKER=/var/packages/ContainerManager/target/usr/bin/docker
[ -z "$DOCKER" ] && { echo "❌ 找不到 docker，請先在套件中心裝 Container Manager"; exit 1; }
STATE="$BASE/web-state"
mkdir -p "$STATE"
chmod 700 "$STATE"
if [ ! -f "$STATE/.env" ]; then
  echo "設定網頁版的登入密碼（只有你知道，至少 10 個字；畫面不會顯示）"
  while :; do
    printf "密碼："; stty -echo; read -r P1; stty echo; echo
    printf "再輸入一次："; stty -echo; read -r P2; stty echo; echo
    [ "$P1" = "$P2" ] && [ ${#P1} -ge 10 ] && break
    echo "兩次不一樣或少於 10 個字，再來一次"
  done
  umask 077
  printf 'WEB_PASSWORD=%s\nWEB_SYNC_HOURS=2\n' "$P1" > "$STATE/.env"
  P1=""; P2=""
  chmod 600 "$STATE/.env"
  echo "✅ 密碼存在 $STATE/.env（權限 600）"
else
  echo "✅ 已有 $STATE/.env，沒改"
fi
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
