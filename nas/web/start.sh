#!/bin/sh
# DSM「開機」觸發的任務用：確保網頁服務在跑。開機任務請用非 root 的專用帳號（見 docs/NAS網頁版安裝.md 第 5 步）；該帳號要能執行 docker，否則這個腳本會失敗。容器本身是 restart: unless-stopped，這是保險。
cd "$(dirname "$0")" || exit 1
DOCKER=$(command -v docker || true)
[ -z "$DOCKER" ] && [ -x /usr/local/bin/docker ] && DOCKER=/usr/local/bin/docker
[ -z "$DOCKER" ] && [ -x /var/packages/ContainerManager/target/usr/bin/docker ] && DOCKER=/var/packages/ContainerManager/target/usr/bin/docker
i=0
while ! "$DOCKER" info >/dev/null 2>&1; do  # 開機時 Container Manager 可能還沒好
  i=$((i + 1)); [ $i -gt 60 ] && exit 1; sleep 10
done
exec "$DOCKER" compose up -d
