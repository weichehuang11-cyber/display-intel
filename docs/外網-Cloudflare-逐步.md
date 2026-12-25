# 周報網頁版：外網改走 Cloudflare（零經驗逐步）

給沒用過 Cloudflare 的人。每一步有【在哪】、要做什麼、✅ 怎麼確認、↩ 怎麼退回。
這份是程式 repo 裡的版本；雲端硬碟「01-部署手冊」的正式手冊由 Grok 編輯。

為什麼換：Tailscale Funnel 的網址會出現在公開憑證紀錄，任何人都能打開登入頁。Cloudflare Access 會先在 Cloudflare 那邊
要你收 email 驗證碼，通過的人才看得到登入頁；網頁自己的 16 字密碼照樣要輸入，等於兩道門。
**不需要、也不要在路由器開任何埠**：cloudflared 是從 NAS 主動連出去。

## 費用（2026-12-25 查 Cloudflare 官方頁面）

- Cloudflare Zero Trust Free：每月 $0，50 人以內，包含 Zero Trust Network Access（Access）。
  出處：https://www.cloudflare.com/plans/sase-zero-trust.md 。這頁沒有寫出 Tunnel 的名字，只寫「Application Connector Software」包含在內，所以「Tunnel 免費」這點**待確認**。
- 網域：要有一個自己的網域。Cloudflare Registrar 照註冊局成本賣，.com 註冊和續約都是每年 US$11.17。
  出處：https://pricing.registrar.cloudflare.com/ 。價格註冊局會調，買之前看畫面上的數字。
- 如果任何畫面要你選付費方案或輸入信用卡，先停下來，不要按，回頭問 Claude。

## 1. 註冊 Cloudflare、買網域【Cloudflare 網頁 dash.cloudflare.com】

1. 用你的 email 註冊 Cloudflare 帳號，開兩步驟驗證。
2. 買一個網域（例如 `你的名字-intel.com`）。買網域是付費動作，價格以畫面為準。
- ✅ 網域出現在 Cloudflare 的網域清單，狀態是有效。
- ↩ 網域可以不續約；已付的費用不會退。

## 2. 開 Zero Trust、選 Free【Cloudflare 網頁】

1. 左邊選單進 **Zero Trust**，第一次會要你取一個團隊名稱（team name），記下來，之後會用到 `團隊名稱.cloudflareaccess.com`。
2. 方案選 **Free**。
- ✅ Zero Trust 首頁看得到你的團隊名稱。

## 3. 開 email 驗證碼登入【Cloudflare 網頁：Zero Trust → Integrations → Identity providers】

1. **Add new identity provider** → **One-time PIN**。
- ✅ 清單裡有 One-time PIN。

## 4. 建 Tunnel，拿到權杖【Cloudflare 網頁：Networking → Tunnels】

1. **Create Tunnel**，名稱填 `display-intel`，再按 **Create Tunnel**。
2. **Setup Environment** 選 **Docker**。畫面會給一行 `docker run ... --token 一長串` 的指令：**不要執行它**，只複製 `--token` 後面那一長串（就是權杖）。
3. 先不要按 Continue，進下一步。
- ⚠️ 權杖等於這條通道的鑰匙，拿到的人就能冒用。不要貼到聊天、email、截圖、雲端硬碟。

## 5. 把權杖放進 NAS【NAS 的 SSH】

1. 建檔（用 nano 貼上，不要用 echo，避免權杖留在指令紀錄）：
   `sudo nano /volume1/homes/display-intel/web-secrets/cloudflared.env`
   內容只有一行：`TUNNEL_TOKEN=剛剛複製的那一長串`，存檔離開（Ctrl+O、Enter、Ctrl+X）。
2. `sudo chmod 600 /volume1/homes/display-intel/web-secrets/cloudflared.env`
- ✅ `sudo ls -l /volume1/homes/display-intel/web-secrets/` 看到 `cloudflared.env`，權限 `-rw-------`。
- ↩ `sudo rm /volume1/homes/display-intel/web-secrets/cloudflared.env`（只在 display-intel 專案資料夾裡）。

## 6. 啟動 cloudflared【NAS 的 SSH】

1. 先拉新版程式（網頁版「狀態與更新」→ 立即更新，或照安裝文件的更新步驟）。
2. `cd /volume1/homes/display-intel/repo/nas/web`
3. `sudo docker compose -f docker-compose.yml -f docker-compose.cloudflare.yml up -d`
- ✅ `sudo docker logs --tail 20 display-intel-cloudflared` 看到 `Registered tunnel connection`。
- ✅ Cloudflare 網頁的 Tunnels 清單，`display-intel` 顯示 Healthy；這時回到第 4 步的畫面按 **Continue**。
- ↩ `sudo docker compose -f docker-compose.yml -f docker-compose.cloudflare.yml rm -sf cloudflared`，再 `sudo docker compose up -d`（回到只有 Tailscale）。

## 7. 設網址【Cloudflare 網頁：Networking → Tunnels → display-intel → Routes】

1. **Add route** → **Published application**。
2. **Hostname**：子網域填 `intel`，網域選第 1 步買的。
3. **Service URL**：`http://web:8792`（`web` 是 NAS 上網頁容器在 docker 裡的名字）。
4. **Add route**。
- 先不要用手機打開，第 8 步加了 Access 才安全。

## 8. 加 Cloudflare Access（先驗 email 才看得到）【Cloudflare 網頁：Zero Trust → Access controls → Applications】

1. **Add an application** → **Self-hosted**（選單名稱可能略有不同，以畫面為準，**待確認**）。
2. 網域填第 7 步的 `intel.你的網域`。
3. 新增一條 **Allow** 規則：**Emails** 填你自己的 email（只放你一個人：周報只給你看）。
4. 登入方式勾 One-time PIN，存檔。
5. 打開這個 application 的編輯頁，在 **Additional settings** 找到 **Application Audience (AUD) Tag**，複製下來。
- ✅ Applications 清單出現這個網址。

## 9. 讓網頁版也檢查 Access【NAS 的 SSH】

1. `sudo nano /volume1/homes/display-intel/web-secrets/.env`，加三行（已有 `WEB_ALLOWED_ORIGINS` 就在原本那行後面用逗號接上）：
   - `WEB_CF_ACCESS_TEAM=團隊名稱.cloudflareaccess.com`
   - `WEB_CF_ACCESS_AUD=第 8 步複製的 AUD`
   - `WEB_ALLOWED_ORIGINS=https://原本的Tailscale網址:8447,https://intel.你的網域`
2. 確認 `WEB_PASSWORD` 是 16 字以上（外網一律要求）。
3. `cd /volume1/homes/display-intel/repo/nas/web && sudo docker compose -f docker-compose.yml -f docker-compose.cloudflare.yml up -d`（`docker restart` 不會重讀 .env）。
- ✅ 手機關 Tailscale、用 5G 打開 `https://intel.你的網域`：先出現 Cloudflare 要你輸入 email、收驗證碼；通過後才是網頁版登入頁。
- ✅ 登入後「狀態與更新」頁寫「外網（Cloudflare）」和「Cloudflare Access 已驗證」。
- ✅ 用別的 email 試，Cloudflare 那一關就進不去。
- ↩ 把這三行刪掉再 `up -d`：網頁版就不檢查 Access（Cloudflare 那一關還在）。

## 10. 關掉 Tailscale Funnel（換成 Cloudflare 之後）【NAS 的 SSH】

1. `sudo tailscale funnel --https=10000 off`
- ✅ `sudo tailscale funnel status` 沒有 10000。家裡用的 Tailscale 8447 不受影響。

## 完全退回

1. 第 6 步的 ↩（停掉 cloudflared）、第 9 步的 ↩（刪三行）。
2. Cloudflare 網頁：Tunnels 刪掉 `display-intel`、Applications 刪掉這個 application。
3. 刪掉 `web-secrets/cloudflared.env`。
4. 權杖如果外流：Tunnels → display-intel 重新產生權杖，照第 5、6 步換掉。

## 程式怎麼判斷（給覆核）

- 帶 `CF-Connecting-IP`、`Cf-Ray`、`Cf-Access-Jwt-Assertion` 任何一個的請求，一律當外網：16 字密碼、登入 7 天、不能送到 GitHub。標頭只能讓規則變嚴。
- `WEB_EXTERNAL_PROXY=cloudflare`（docker-compose.cloudflare.yml 會設）時，才用 `CF-Connecting-IP` 當來源 IP；從 cloudflared 容器（172.31.250.2）來的請求，就算標頭被拿掉也當外網。
- 有設 `WEB_CF_ACCESS_TEAM`＋`WEB_CF_ACCESS_AUD` 時，外網（Cloudflare）請求要帶有效的 Access JWT（RS256 驗章、aud、iss、exp），抓不到 Cloudflare 金鑰時一律擋。
