#!/bin/sh
# 把這次工作改過的資料庫（data/intel.sqlite）和 corrections/ 存回 GitHub 的 main。collect.yml、report.yml 共用。
# 用法：sh .github/scripts/save-db.sh "<commit 訊息>" "<推不上去時的說明>"
#
# DI-078（12-28）：推不上去就重新拉、重試 3 次；還是不行就紅燈並說明（不再用 || true 吞掉）。
# DI-085（12-29）：工作開始之後，GitHub 上的資料庫如果已經被別的工作換掉（排隊或重跑的工作從舊版本開始），
#   就紅燈、不覆蓋——以前 rebase -X theirs 會用這次（舊資料算出來的）資料庫靜默蓋掉較新的那份。
msg=$1
fail_msg=$2
git config user.name "display-intel-bot"
git config user.email "display-intel-bot@users.noreply.github.com"
start=$(git rev-parse HEAD)
base_db=$(git rev-parse -q --verify "$start:data/intel.sqlite" 2>/dev/null || echo none)
git add data/intel.sqlite 2>/dev/null || exit 0
[ -d corrections ] && git add corrections
git diff --cached --quiet && exit 0
git commit -q -m "$msg"
for i in 1 2 3; do
  if git fetch -q origin main; then
    remote_db=$(git rev-parse -q --verify "FETCH_HEAD:data/intel.sqlite" 2>/dev/null || echo none)
    if [ "$remote_db" != "$base_db" ]; then
      echo "::error::這次工作開始之後，GitHub 上的資料庫已經被別的工作更新過（這次是從舊版本開始跑的）。為了不蓋掉較新的資料，這次的資料庫沒有存回去；下一次排程會從最新的資料庫重跑。"
      exit 1
    fi
    if git rebase -q -X theirs FETCH_HEAD && git push -q origin HEAD:main; then exit 0; fi  # 資料庫已在上面檢查過，-X theirs 只影響 corrections/
    git rebase --abort 2>/dev/null || true
  fi
  sleep $((i * ${SAVE_DB_SLEEP:-15}))
done
echo "::error::$fail_msg"
exit 1
