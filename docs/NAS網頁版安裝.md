# 周報 NAS 網頁版：安裝與更新【未實測】

只有你看得到的周報網站：查找機型、歷期週報、分析、「沒看過的」、更正。放在 NAS，Tailscale **8447**，要密碼登入。
蒐集和週報照舊在 GitHub Actions 跑，**週報信照舊每週日 22:00 寄出**；NAS 只負責每 2 小時拉一次 repo、顯示網頁。

每步標【在哪】：做什麼 → ✅ 成功的樣子 → ↩ 怎麼退回。NAS 指令都在 SSH 裡用管理員帳號跑，前面一律加 `sudo`，一框一行。

| 項目 | 值 |
|---|---|
| 資料夾 | `/volume1/homes/display-intel`（`repo/` 程式和資料、`web-state/` 已看紀錄、更正、密碼） |
| 本機埠 | `127.0.0.1:8792`（不和 8080、18080、8088、8790、8765、8791 衝突） |
| Tailscale | https **8447**（新專案從 8447 起的分配） |
| 權杖 | 不需要（周報 repo 是公開的）。只有想用「送到 GitHub」才要一把只限 display-intel、Contents 讀寫的權杖（第 8 步，選用） |
| 家人 | 不開放（周報只給你） |

## 1. 下載程式【NAS SSH】

```
sudo mkdir -p /volume1/homes/display-intel
```
```
sudo git clone --depth 1 https://github.com/weichehuang11-cyber/display-intel.git /volume1/homes/display-intel/repo
```

- ✅ `sudo ls /volume1/homes/display-intel/repo/nas/web` 看得到 `setup.sh`、`docker-compose.yml`。`--depth 1` 只抓最新一版，不抓 16MB 資料庫的全部歷史。
- ↩ `sudo rm -rf /volume1/homes/display-intel`（還沒放任何資料）。

## 2. 安裝並設定密碼【NAS SSH】

```
cd /volume1/homes/display-intel/repo/nas/web && sudo sh setup.sh
```

會請你輸入兩次登入密碼（至少 10 個字，畫面不顯示），然後建映像檔、啟動容器、裝 Python 套件，第一次約 3～5 分鐘。

- ✅ 最後一行是 `✅ 網頁服務在 http://127.0.0.1:8792（版本：{"version": "1.0.0", "commit": ...}）`。
- ↩ `cd /volume1/homes/display-intel/repo/nas/web && sudo docker compose down`；要連密碼一起刪再加 `sudo rm -rf /volume1/homes/display-intel/web-state`。
- ⚠️ 失敗時看紀錄：`sudo docker logs --tail 50 display-intel-web`。說「8792 已經被別的程式用了」就停下來，把它印的指令結果給 Claude。

## 3. 開 Tailscale 8447【NAS SSH】

先確認 8447 沒人用：

```
sudo tailscale serve status
```

- 清單裡沒有 `:8447` 才往下。有的話停下來問 Claude。

```
sudo tailscale serve --bg --https=8447 http://127.0.0.1:8792
```

- ✅ 再跑一次 `sudo tailscale serve status`，看到 `https://<你的 NAS>.ts.net:8447` → `http://127.0.0.1:8792`。
- ↩ `sudo tailscale serve --https=8447 off`。
- ⚠️ 不要用 `tailscale funnel`（那會公開到網路上）。

## 4. 手機和電腦打開【你的手機或電腦，連著 Tailscale】

打開 `https://<你的 NAS>.ts.net:8447`，用第 2 步的密碼登入。

- ✅ 首頁有「沒看過的」「機型」「期週報」四個數字，上方選單有查找、歷期週報、分析、沒看過的、更正。
- 加到主畫面：iPhone Safari 分享 → 加入主畫面。
- ↩ 不用退回，關掉分頁就好。

## 5. 設開機自己起來【DSM 網頁：控制台 → 任務排程表】

新增 → 觸發的任務 → 使用者自訂的指令碼：

| 欄位 | 填 |
|---|---|
| 任務名稱 | 周報網頁版 開機 |
| 使用者 | root |
| 事件 | 開機 |
| 指令 | `sh /volume1/homes/display-intel/repo/nas/web/start.sh` |

- ✅ 明天 09:00 開機後，不做任何事，手機打開 8447 能登入。
- ↩ 任務排程表刪掉這個任務。
- 容器本身設了 `restart: unless-stopped`，這個任務是保險（記帳那邊開機後容器有沒有自己起來還沒確認）。

## 6. 接進 NAS 維運頁【NAS SSH】（nas-ops 1.3.0 起）

先照 nas-logs 的說明把維運頁更新到 1.3.0（維運頁按「更新」或 `sudo git -C /volume1/homes/nas-ops pull --ff-only`），然後：

```
sudo python3 /volume1/homes/nas-ops/nasops.py add-service display-intel-web
```

- ✅ 維運頁「服務」多一列「周報網頁版」，綠燈；「部署版本 vs GitHub」顯示「跟 GitHub main 一樣」；Tailscale 分享埠多一列 8447。
- ↩ `sudo python3 /volume1/homes/nas-ops/nasops.py remove-service display-intel-web`。

## 7. 週報信放網頁版連結（選用）【GitHub 網頁：display-intel → Settings → Secrets and variables → Actions】

New repository secret：名稱 `WEB_URL`，值 `https://<你的 NAS>.ts.net:8447`。

- ✅ 下週日的週報信頂端多一行「網頁版：打開 NAS 網頁版」。網址放在 Secret，不會出現在公開的 repo。
- ↩ 刪掉這個 Secret，信就不顯示。

## 8. 讓「送到 GitHub」能用（選用）

1. 【GitHub 網頁】Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token：
   Repository access 選 **Only select repositories → display-intel**；Repository permissions 只開 **Contents: Read and write**；到期日一年。
2. 【NAS SSH】

```
cd /volume1/homes/display-intel/repo/nas/web && sudo sh set-token.sh
```

- ✅ 機型頁的「存並送到 GitHub（公開）」按鈕可以按；送出後 GitHub 的 corrections 資料夾多一個 `web-日期.csv`。
- ↩ `sudo sh set-token.sh --remove`，GitHub 上也把權杖刪掉。
- ⚠️ 周報 repo 是公開的，送出去的數值和來源說明任何人都看得到。供應商或公司內部、還沒公開的資料，用「只存在 NAS」。

## 更新（之後每次）

- 自動：每 2 小時從 GitHub 拉一次程式和資料；NAS 開機也會先拉一次。
- 一鍵：網頁版最下面「狀態與更新」→「立即更新」，或 NAS 維運頁按「更新」。
- 手動：`sudo docker exec display-intel-web python -m display_intel web-update`。
- 只有 `nas/web/Dockerfile` 改了才需要重 build（套件更新不用）：`cd /volume1/homes/display-intel/repo/nas/web && sudo docker compose up -d --build`。

## 退回上一版

1. 【GitHub 網頁】對造成問題的 PR 按 Revert，合併後在網頁版按「立即更新」。
2. 等不及時【NAS SSH】，先停掉：`cd /volume1/homes/display-intel/repo/nas/web && sudo docker compose stop`。
3. 網頁版不改 GitHub 的資料庫；已看紀錄和只存在 NAS 的更正在 `web-state/`，刪掉 repo 重抓也不會不見。

## 備份

`/volume1/homes/display-intel/web-state` 有你的已看紀錄和只存在 NAS 的更正，跟其他專案一起放進 Hyper Backup（異地備份目的地還沒選，見 NAS 維運待修 NO-00x）。
