#!/bin/sh
# 容器啟動：套件照 requirements.txt 裝在 /state/pydeps（第一次約 1 分鐘；之後 requirements 有變才重裝）。
# DI-061（12-28）：
#   - 連續 3 次沒啟動成功（程式一載入就出錯），退回上一版（git_sync 每次更新前把舊版記在 refs/keep/previous），
#     壞的那版記在 /state/bad-commit，之後同步會跳過它，等 GitHub 上有新的 commit 才再更新；
#   - 套件裝不起來（PyPI 暫時連不上、requirements 寫錯）時，有上次裝好的就先用舊的啟動，不讓容器一直重開。
# 全部包在 main 函式裡：shell 先讀完整個函式才執行，中途 git reset 改到這個檔案也不會讀到一半。
main() {
  set -e
  R=${DI_REPO_DIR:-/repo}
  S=${DI_STATE_DIR:-/state}
  git config --global --add safe.directory "$R"
  fails=$(cat "$S/boot-fails" 2>/dev/null || echo 0)
  case "$fails" in ''|*[!0-9]*) fails=0 ;; esac
  fails=$((fails + 1))
  echo "$fails" > "$S/boot-fails"
  if [ "$fails" -ge 3 ]; then
    # DI-083（12-29）：優先退到「確定能跑」的版本 refs/keep/good（serve 成功並健康 60 秒才記），
    # 沒有才退到上一版 refs/keep/previous；壞版記在 refs/keep/bad，物件不會被 gc 清掉，之後拿來比對「只多了資料」
    good=$(git -C "$R" rev-parse -q --verify refs/keep/good 2>/dev/null || true)
    prev=$(git -C "$R" rev-parse -q --verify refs/keep/previous 2>/dev/null || true)
    cur=$(git -C "$R" rev-parse -q --verify HEAD 2>/dev/null || true)
    what="上一版"
    if [ -n "$good" ] && [ "$good" != "$cur" ]; then prev=$good; what="上一版（最近確定能跑的那版）"; fi
    if [ -n "$prev" ] && [ -n "$cur" ] && [ "$prev" != "$cur" ]; then
      echo "⚠ 連續 $((fails - 1)) 次沒有啟動成功：退回$what $(echo "$prev" | cut -c1-7)，這版 $(echo "$cur" | cut -c1-7) 先不用"
      echo "$cur" > "$S/bad-commit"
      git -C "$R" update-ref refs/keep/bad "$cur" || true
      git -C "$R" reset -q --hard "$prev"
      printf '{"at": "%s", "bad": "%s", "to": "%s"}\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$cur" "$prev" > "$S/rollback.json"
      echo 0 > "$S/boot-fails"
    fi
  fi
  want=$(sha256sum "$R/requirements.txt" | cut -c1-64)
  if [ "$(cat "$S/pydeps/.hash" 2>/dev/null)" = "$want" ]; then
    rm -f "$S/pydeps-error"  # 退版後套件和這版的 requirements 對得上，之前「沒裝成」的提醒不再適用
  else
    echo "安裝 Python 套件到 $S/pydeps"
    rm -rf "$S/pydeps.new"
    if pip install --no-cache-dir --disable-pip-version-check -q --target "$S/pydeps.new" -r "$R/requirements.txt"; then
      echo "$want" > "$S/pydeps.new/.hash"
      rm -rf "$S/pydeps" && mv "$S/pydeps.new" "$S/pydeps"
      rm -f "$S/pydeps-error"
    elif [ -d "$S/pydeps" ]; then
      echo "⚠ 套件安裝失敗，先用上次裝好的套件啟動（下次重開會再試）"
      rm -rf "$S/pydeps.new"
      date -u +%Y-%m-%dT%H:%M:%SZ > "$S/pydeps-error"
    else
      echo "❌ 套件安裝失敗，而且沒有上次裝好的可以用"
      exit 1
    fi
  fi
  export PYTHONPATH="$R/src:$S/pydeps"
  # 改名過渡期：這支腳本已讀進記憶體後若自動退回改名前的 commit，舊版只有 display_intel。
  # 有 panel_radar 就用新名稱，沒有就用舊名稱（新版的 display_intel 是轉接）。
  if [ -f "$R/src/panel_radar/__main__.py" ]; then
    exec python -m panel_radar web
  else
    exec python -m display_intel web
  fi
}
main "$@"
exit
