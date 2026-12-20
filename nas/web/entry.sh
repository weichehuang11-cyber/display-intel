#!/bin/sh
# 容器啟動：requirements.txt 和映像檔裡的不一樣（之後升級套件）時，裝到 /state/pydeps，不用重 build。
set -e
git config --global --add safe.directory /repo
export PYTHONPATH=/repo/src
want=$(sha256sum /repo/requirements.txt | cut -c1-64)
baked=$(sha256sum /opt/requirements.baked.txt | cut -c1-64)
if [ "$want" != "$baked" ]; then
  if [ "$(cat /state/pydeps/.hash 2>/dev/null)" != "$want" ]; then
    echo "requirements.txt 有變，安裝到 /state/pydeps"
    rm -rf /state/pydeps.new
    pip install --no-cache-dir --target /state/pydeps.new -r /repo/requirements.txt
    echo "$want" > /state/pydeps.new/.hash
    rm -rf /state/pydeps && mv /state/pydeps.new /state/pydeps
  fi
  export PYTHONPATH=/repo/src:/state/pydeps
fi
exec python -m display_intel web
