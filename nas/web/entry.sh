#!/bin/sh
# 容器啟動：套件照 requirements.txt 裝在 /state/pydeps（第一次約 1 分鐘；之後 requirements 有變才重裝）。
set -e
git config --global --add safe.directory /repo
want=$(sha256sum /repo/requirements.txt | cut -c1-64)
if [ "$(cat /state/pydeps/.hash 2>/dev/null)" != "$want" ]; then
  echo "安裝 Python 套件到 /state/pydeps"
  rm -rf /state/pydeps.new
  pip install --no-cache-dir --disable-pip-version-check -q --target /state/pydeps.new -r /repo/requirements.txt
  echo "$want" > /state/pydeps.new/.hash
  rm -rf /state/pydeps && mv /state/pydeps.new /state/pydeps
fi
export PYTHONPATH=/repo/src:/state/pydeps
exec python -m display_intel web
