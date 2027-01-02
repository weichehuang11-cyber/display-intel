# 周報 NAS 網頁版：安裝與更新【未實測】

只有你看得到的周報網站：查找機型、歷期週報、分析、「沒看過的」、更正。放在 NAS，Tailscale **8447**，要密碼登入。
蒐集和週報照舊在 GitHub Actions 跑，**週報信照舊每週日 22:00 寄出**；NAS 只負責每 2 小時拉一次 repo、顯示網頁。

> 資安加強版（補丁 panel-radar-0010，包含 0009 的內容）：容器改用非 root 使用者（UID 10001）執行；`.env` 搬到 `web-secrets/`，不掛進容器；「送到 GitHub」改成開 Pull Request，不直接寫 `main`。
> 已經照舊版裝過的 NAS，更新後要再跑一次第 2 步的 `setup.sh`（會自動搬 `.env`、改擁有者、重新 build）。NAS 上全部步驟【未實測】。

每步標【在哪】：做什麼 → ✅ 成功的樣子 → ↩ 怎麼退回。NAS 指令都在 SSH 裡用管理員帳號跑，前面一律加 `sudo`，一框一行。

| 項目 | 值 |
|---|---|
| 資料夾 | `/volume1/homes/display-intel`：`repo/` 程式和資料、`web-state/` 已看紀錄、更正、登入紀錄 `sessions.json`、`web-secrets/` 密碼和權杖（`.env`）。檔案不掛進容器，但值會以環境變數提供給容器 |
| 容器使用者 | 非 root：`diweb`（UID/GID 10001），見 `nas/web/Dockerfile`、`nas/web/docker-compose.yml`。安裝前先確認 UID 10001 沒有被其他帳號使用（第 0 步） |
| 更新到 0010 | 從 0010 以前的版本（包括 0009）更新到 0010 後，須重跑 `setup.sh`（第 2 步） |
| 本機埠 | `127.0.0.1:8792`（不和 8080、18080、8088、8790、8765、8791 衝突） |
| Tailscale | https **8447**（新專案從 8447 起的分配） |
| 權杖 | 不需要（周報 repo 是公開的）。只有想用「送到 GitHub」才要一把只限 display-intel 的 fine-grained 權杖（`github_pat_` 開頭），開 Contents 讀寫和 Pull requests 讀寫（第 8 步，選用）。GitHub 把 repo 改名成 panel-radar 之後，權杖仍可用，畫面名稱會變成新名字 |
| 家人 | 不開放（周報只給你） |

## 0. 安裝前確認 UID 10001 沒被使用【NAS SSH】

容器裡的程式用 UID 10001 執行，`setup.sh` 會把 `repo/` 和 `web-state/` 的擁有者改成 10001。如果 NAS 上已經有別的帳號用 10001，那些檔案會變成那個帳號的。

```
sudo getent passwd 10001
```

- 如果 `getent` 不能用，改用：

```
sudo awk -F: '$3 == 10001 {print}' /etc/passwd
```

- ✅ 兩個指令都沒有印出任何一行：10001 沒被帳號使用，往下做第 1 步。
- ⚠️ 印出一行（有帳號名稱）：停下來回報，不要安裝。
- 另外確認沒有其他檔案屬於 10001：

```
sudo find /volume1 -xdev -uid 10001 -print
```

- ✅ 沒有印出任何一行。⚠️ 有列出檔案：停下來回報（如果是之前裝過的 display-intel，列出 `repo/`、`web-state/` 是正常的）。
- ↩ 不用退回（只是查看）。`getent`、`awk`、`find -uid` 在 DSM 上【未實測】。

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
`setup.sh` 會建立 `web-secrets/`（只有 root 能進），把 `.env` 放在裡面；如果舊版的 `.env` 在 `web-state/`，會自動搬過去。也會把 `repo/` 和 `web-state/` 的擁有者改成 10001，讓非 root 容器能寫入和 git 更新。

- ✅ 最後一行是 `✅ 網頁服務在 http://127.0.0.1:8792（版本：{"version": "1.0.0", "commit": ...}）`。
- ✅ 容器不是 root：`sudo docker exec display-intel-web id -u` 印出 `10001`；`sudo docker exec display-intel-web ls /state/.env` 印出找不到檔案。
- ✅ 安裝後確認 `web-secrets` 只有 root 能進：

```
sudo ls -ld /volume1/homes/display-intel/web-secrets /volume1/homes/display-intel/web-secrets/.env
```

- ✅ `web-secrets` 顯示 `drwx------`，擁有者 `root root`；`.env` 顯示 `-rw-------`，擁有者 `root root`。
- 如果有 Synology ACL（權限欄最後有 `+`），再用：

```
sudo synoacltool -get /volume1/homes/display-intel/web-secrets
```

- ✅ 沒有 ACL，或 ACL 沒有讓 root 以外的帳號讀寫。⚠️ 看到別的帳號有權限，或擁有者不是 root：停下來回報。`synoacltool` 在 DSM 上【未實測】。
- ⚠️ 「… 是符號連結，沒有動任何東西」：`setup.sh` 發現路徑是符號連結就停（`nas/web/setup.sh`）。停下來回報，不要自己刪。
- ↩ `cd /volume1/homes/display-intel/repo/nas/web && sudo docker compose down`；要連密碼一起刪再加 `sudo rm -rf /volume1/homes/display-intel/web-state /volume1/homes/display-intel/web-secrets`。
- ⚠️ 失敗時看紀錄：`sudo docker logs --tail 50 display-intel-web`。說「8792 已經被別的程式用了」就停下來，把它印的指令結果給 Claude。
- ⚠️ 「web-state/.env 和 web-secrets/.env 都存在」：停下來回報，不要自己刪。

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
- ⚠️ 登入時出現「來源不對」（403）才看這條，平常不用設：在 `web-secrets/.env` 加一行（選用）
  `WEB_ALLOWED_ORIGINS=https://nas.example.ts.net:8447`（換成你自己網址列上的 `https://…:8447`，可用逗號列多個，不可用 `*`）。
  只有在代理只轉 `Host: 127.0.0.1:8792`、沒有帶 `X-Forwarded-Host` 時才需要。
  `nas/web/docker-compose.yml` 用 `env_file` 讀整個 `.env`，改完重啟容器即可，其他設定不用動。

## 5. 設開機自己起來【DSM 網頁：控制台 → 任務排程表】（非 root）

新增 → 觸發的任務 → 使用者自訂的指令碼：

| 欄位 | 填 |
|---|---|
| 任務名稱 | 周報網頁版 開機 |
| 使用者 | 非 root 的專用帳號（不要選 root）。下拉選單裡沒有可用的非 root 帳號就停下來回報，不要改選 root |
| 事件 | 開機 |
| 指令 | 任務自己把輸出寫進紀錄檔，不開任務排程表的全域「儲存輸出結果」 |

- ✅ 明天 09:00 開機後，不做任何事，手機打開 8447 能登入。
- ↩ 任務排程表刪掉這個任務。
- 容器本身設了 `restart: unless-stopped`，這個任務是保險（記帳那邊開機後容器有沒有自己起來還沒確認）。
- ⚠️ 非 root 帳號能不能執行 `docker`，以及要用哪個專用帳號，【未實測／待決定】。詳細步驟以部署手冊 v2.3 步驟 14 為準。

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

## 8. 讓「送到 GitHub」能用（選用）：開 Pull Request，不直接寫 main

送出的更正會放上新分支 `corrections/web-<日期時間>-<亂數>`，再開一個 Pull Request（PR，合併請求）。**要你在 GitHub 看過內容、手動合併到 `main` 之後**，下次蒐集和週報才會用到。

1. 【GitHub 網頁】先保護 `main`：display-intel → Settings → Rules → Rulesets → New branch ruleset（或 Settings → Branches → Add branch protection rule）。目標 `main`，設定如下，儲存並啟用：
   - 勾「Require a pull request before merging」（一定要經過 PR）。
   - 勾「Require approvals」，審查人數至少 1。
   - 勾「Do not allow bypassing the above settings」（用 ruleset 時，bypass list 保持空白）。
   - 不勾「Allow force pushes」（不允許 force push）。
   - 不勾「Allow deletions」（不允許刪除 `main`）。
   - 只有上面這些都開啟時，分支保護才會擋住直接寫入 `main`。如果漏掉其中一項，或有人可以略過規則，有寫入權限的權杖或帳號仍可能直接改 `main`。分支保護也不能防止權杖被拿去開惡意 PR，所以合併前要看內容。【未實測：畫面名稱】
2. 【GitHub 網頁】Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token：
   Repository access 選 **Only select repositories → display-intel**；Repository permissions 開 **Contents: Read and write** 和 **Pull requests: Read and write**，其他不給；到期日一年。只接受 `github_pat_` 開頭的權杖。GitHub 把 repo 改名之後，改選新名稱 panel-radar。
3. 【NAS SSH】

```
cd /volume1/homes/display-intel/repo/nas/web && sudo sh set-token.sh
```

- ✅ 機型頁的「存並送到 GitHub（公開）」按鈕可以按；送出後網頁顯示「已開 PR #號碼」，GitHub 的 Pull requests 多一個從 `corrections/web-...` 來的 PR，`main` 沒有變。
- ↩ `sudo sh set-token.sh --remove`，GitHub 上也把權杖刪掉。
- ⚠️ 「找不到 …/web-secrets/.env」：還沒跑過新版 `setup.sh`，或 `.env` 還在舊位置 `web-state/`。先跑第 2 步的 `setup.sh`。新版 `set-token.sh` 不會改舊位置的 `web-state/.env`。
- ⚠️ 周報 repo 是公開的，送出去的數值和來源說明任何人都看得到（PR 也是公開的）。供應商或公司內部、還沒公開的資料，用「只存在 NAS」。
- ⚠️ 以前設定的 classic 權杖（`ghp_` 開頭）會被 `set-token.sh` 拒絕；程式看到不是 `github_pat_` 開頭的權杖也不會送出。

## 更新（之後每次）

- 自動：每 2 小時從 GitHub 拉一次程式和資料；NAS 開機也會先拉一次。
- 一鍵：網頁版最下面「狀態與更新」→「立即更新」，或 NAS 維運頁按「更新」。
- 手動：`sudo docker exec display-intel-web python -m panel_radar web-update`。
- `nas/web/Dockerfile` 改了要重 build（套件更新不用）：`cd /volume1/homes/display-intel/repo/nas/web && sudo docker compose up -d --build`。
- 從 0010 以前的版本（包括 0009）更新到 0010 後：`git` 拉到新版後，須重跑第 2 步 `setup.sh`（搬 `.env`、改擁有者、重 build）。

## 退回上一版

1. 【GitHub 網頁】對造成問題的 PR 按 Revert，合併後在網頁版按「立即更新」。
2. 等不及時【NAS SSH】，先停掉：`cd /volume1/homes/display-intel/repo/nas/web && sudo docker compose stop`。
3. 網頁版不改 GitHub 的資料庫；已看紀錄和只存在 NAS 的更正在 `web-state/`，刪掉 repo 重抓也不會不見。
4. 退回資安加強版以前的版本時，舊版 compose 會從 `web-state/.env` 讀設定：先 `sudo cp -p /volume1/homes/display-intel/web-secrets/.env /volume1/homes/display-intel/web-state/.env`，再 `sudo chown -R root:root /volume1/homes/display-intel/repo /volume1/homes/display-intel/web-state`，然後重 build。【未實測】

## 備份

- 要備份：`/volume1/homes/display-intel/web-state` 裡的已看紀錄（`seen.json`）和只存在 NAS 的更正（`corrections/`）。
- **不要備份**：`web-state/sessions.json`（登入紀錄）和整個 `web-secrets/`（`.env`：登入密碼和 GitHub 權杖）。
- 【NAS・DSM 網頁】Hyper Backup → 選備份任務 → 編輯 → 在資料夾清單取消勾選 `display-intel/web-secrets`；檔案篩選（如果有）排除 `sessions.json`。Hyper Backup 能不能排除單一檔案、畫面名稱【未實測】。不能排除單一檔案時，`sessions.json` 會一起備份：它只存登入代碼的 SHA-256 雜湊，拿到也無法直接登入（推論），但所有異地備份都必須加密。
- 密碼忘了可以重設，權杖可以重建，所以不備份 `web-secrets/` 不會失去資料。

## 7.（選用）外網也能開：Tailscale Funnel【NAS 的 SSH】

沒裝 Tailscale 的電腦也要能開時才做。網頁版 1.1.1 起，從 Funnel 進來的連線：密碼要 16 字以上才能登入、登入只維持 7 天、不能「送到 GitHub」；連錯鎖定以來源分開算，別人亂試不會把你在家裡（Tailscale）也鎖住；所有外網合計 10 分鐘連錯 30 次會暫停外網登入 10 分鐘。

1. 密碼改成 16 字以上：編輯 `web-secrets/.env` 的 `WEB_PASSWORD=`，存檔後
   `cd /volume1/homes/display-intel/repo/nas/web && sudo docker compose up -d`（`docker restart` 不會重讀 .env）。
   - ✅ 用 Tailscale 網址以新密碼登入成功。
2. 開 Funnel（只能用 443、8443、10000，443 給投資、8443 留給小手畫畫，所以用 10000）：
   `sudo tailscale funnel --bg --https=10000 http://127.0.0.1:8792`
   - 第一次會印出一個 Tailscale 網址，要你在管理頁允許這台用 Funnel，照著按允許再跑一次。
   - ✅ `sudo tailscale funnel status` 看到 `https://<你的 NAS>.ts.net:10000 (Funnel on)`。
   - ✅ 手機關掉 Tailscale、用 5G 打開 `https://<你的 NAS>.ts.net:10000`，登入後「狀態與更新」頁寫「外網（Tailscale Funnel）」。
3. ↩ 關掉外網：`sudo tailscale funnel --https=10000 off`（Tailscale 的 8447 不受影響）。
- ⚠️ 網址（xxx.ts.net:10000）會出現在公開的憑證紀錄，等於別人找得到；安全靠的是密碼，所以第 1 步不能省。

## 一次搬家（GitHub 把 repo 改名成 panel-radar 之後再做）

這一段**現在先不要做**。等下面兩件事都完成再做：

1. 這個改名的 Pull Request 已經合併到 `main`。
2. GitHub 上的 repo 已經從 `display-intel` 改名成 `panel-radar`（舊網址會自動轉到新網址）。

做完之後，NAS 資料夾會從 `display-intel` 改成 `panel-radar`。容器名稱暫時仍叫 `display-intel-web`，Tailscale 埠號仍是 **8447**，不必改。

每一步都在 NAS 的 SSH 裡做。指令前面都有 `sudo`。一框只貼一行，按 Enter，看到成功再做下一步。

### 搬家 1. 先確認網站現在打得開

用手機或電腦打開 `https://<你的 NAS>.ts.net:8447`，要能登入。打不開就停下來，先不要搬家。

### 搬家 2. 停掉網頁【NAS SSH】

```
cd /volume1/homes/display-intel/repo/nas/web && sudo docker compose stop
```

- ✅ 沒有出現錯誤。網站暫時打不開，這是正常的。

### 搬家 3. 改資料夾名稱【NAS SSH】

```
sudo mv /volume1/homes/display-intel /volume1/homes/panel-radar
```

- ✅ `sudo ls /volume1/homes/panel-radar` 看得到 `repo`、`web-state`、`web-secrets`。
- ⚠️ 如果說 `panel-radar` 已經存在：停下來回報，不要自己刪。

### 搬家 4. 讓程式改去新的 GitHub 網址【NAS SSH】

舊網址雖然會自動轉過去，還是改成新網址比較穩。

```
sudo git -C /volume1/homes/panel-radar/repo remote set-url origin https://github.com/weichehuang11-cyber/panel-radar.git
```

```
sudo git -C /volume1/homes/panel-radar/repo remote -v
```

- ✅ 兩行都看得到 `https://github.com/weichehuang11-cyber/panel-radar.git`。

### 搬家 5. 把檔案擁有者改回容器用的帳號【NAS SSH】

容器用編號 10001 的帳號讀寫這些檔案。改完資料夾名稱後要再做一次。

```
sudo chown -R 10001:10001 /volume1/homes/panel-radar/repo /volume1/homes/panel-radar/web-state
```

```
sudo chown -R root:root /volume1/homes/panel-radar/web-secrets
```

```
sudo chmod 700 /volume1/homes/panel-radar/web-secrets /volume1/homes/panel-radar/web-state
```

```
sudo chmod 600 /volume1/homes/panel-radar/web-secrets/.env
```

- ✅ `sudo ls -ld /volume1/homes/panel-radar/repo /volume1/homes/panel-radar/web-state` 的擁有者是 `10001`。
- ✅ `sudo ls -ld /volume1/homes/panel-radar/web-secrets` 顯示 `drwx------`，擁有者 `root root`。

### 搬家 6. 重新啟動並必要時重做映像【NAS SSH】

```
cd /volume1/homes/panel-radar/repo/nas/web && sudo docker compose up -d --build
```

第一次可能要幾分鐘。

```
sudo docker exec display-intel-web id -u
```

- ✅ 印出 `10001`。
- ✅ 瀏覽器重新打開 `https://<你的 NAS>.ts.net:8447`，能登入。
- ⚠️ 起不來：`sudo docker logs --tail 50 display-intel-web`，把畫面給 Claude。

開機任務如果寫了舊路徑，到 DSM「控制台 → 任務排程表」把 `display-intel` 改成 `panel-radar`。

### 搬家 7. 改 Hyper Backup 的來源【NAS・DSM 網頁】

1. 打開 **Hyper Backup**。
2. 選原本備份周報的那個任務 → **編輯**。
3. 資料夾清單裡，取消勾選舊的 `display-intel`（或 `homes/display-intel`）。
4. 改勾新的 `panel-radar`（或 `homes/panel-radar`）。
5. 仍然**不要**備份 `web-secrets`。若可以排除單一檔案，繼續排除 `sessions.json`。
6. 儲存。

- ✅ 下次備份的來源是 `panel-radar`，不是 `display-intel`。

### 搬家 8. 告訴 nas-logs／維運頁【NAS SSH】

維運頁目前盯的是：

- 服務名稱：`display-intel-web`（這次搬家**先不要改**容器名稱）
- 資料夾：`/volume1/homes/display-intel`（搬家後要改成 `/volume1/homes/panel-radar`）
- Tailscale 埠：`8447`（不必改）

不要用 `remove-service` 再 `add-service`。拿掉再加回去會從範本重填，資料夾會變回舊路徑。

請直接改維運頁的設定檔。檔案是：

`/volume1/homes/nas-ops/config.json`

要改的欄位是服務代號 `display-intel-web` 底下的 `folder`：從 `/volume1/homes/display-intel` 改成 `/volume1/homes/panel-radar`。服務代號、容器名稱、8447 都不要改。

先看現在寫什麼：

```
sudo python3 /volume1/homes/nas-ops/nasops.py check
```

```
sudo grep -n '"folder"' /volume1/homes/nas-ops/config.json
```

- ✅ 清單裡有一行是 `"/volume1/homes/display-intel"`。若已經是 `panel-radar`，這一步不用做。
- ⚠️ 找不到這個檔：停下來回報，不要自己新建。

改這一個欄位（舊檔會自動留一份 `config.json.bak`）：

```
sudo python3 /volume1/homes/nas-ops/nasops.py set services.display-intel-web.folder /volume1/homes/panel-radar
```

- ✅ 畫面出現類似 `✅ set：... → "/volume1/homes/panel-radar"`。
- ↩ 若改錯：`sudo python3 /volume1/homes/nas-ops/nasops.py set services.display-intel-web.folder /volume1/homes/display-intel`

再確認一次：

```
sudo grep -n '"folder"' /volume1/homes/nas-ops/config.json
```

- ✅ 周報那一列變成 `"/volume1/homes/panel-radar"`。其他服務的 folder 沒變。
- ✅ 等幾秒後打開維運頁，「服務」裡周報網頁版是綠燈；「專案資料夾」看的是 `/volume1/homes/panel-radar`。

### 搬家 9. 最後看一次

- 手機打開 8447 能登入。
- `sudo ls /volume1/homes/display-intel` 應該說找不到（已經改名）。
- GitHub 權杖若寫死舊 repo 名稱，到 GitHub 把 fine-grained 權杖的 repository 改成 `panel-radar`。
