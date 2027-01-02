# CLAUDE.md

給接手這個專案的 Claude Code（或工程師）的說明。

## 專案目的

定期自動蒐集全球 Notebook／Laptop／AIO 顯示螢幕規格（LCD、OLED）、平台廠顯示技術、面板廠技術能力與世代線並寄出報告。目前為**週報**：每週日台灣時間 22:00 寄出（`config.yaml` 的 `schedule.cadence` 可切換 weekly / daily）。主要用途：市場情報與技術規格收集。

使用者沒有程式背景：**所有說明、log、報告、錯誤訊息都用繁體中文**；設定集中在 `config.yaml`，讓非工程人員能在 GitHub 網頁上修改。

## 架構

```
collect.py  蒐集：RSS、Google 新聞 RSS（多語系）、Tavily（選用）→ 關鍵字初篩 → 補抓全文
verify.py   去重（網址＋標題相似度）→ AI 萃取後合併到資料庫、可信度、傳聞追蹤
extract.py  萃取：多篇文章一批送 AI，輸出 JSON；回來後逐字比對原文依據
derive.py   衍生規格（PPI、長寬比、像素密度）、合理性檢查、原文依據檢查
llm.py      AI 介面：gemini（預設免費）/ anthropic，內建節流與額度保護；429 額度用完時依 fallbacks 換模型（記在 stats.llm_switched）；GitHub Models 已於 2026-07-30 停止服務
db.py       SQLite（data/panel-radar.sqlite，由 GitHub Actions commit 回 repo；舊檔 data/intel.sqlite 啟動時會自動接手）
report.py   未報告事件 → HTML Email（templates/report.html.j2：依尺寸分段比較表＋關注機型比較表在前，詳細卡片在附錄）＋ Excel（第一頁「比較表」：COMPARE_COLUMNS 分群表頭、同段最佳值標綠）
analytics.py 規格完整度（13 項重點欄位，含觸控）、價格帶（configure_price、price_spec_matrix、季度趨勢「價格帶」；幣別判斷與合理性在 derive.clean_price）、關鍵數字、亮點、週對週、技術提及率、品牌×面板廠、傳聞追蹤、名詞辭典（全部程式計算，不經 AI）
enrich.py   規格補完（以機型為單位）：完整度未達 enrich_target 的機型，依 enrich_schedule_days 回訪；每次評測網站＋官方規格各搜尋一次 → focus 萃取 → 合併；面板型號：assign_panel_ids 以 panel_decode.find_panel_ids 掃描頁面原文（不經 AI，原文片段為 evidence，依推算尺寸對應選配、不明確不填），仍缺時 hunt_panel 到 PANEL_HUNT_DOMAINS 搜一次（panel_hunt_done）；有面板型號時反查面板原廠規格（只填空白，記在 panel_spec_fields、field_sources kind=panel_datasheet）；Tavily 月用量記在 db.usage，達 enrich_monthly_cap 停止
            關注機型（watchlist）：watch_due 依 watch_state 表排程 → search_watch（中文機型用中文查詢）→ focus 萃取 → ingest(tag="watch")；報告中 watch 建檔的 new 事件不算新機
backfill.py 歷史回溯：季度×查詢單位（backfill_state 表），Tavily start/end_date＋Google 新聞 after:/before:，ingest(tag="backfill")；報告中 backfill 事件不進本期卡片，只進季度趨勢；announced 取最早新聞日期
corrections.py 人工更正：config.yaml corrections＋corrections/ 資料夾的 .xlsx／.csv（load_files／parse_rows，表頭 SHEET_COLUMNS，週報 Excel 第二頁「人工更正」由 write_template 預填本期機型）（brand/model/match/set/note）→ field_sources kind=manual、conf A；collect 結束與 report 前都套用（idempotent），有變更才產生 updated 事件（tag=manual）；null＝確認錯誤保持空白；merge_panel 對 manual 欄位一律跳過
mailin.py   email 人工更正：IMAP 讀收件匣未讀信（同一組 SMTP_USER／SMTP_PASSWORD），寄件人須是 SMTP_USER 或 REPORT_RECIPIENTS 且 Authentication-Results 有 dkim／spf／dmarc=pass，主旨含「面板雷達」或「更正」（舊主旨「顯示器情報」保留一個版本）；附件解析後重寫成乾淨 CSV 存 corrections/email-日期.csv（不存原始 Excel：公開 repo）、標已讀、回信確認；collect 套用更正前與 report 前執行，失敗不影響流程；config `corrections_email.enabled=false` 關閉
xlsx_views.py Excel「本週摘要」（第一頁：數字卡片、新機重點規格、規格更新逐欄原本→現在，report.change_rows 合併解析度與價格）、「交叉分析」（analytics.DIMENSIONS 14 種分類全部兩兩交叉＝91 組：① 關聯總覽矩陣（偏誤修正 Cramér's V，association_matrix）② 最強 10 組讀法 ③ 每組占比表含「整體」列，依關聯強度排、樣本 <30 排後）、「綜合比較」（analytics.profile_table：每個分類值一列 × 同一組指標，第一列全部新機為基準，median_table 在下方）；口徑＝analytics.cross_models（C 以上、每款一筆、不限季度），季度趨勢仍用 trend_models
health.py   週報「系統健康與資料查核」：運作（排程、來源、AI／Tavily、資料量，讀 runs 表 stats）＋資料（原文依據、攔截率、多來源佐證 corroborated、來源不一致、跨欄位矛盾、重複機型、抽樣稽核）；全部程式計算，失敗不影響寄信
ihv.py      平台適配性：cpu/gpu 廠商推算、五項評比（✓/✗/?/—，未知不等於不支援）、平台 × 面板對照表
panel_decode.py 面板型號前綴 → 面板廠與尺寸（標示「推算」）、面板廠名稱統一
mailer.py   Gmail SMTP（應用程式密碼）
archive.py  週報網頁存檔（`archive` 指令）：已寄出事件依 reported_at 的台灣日期分期，build_issue 與週報同規則（回溯、E、關注清單建檔不列），規格用目前資料庫最新紀錄；輸出 index.html（期數＋全期搜尋，資料放 application/json、< > & 轉義，CSP script-src 用 sha256）與 issue-日期.html（CSP script-src 'none'）；出處只收 http/https；noindex；只寫 output/archive 或 --out。**公開 repo：不得接到 Pages、Actions artifact 或寄信**（使用者 12/18 決定只給自己看，不做家人共用）
web.py      NAS 網頁版（`web`、`web-update` 指令，12/20）：只給 Freddy 看，NAS /volume1/homes/display-intel，本機 8792、Tailscale 8447、WEB_PASSWORD 登入（連錯 5 次鎖 10 分鐘、SameSite=Strict、POST 要 X-DI 標頭）。
            資料：容器每 WEB_SYNC_HOURS（2）小時 git fetch --depth 1 + reset 到 origin/main（公開 repo 不用權杖），src/、requirements.txt、nas/web/ 有變就重開（os._exit(3)，docker restart 接手），只有資料變就重建快照。
            快照：把 data/panel-radar.sqlite 複製成 web-state/view.sqlite，套用 repo corrections/ 加網頁更正（corrections.apply），GitHub 的資料庫不動；分析、訊號、歷期（archive.build_issue）都在快照時算好。
            沒看過的：web-state/seen.json（rec:機型 key、issue:日期、sig:訊號 key＋數值；數值變超過 thr 再出現；第一次開以 7 天前為基準）；機型以「套更正前」的 last_updated 判斷。
            更正：機型頁 → correction_csv（SHEET_COLUMNS 格式、自動帶比對尺寸／解析度，改尺寸或解析度時不帶）→ web-state/corrections；選「送到 GitHub」才用 WEB_GITHUB_TOKEN（只限本 repo 的 fine-grained github_pat_*，Contents 讀寫＋Pull requests 讀寫）從 main 建 corrections/web-* 分支、在分支上建立 corrections/web-*.csv、開 PR 到 main，由 Wei Che 手動合併；不直接寫 main。**公開 repo**：預設只存 NAS，送出前要確認。
            模板 templates/web/、靜態檔 web_static/（CSP script-src 'self'，不用 inline script／style；季度橫條用 SVG rect）；NAS 檔案在 nas/web/（Dockerfile、compose、entry.sh、setup.sh、start.sh、set-token.sh）；安裝 docs/NAS網頁版安裝.md
web_charts.py 分析頁、首頁儀表板的 SVG 圖表（12-29 瘦身從 web.py 拆出，web.py 照舊 import，web.chart_scatter 等名稱不變）
jsonstore.py 網頁版 submissions.json／innovations.json 共用寫法（備份資料夾留最新 20 份、暫存檔＋os.replace、權限 600）與 now_iso
submission.py 面板開放填報（web 1.17.0，/submit）：表單、列表、篩選、CSV／JSON 匯出全部由 config/submission_schema.json（schema_config：core＋modules（enabled 開關）＋extra_attributes）產生，enabled=false 四處一起隱藏、既有資料保留；零腦補（缺值 None／""）；新填報、改過內容、匯入一律 pending，status 不看請求，只有 /api/submit/review 能核准；匯入預設 dry-run、重複鍵 panel_maker＋case_alias 跳過、不認得的欄位進 extra_attributes；ground_truth_eval 只給審核者，預測快照不可覆寫（新快照把舊的移到 eval_history）；資料只存 web-state/submissions.json（600，備份 20 份），不進 git／資料庫／雲端；測試只用範例假資料。目前整站要登入，登入者就是審核者（未登入的人能不能送 pending 等 Wei Che 決定）
__main__.py 總控：collect / report / run / check-sources / test-email / demo / archive / web / web-update
demo.py     虛構範例資料，不需金鑰即可產生報告
```

排程（`.github/workflows/`）：`collect.yml` 週一、二、三、五、日 19:17 台灣時間（一三五 light、週二 enrich（collection.enrich_day，避開週日 AI 額度）、週日 full、手動可選 enrich，見 `config.yaml` 的 `collection` 與 `config.apply_profile`）；`report.yml` 週日 12:47／15:47／19:17／21:17 四個排程，進入 `report_window_hours`（2 小時）窗口的那次等到 22:00 寄出；另有 `tests.yml`（程式修改時測試）、`rollback.yml`（退回稽核修正，手動）。兩者共用 concurrency group `database` 避免同時寫入。NAS 用 `Dockerfile` + `docker-compose.yml`，指令 `run`。

## 核心規則（修改時務必維持）

1. **防幻覺**：每個規格欄位都必須有逐字出自文章的 evidence，否則 `derive.enforce_evidence` 會刪除；數值欄位的 evidence 裡必須真的有該數字（`derive.unsupported_values`：解析度寬高合併判斷、型號字母後的數字不算、只接受無歧義標準名稱 RES_NAMES 與色數換算 COLOR_COUNTS；新資料可用 `find_res_quote` 從全文找明寫的解析度補救；舊資料由 `verify.recheck_values` 在 `rederive_all` 時套用）。不要放寬這條規則。
2. **衍生規格由程式計算**，不從文章抄。`verify._derived`：`size_corrected`（`derive.actual_size`：整數吋＋16:9 → STANDARD_16_9，或面板型號尺寸）、`res_inferred`（`panel_decode` 的 RES_CODES，config `panel_res_codes`）；`rederive_all` 在 collect 開始與 build_report 前執行，規則更新時舊資料自動套用。
3. **可信度（欄位層級）**：A 官方、B 實測、C 媒體／彙整、D 傳聞、E 待確認（不進報告）。每個欄位記在 `PanelRecord.field_sources`（`FieldSource`：url、conf、kind=article/panel_datasheet/manual/record），讀取一律用 `rec.source_of(f)`（舊資料沿用整筆來源）。新數值只有比「該欄位目前來源」更可信才覆蓋；同等級不同值記 `來源數值不一致` flag（含兩個網域）；更可信來源證實同值時出處升級、原來源改列 `corroborated`；`kind="manual"` 永不被覆蓋。D 被 C 以上證實時產生 `rumor_confirmed` 事件。
4. **單一來源或單批失敗不中斷流程**；額度用完（`BudgetExceeded`）時停止萃取，用已完成的部分出報告。
5. **排定時間一定要寄出**：報告失敗時寄失敗通知給 SMTP_USER。
6. 事件寄出成功後才 `mark_reported`；dry-run 不標記。

## 開發

```bash
pip install -r requirements.txt
export PYTHONPATH=src
python -m pytest -q          # 全部測試不需網路與金鑰
python -m panel_radar demo # 產生 output/report-日期.html
```

新增功能時同步加測試到 `tests/test_core.py`。

## 收錄範圍（10/26 第一週檢查後加入）

- `derive.non_laptop_reason`：平板、外接螢幕不收（extract.postprocess）；舊資料由 `verify.recheck_product` 改為 E（不進報告）
- `collect._too_old`：Tavily 新聞用 published_date 過濾舊文，無日期時看網址年份；來源名稱用實際網域
- `derive.clean_price`：促銷價不收、幣別以原文優先；促銷文章（網址 /deals/、標題 deal）的價格不收
- `corrections`：`exclude: true`／Excel「排除」欄、`exclude_sources`（網址片段）→ 改為 E，原可信度記在 flags
- 面板型號數字開頭＝筆電料號，移除；品牌欄重複機型名稱時切掉（normalize_identity）
- 專門搜尋面板型號只在週二（`panel_hunt_profiles`、`panel_hunts_per_run`）；AI 測試遇 503 重試 4 次

## 排程保險（11/2 第二週檢查後加入）

- `config.slot_date`：台灣時間往前推 6 小時決定「蒐集日」與模式（延遲到隔天凌晨仍算原本那天）
- collect.yml 備援 cron 20:47，排程執行帶 `--skip-if-done`（`__main__._already_collected`）
- report.yml 排程寄送帶 `--ensure-full`：本週日沒有 full 蒐集就先補跑（`_ensure_full_collect`，寄出前 6 分鐘收工）
- health「排程執行」用 slot_date 判斷，列出延遲 ≥2 小時與週日沒有完整蒐集
- 同一篇文章裡刷新率或觸控不同的規格是不同選配（`verify.distinct_option`、find_existing 的 url 參數）；Alienware 品牌統一為 Dell

## NAS（選用，使用者目前不使用）

- docker-compose（data、output、corrections、config.yaml 掛載；平日 `collect`、週日 `run`）；`doctor` 指令檢查路徑、資料庫讀寫、資料夾寫入、金鑰是否設定（不顯示內容）

## 11/21 檢查後加入

- `slot_shift_hours` 預設 12（GitHub 延遲到 7–11 小時）
- 季度趨勢統一口徑：`quarterly_trends(eligible_keys=report.backfill_keys(db))`，只計入回溯找到的機型與 `launch_quarter_precise`（文章寫明季／月）的機型；`backfill.quarter_list` 季末 3 天後自動加入剛結束的季度（`auto_recent`）
- 規格補完／關注清單的 Tavily 結果排除網址帶前年以前年份的頁面（`enrich.old_page`）；關注機型比較優先顯示最新世代（`report._generation`）
- 重複機型提醒略過只差平台版本字尾的機型（`health._variant_pair`：7／7i／7X、5a／5i）
- 週報週日三個 cron（台灣 12:47、15:47、21:17）＋`report --ensure-full --skip-if-done`：已寄過跳過；距寄送超過 `report_window_hours`（11/21 時 5.5，現在 config 是 2.0）就交給後面的排程；否則補跑完整蒐集、等到 `_send_at_for_slot` 寄出；job timeout 350 分

## 11/30 使用者回饋後加入

- Excel 第一頁改成「本週摘要」，原「本週新增與更新」改名「本週明細」，「變更」移到第三欄、本期全部空白的欄位不列
- 季度趨勢圖：數值軸移到下方（`y_axis.crosses="max"`，標題不再重疊）、加「季變化（百分點）」列、n<20 灰字、報導偏差說明
- 人工更正範本：空白格註解顯示目前數值與出處（`report.current_values`）；說明改成「回覆週報 email 附檔」
- collect.yml 傳入 SMTP_USER／SMTP_PASSWORD／REPORT_RECIPIENTS；collect.yml、report.yml 會 commit corrections 資料夾

## 12/5 稽核後加入

- 面板廠要有原文依據：`panel_decode.maker_supported`（片段寫了面板廠名稱／別名／EDID 代碼，或片段中的面板型號推算出同一家）；新資料在 `derive.enforce_evidence`、舊資料在 `verify.recheck_values`
- `panel_decode.laptop_vendor_panel_name`：LEN140WQ+ 這類筆電品牌 EDID 名稱不是面板料號；`_PART_RE` 結尾允許底線（ATNA60CL10_0）
- `derive.deal_page`：促銷文章判斷（slashes／$X off／price cut／discount），`verify.recheck_product` 也套用到舊資料
- `derive.non_laptop_reason`：面板廠自己的產品（PANEL_MAKER_BRANDS）、螢幕擴展器、monitor 文章裡被標成 AIO 的螢幕不收
- 新規則要同時寫「新資料」（extract／derive）與「舊資料」（verify.recheck_*）兩處

## 12/19 查核 12/6 那期後加入（DI-016）

- `derive.not_new_reason`：建立紀錄的文章是零件／替換螢幕頁、整新或二手、零售商品頁（Amazon、eBay、Walmart 等）、社群貼文、促銷或選購文，或處理器（Intel 13 代以前、Ryzen 7000 以前）、型號年份、`launch_period` 明顯是舊款 → 不算本期新機
- `report.mark_not_new`：出報告時判斷（新舊資料一樣適用），符合的新機事件不列進「新機」、不算主旨與數字卡片的新機數，原因放在 `ctx["not_new"]` 並寫 log；`archive.build_issue` 用同一規則
- 這些來源只能證明機型存在，不能證明是新發表；之後真正的新聞報導會以「規格更新」出現
- 評測文（例如 Notebookcheck 評測一年前上市的機型）目前看不出發表時間，還會被當新機；要靠發表日期原文依據（待辦）

## 已知限制與待辦

- 同款機型合併：`verify.compatible` 以品牌＋正規化機型＋相容的尺寸/解析度/面板技術判斷，每次 ingest 後執行 `consolidate`
- Google 新聞連結是轉址頁，抓不到全文，只有摘要
- 社群只有 Reddit RSS；X、微博需付費 API 或第三方服務
- 面板廠世代線尚未有獨立的能力檔案資料表（目前以 fab 事件記錄），每月對照表未實作
- 爆料者命中率統計未實作
- 圖表目前只有季度趨勢（Email 用表格畫 100% 堆疊橫條、Excel 原生圖表）
- 網頁版：本機週報存檔（archive.py）＋ NAS 網頁版（web.py，12/20 使用者要「隨時可以查找」）；都不做公開的 GitHub Pages，也不做家人共用（使用者 12/18：週報、投資、VideoManager 不考慮家人）
- 週報信頂端的網頁版連結來自 GitHub Secret WEB_URL（只收 https；網址不放 config.yaml，因為 repo 公開）
- 若資料庫移出 repo（DI-015），NAS 網頁版的同步要改成另外下載資料庫
- 價格只收文章寫出的上市起價；匯率為 config 中的概略值

設計文件（完整 Schema、來源清單、路線圖）在使用者的 claude.ai「筆電面板雷達 AI Agent 系統設計」文件中。

## 12-22 網頁版徹底檢查後加入（panel-radar-0013，web 1.1.0）

- 歷期週報的舊機型連結（之後被更正或合併，key 變了）：`web.resolve_key` 依品牌＋機型、再依尺寸／技術／解析度收窄，只剩一款就 303 轉過去，多款轉到查找
- 人工更正：要寫的值紀錄裡已經全部是了（`corrections._same`），比對欄位改過也算對到，不再報「找不到機型」
- 回應 ≥1400 bytes 且瀏覽器收 gzip 就壓縮（查找頁 400 KB → 約 56 KB）；靜態檔網址帶內容雜湊 `?v=`
- 「沒看過的」交叉分析訊號：去掉一看就知道的組合（TRIVIAL_PAIRS）、樣本 <30 款、「其他」類別，最多 5 則
- 查找頁：美元起價範圍、處理器廠商篩選；條件寫進網址（可加書籤）；「下載這些（CSV）」匯出全部符合的機型（防公式注入）
- 機型頁：只差大小寫的「來源數值不一致」不顯示（`web.visible_flags`）；人工更正欄位不重複顯示說明；時間一律台灣時間


## 12-22 市售功能第 1 批（panel-radar-0018，web 1.2.0）

- Ctrl+K／⌘K（手機按右上角「⌕」）指令面板：頁面、機型（`/api/palette`，登入才給）、期數；Enter 打開，最後一列「在查找頁搜」
- 動作可復原：「知道了」、「全部標為已看」、存更正（只在 NAS 的）、撤回更正 → 回應帶 `undo` id，畫面下方提示「復原」→ `/api/undo`；只記在記憶體（`State.push_undo`，30 分鐘、最近 30 個），網站重開就不能復原；已送到 GitHub 的不能復原。因為能復原，「全部標為已看」「撤回」不再跳確認框（送到 GitHub 仍要確認）
- 首頁「本期 3 個重點」：`web.issue_top3`（程式挑，不經 AI）：傳聞證實 → 新機最高刷新率／最亮／最高 PPI → 新機數 → 面板廠 → 平台 → 規格更新，同一款不重複

## 12-22 並排比較與排行榜（panel-radar-0020，web 1.3.0）

- `/compare?k=…&k=…`（最多 4 款，`web.compare_table`）：只列至少一款有值的欄位，值不同的列標出，數值欄位依 HIGHER_BETTER／LOWER_BETTER 標最好的；找不到的 key 先 resolve_key；選擇記在瀏覽器 localStorage（di-cmp），查找、排行、機型頁都有「加入比較」
- `/rank`（`web.rank_rows`）：刷新率、SDR、HDR、DCI-P3、PPI、反應時間、PWM、美元起價，依尺寸（13 以下／13–14.9／15–16.9／17+）與 OLED／LCD 篩選，前 30 款，同值同名次，預設不含 D 傳聞與 E

## 12-22 資料正確第 1 批（panel-radar-0021：DI-017、DI-019、DI-021）

- 零件頁不收（DI-017）：`derive._PARTS_RE` 看網址／標題／名稱（laptop-screens、lcd-panel、replacement-parts、screen-assembly、digitizer、螢幕總成…；單獨的 replacement 不算），`_PORTABLE_NAME_RE`（ZenScreen、portable monitor、FlipGo）；PANEL_MAKER_BRANDS 加 LG Philips／LG Display／Samsung Display／JDI。舊資料由 `recheck_product` 改 E
- 價格（DI-019）：`derive.price_quote_problem`：數字其實是重量（g／kg／lbs）、或是「£3,699（約 $4,700）」這種換算值（換算字前後是不同幣別、價格是後面的數字）就不收；降價字（降到、down from、was $、cheaper、reduced）視同促銷；「約 4999 元」不是換算；幣別加 달러、dollars、yuan
- SDR／HDR（DI-021）：`derive.clean_brightness`：SDR 原文寫 peak／HDR／峰值、沒寫 SDR／典型且 >600 nits → 搬到 HDR（HDR 空著）或刪；HDR 原文完全沒有 HDR／peak 字且 ≤600 → 搬到 SDR（SDR 空著）或刪。舊資料 `verify.recheck_brightness`（出處跟著搬，manual／面板規格書不動），在 `rederive_all` 執行

## 12-22 同款重複合併（panel-radar-0023，DI-027）

- `verify.model_core`：比對用的機型核心，括號裡的字留著（2026、M26、UX5406）、韓文系列名換英文（옴니북→OmniBook 等 `_KO_WORDS`）、去掉料號字尾（Acer EXO14-72-N56U 的 -N56U、HP 14-mh0276TU）；`compatible` 在 model_norm 或 model_core 相同時都算同款（尺寸、解析度、技術仍要相容，刷新率／觸控不同仍是不同選配）。key 仍用 model_norm，舊連結不變；被合併掉的 key 由 `web.resolve_key` 依 model_core 轉到留下的那筆
- 用目前資料庫實跑 consolidate：15 筆合併（Acer Extensa／Swift Air 料號、HP 韓文名、Zenbook Duo／Zephyrus Duo 括號年份等），逐筆看過；下一次 collect 的 ingest 會自動合併

## 12-23 關注機型（panel-radar-0024，web 1.4.0）

- 機型頁「關注」→ web-state/watch.json（key → 開始或上次看過的時間＋`watch_snapshot` 欄位值快照）；`watch_items` 比對快照列出變動，被合併的 key 用 resolve_key 找現在那筆，找不到標「找不到了」；首頁最上面「關注的機型」，有變動的計入「沒看過的」數字並列在該頁（「知道了」= `watch:<key>`）；打開機型頁也算看過。關注、取消、知道了都能復原（undo kind watch／seenw）
- 分析頁：樣本不足的交叉組合沒有 v，排序會讓整頁 500（12-23 資料出現「表面處理 × 面板廠」），compute_analysis 補 v=0

## 12-23 規格與價格時間軸（panel-radar-0025，web 1.5.0）

- 快照的 events 多存 `raw`（欄位 → [舊, 新]）與 `iso`；`web.field_timeline` 把每個變過的欄位排成「之前 → 日期 值 → …」，數值欄位兩點以上附 SVG 折線（座標由伺服器算，沒有 inline style／script，符合 CSP）；價格、SDR、HDR、刷新率排前面。機型頁「規格與價格時間軸」在「歷次變更」上面

## 12-23 分析頁圖表（panel-radar-0026，web 1.6.0）

- `web.chart_scatter`：SDR 亮度 × DCI-P3 散佈（OLED／LCD 分色，只畫 SDR 100–2000、P3 30–110 的，不到 5 款不畫），點連到機型頁；`web.chart_makers`：已知面板廠的機型數前 10 家，OLED／LCD 疊條。座標由伺服器算，SVG 只用 class，沒有 inline style（CSP style-src 'self'）

## 12-23 查找頁小改善（panel-radar-0027，web 1.7.0）

- 查找頁「存這組條件」：條件（網址的 ?…）存在這台裝置的 localStorage di-saved，最多 30 組，可刪；「選欄位」：隱藏的欄存在 di-cols，機型欄一定顯示（class colhide，不用 inline style）
- 鍵盤快捷鍵（app.js GO）：/ 搜尋、? 說明、g＋h/s/i/a/r/c/u/e 換頁；輸入框裡打字時不觸發；測試會檢查每個快捷鍵都指到存在的頁

## 12-23 面板料號配錯（DI-018，panel-radar-0028）

- `panel_decode.tech_of_part`：料號看得出的 OLED／LCD（ATNA＝OLED；BOE NE／NV、AUO B…xAN／xAX／xAT、Innolux N…、EDID CMN＝LCD），`tech_conflict` 和機型的 panel_tech 比
- `panel_decode.is_edid_code`：BOE0DA7、SDC4148 這類 EDID 識別碼不當面板型號，只用來補空白的面板廠（原文片段有代碼，maker_supported 會過）
- `panel_decode.page_about`：評測頁網址或標題要有品牌或機型第一個字，不然是在講別款（比較表）
- 新資料：`enrich.assign_panel_ids`（頁面、技術、EDID 三個檢查）、`extract.fix_panel_source`、`enrich.apply_panel_specs`（技術矛盾不補規格書）
- 舊資料：`verify.recheck_panel_model`（rederive_all 會跑）：不採用的型號連同它補的面板原廠規格一起拿掉；面板廠和型號出自同一個配錯的頁面時也拿掉；人工更正不動。12-23 真資料 14 筆

## 12-23 不同世代不合併（DI-020，panel-radar-0029）

- `derive.cpu_generation`：處理器世代代號（intel-u2、intel-13、amd-ai3、amd-7、apple-m4、qc-x1…），寫了不同世代的好幾顆就回傳 None
- `derive.generation_marks`／`different_generation`：型號年份、Gen（含 Lenovo 料號尾數 14IRL8、HP 的 G11）、處理器世代兩邊都有而且不同，或上市年份差 2 年以上 → `verify.compatible` 不算同一款；同一個 key 撞到不同世代時，新紀錄 key 加 `|y2026` 這類世代記號
- 傳聞證實因此只會發生在同一代；已經合併在一起的舊紀錄不會拆開（沒有原始拆分資料），要用人工更正

## 12-23 面板廠產線事件（DI-022，panel-radar-0030）

- `derive.clean_fab(payload, kind, when)`：廠區、產能要有原文片段；產能數字要對得上片段（2.25萬、2만2500、22,500、9k）；已確認的產線代號 `FAB_LINES`（CSOT t8／t9 廣州、t12 武漢、BOE B16 成都）和城市不符就更正成「城市 代號」；量產要有量產字眼：風險生產／試產／點亮 → 試產，計畫／預計而且時間還沒到 → 規劃，只寫開始生產 → 試產，都沒寫 → 一般動態
- 新資料在 `extract.postprocess`；舊事件在出報告（report fab_rows）與週報存檔（archive.build_issue，網頁版也用）時套用，資料庫裡的事件不改。12-23 真資料 21 則顯示會變
- FAB_LINES 只放確認過的產線，新增前要有可靠來源

## 12-25 網頁改版（Grok 目標單 PR-A）

- web 1.8.0：導覽 NAV_MAIN／NAV_MORE／NAV_TABS（web.py）；桌機上方選單＋「更多」，手機上方只有名稱與⌕、下方固定分頁列；首頁「本週重點」桌機兩欄（.home-main／.home-side）、手機單欄；新增 /howto（怎麼用 5 行）
- 新頁面（/signals、/strategy、/innovation）在各自的 PR 才加進導覽與 Ctrl+K，避免 404
- web 1.9.0（PR-B）：`signals.py` 市場訊號（events 全類別，回溯與 E 不列；CAT_TAG＋TAG_RULES 關鍵字標籤，英文整字比對；可信度沿用資料庫；新鮮度今天／3 天內／本週／兩週內／較舊）；`/signals` 篩選 days、cat、tag、conf（可 AB）、sup、q，最多列 300 則；首頁「近 7 天訊號」數字與最新 5 則非機型訊號；手機分頁列換成 重點／訊號／查找／沒看過，分析移到手機「更多」（NAV_TAB_MORE）
- web 1.10.0（PR-C）：`strategy.py` 策略分析（So What 3～5 則＝訊號（事實＋出處）→ 影響 → 建議（固定句型推論）；RADAR 8 項技術的 7／30／前 30／90 天則數、品牌、第一次看到、階段推論；面板廠 30／90 天產線消息；取捨矩陣讀 `config/tradeoff.yaml`，沒有 https 出處的列不顯示，目前是空白草稿等 Freddy）；signals 多記 brand、brand_model、fab_status，x 用完整比對文字
- web 1.11.0（PR-D，等 Viktor 覆核、Freddy 合併）：`innovation.py` 發想室。卡片只存 NAS web-state 的 innovations.json（600 權限、先寫暫存檔再取代），每次寫入前備份到 innovations-backup/、留 20 份；不進 git、data/panel-radar.sqlite、雲端硬碟。`/innovation`（卡片、篩選、封存／還原、痛點 × 使能技術矩陣、每週提示、匯出 JSON／Markdown／CSV、匯入 JSON）、`/innovation/new?from=&t=`（from 只收站內路徑或 https）、`/innovation/edit?id=`；POST `/api/innovation/save`／`archive`／`import`（登入＋同來源＋X-DI，匯入上限約 2 MB）。導覽改成 本週重點／市場訊號／策略分析／發想室／查找，分析與沒看過的移到「更多」

## 12-26 小改善一批（panel-radar-0039，web 1.12.0）

- 查找表（#ftable）與並排比較表左右捲時第一欄固定（app.css position:sticky，底色 var(--card)，人工更正列與 j／k 目前列的底色疊上去）
- 排行榜加「對比（高到低）」與「色準 ΔE（越小越準）」：`web.contrast_ratio` 把文字對比（1,000,000:1、1.000:1 歐式千分位、700 : 1 (Typ.)、1,500：1、800）轉成數字；∞、冒號後不是 1、低於 100 的不列；對比顯示成 1,000,000:1，ΔE 留兩位小數；頁尾說明對比是行銷數字、ΔE 各家量法不同
- 鍵盤 j／k（app.js 快捷鍵 handler，打字時不觸發、g 換頁 1.5 秒內不觸發）：依序找 #ftable 列、歷期搜尋結果、main 裡的 table.data 列、.list 項目，目前那一筆加 class kcur、焦點放在第一個連結（Enter 打開）
- 查找頁「最近搜尋」：全文框打過的字（Enter、離開框、點結果時記）存在這台裝置的 localStorage di-recent，最多 10 筆、不分大小寫去重、可清除；和 di-saved 一樣不送到 NAS
- 歷期搜尋結果把符合的字用 <mark> 標出來（`markRanges` 合併重疊、不分大小寫；`markWords` 只用 textContent，不用 HTML 字串）
- 第二批（同 1.12.0）：
  - 發想室修正：app.js 最後的發想室區塊在大區塊外面，原本呼叫的 `post` 不存在（ReferenceError），回應又多 `.json()` 一次；現在區塊內自己定義 `post`（同樣 X-DI、同來源），存卡片、封存／還原、匯入真的會送出，連不到 NAS 會提示。測試用 node＋假 DOM 實際跑這個區塊
  - 本期 3 個重點（I2）：`issue_top3(snap, d, watched)`，關注清單的機型這期有傳聞證實／新機／規格更新就排最前面（被合併或改名的用 resolve_key 對），首頁標「關注」；沒關注的照原本順序
  - 怎麼用頁加「名詞解釋」與「縮寫對照」（166、167）：資料在 web.py 的 `GLOSSARY`／`ABBREV`，只寫一般公認的定義，量法不一的地方直接講；可信度 A～E 照 schema.Confidence
  - 分析頁兩張圖（亮度×色域、面板廠占比）旁邊「下載 SVG」（140、178）：app.js `svgText` 把 app.css 算好的顏色、字型寫成 SVG 屬性（不用 style 屬性，符合 CSP），加頁面底色，檔名 panel-radar-<圖>-YYYYMMDD.svg；只做 SVG，沒做 PNG

## 12-26 行事曆、訂閱、健康一句話、同價位（panel-radar-0040，web 1.13.0）

- 上市時間行事曆（146）：`/launches.ics`（要登入、下載檔）。`web.launch_range` 只認文章寫的 launch_period「YYYY-MM」「YYYY Qn」（Qn YYYY、2026年5月 也可），只寫年份不列；月份＝整個月、季度＝整季的全天事件。不含 E，D 標「傳聞：」；UID 由機型 key 雜湊，重新匯入不重複；RFC 5545 跳脫與 75 位元組折行（不切中文字）。怎麼用頁有連結
- 週報訂閱（30）：`/feed.xml`（Atom，要登入）。`web.issues_feed`：最近 FEED_MAX（20）期，每期標題＝日期、內容＝各類數字＋本期 3 個重點；連結是相對路徑（依訂閱網址解析），不讀 Host 標頭。歷期週報頁有連結。閱讀器要能帶這個網站的登入 cookie 才讀得到
- 首頁健康一句話（I85）：`web.health_line(last_run, sync)` 只用已有資料：最近一次蒐集多久以前（>3 天留意、>7 天有問題）、來源出錯幾個（過半才算留意）、AI 檢查、NAS 同步錯誤。快照的 last_run 多存 iso 與 `_run_stats`（只留 sources、source_errors 的名稱、llm_probe，不留錯誤全文）
- 同價位競品（161）：機型頁 `web.price_peers`：美元起價（_price_usd）±PEER_PCT（15）%、不含 D／E、不含同品牌同機型其他選配、同機型只列價差最小那筆、最多 8 款；附「和前 3 款並排比較」
- 清單 160（規格性價比＝規格分數÷價格）沒做：要先定「規格分數」怎麼算（權重是主觀選擇），等 Freddy 決定

## 12-26 字級與密度、複製表格、回上一頁捲動位置（panel-radar-0041，web 1.14.0）

- 字級與密度（I79）：每頁底部「字級 小／標準／大」「密度 標準／緊湊」，只記在這台裝置（localStorage di-ui，回到預設就刪掉）；app.js `uiApply` 在 <html> 加 class fs-s／fs-l／dense，app.css 用 html 字級（手機另設 body 14／17px）與縮小表格、清單、卡片間距
- 表格複製成 Excel 格式（I70）：每張 `main table.data`（兩列以上）上面「複製表格」，複製成 Tab 分隔文字（`tableRows`＋`tsvJoin`），貼到 Excel／Google 試算表就是一格一格；欄位自選藏起來的欄（colhide）、看不到的列不複製，按鈕文字不算；= + - @ 開頭前面加 '；沒有 navigator.clipboard 時用隱藏 textarea＋execCommand('copy')
- 回上一頁保留捲動位置（I83）：pagehide 時把 scrollY 記在 sessionStorage di-scroll（路徑＋查詢字串為 key，最多 SCROLL_MAX=30 頁，`scrollPut` 留最新的）；只有「上一頁／下一頁」回來（navigation type back_forward）、網址沒有 # 時才捲回去，瀏覽器自己已經捲了就不動
- 三項都只在瀏覽器，不打 NAS API、不碰登入

## 12-27 同義字、相似機型、生命週期、名詞解釋、列印（panel-radar-0042，web 1.15.0）

- 解析度同義字（I32）：`web.RES_ALIASES`／`res_aliases(w, h)` 把 FHD、WUXGA、QHD、WQXGA、QHD+、2.5K、2.8K、3K、4K、UHD 等叫法，以及「2560x1600」「2560*1600」寫進 `model_row` 的查找全文 x；只有型號推算的解析度（res_inferred）也算。查找頁打 WQXGA 就找得到 2560×1600
- 相似機型（172）：機型頁 `web.similar_models`：尺寸（1 吋）、水平解析度（640）、刷新率（60Hz）、SDR（200 nits）、DCI-P3（15%）各差一個刻度算 1 級，OLED／非 OLED 不同 +1.5 級，一邊缺資料 +0.6 級；總差 > 3 級不列、最多 6 款、不含 D／E 與同機型其他選配、同機型只列最像的；附「相近：尺寸、OLED、解析度」。用快照的 rows，不重算
- 機型生命週期（147）：`web.lifecycle`：傳聞階段（D）、新上市（第一次看到 ≤ 90 天）、追蹤中、可能已停更（最後更新 > 180 天），附已追蹤幾天、幾天沒有新消息。只是推算，不是官方停產資訊
- 名詞點一下看解釋（I62）：機型頁「這頁用到的名詞」，`web.model_terms` 依 `TERM_HINTS`（規格文字或有該欄位）從怎麼用頁的 `GLOSSARY` 挑；ips、lcd、pwm、vrr 要整個字（chips 不算 IPS），AMOLED 算 OLED；用 <details>，不用 JS
- 列印／存成 PDF（32）：每頁底部「列印／存成 PDF」（app.js 呼叫 window.print()，列印前展開名詞解釋）；app.css `@media print` 藏掉導覽、手機分頁、按鈕、表單，表格不捲動整張印出來。存 PDF 用瀏覽器列印的「另存為 PDF」，伺服器不產生檔案

## 12-27 每期新機數圖、每張圖一句結論、圖表看成表格（panel-radar-0042 第二批，web 1.16.0）

- 每期新機數圖（174）：歷期週報頁 `web.chart_issue_counts(snap.issues)`，最近 `ISSUE_CHART_MAX`（26）期的新機款數長條圖，舊到新由左到右，點長條開那一期；只有一期不畫；附「看成表格」（新機、更新款數）
- 每張圖附一句結論（I40）：`chart_scatter` 的 `note`（`scatter_note`：OLED、LCD 各自 SDR 與 DCI-P3 中位數）、`chart_makers` 的 `note`（最多的面板廠、款數、占比、OLED 比例；滿 3 家再加前 3 家合計）、`chart_issue_counts` 的 `note`（最近一期比平均高於／接近／低於，±20% 內算接近）。全由程式算，不經 AI
- 圖表可切成表格（I35）：分析頁散佈圖、面板廠占比圖下面各一個 `<details class="charttable">`「看成表格」（`sc.table` 依 SDR 由高到低、`mkc.table`），歷期週報頁也一樣；不用 JS

## 12-28 面板開放填報（panel-radar-0043，web 1.17.0）

- 新頁 /submit（更多 → 面板填報）、/submit/new、/submit/edit、/submit/export.csv|json；API /api/submit/save、review、eval、import。
- 手機：單欄分步（基本資料 → 模組 → 自訂欄位 → 確認送出）、精簡卡片、篩選在底部抽屜；桌機：雙欄表單、可橫捲資料表、審核佇列並排。
- 規格：Drive SPEC-panel-radar-open-submission-schema-2026-12-27。測試 tests/test_submission.py。

## 2027-01-02 更正頁建議清單（web 1.22.0）

- `/corrections` 的機型、新值、品牌、關鍵字、來源說明、來源網址改成 `<input list>`＋`<datalist>`：可從建議挑，也可自己打。欄位仍是原本的下拉（只接受既有欄位代碼）。
- 新值建議依所選欄位：允許值（觸控、面板技術等）在前，其餘用資料庫既有值、出現次數多的在前，最多 40 個，並附「清空」。改欄位時 app.js 換 datalist 與單位提示，不必重載。
- 預覽在表單下顯示「目前值 → 新值」。建議值經 Jinja 轉義；更正 CSV 格式與驗證規則不變。測試 tests/test_corrections_suggest.py。

## 2027-01-02 舊產業標題補台灣繁中（web 1.24.0）

- PR #54 之後新蒐集的標題會寫 `title_zh`；更早的韓文／日文／英文產業標題因網址已看過不會重抓，畫面仍顯示原文。
- `zh.backfill_title_zh`：挑出產業事件裡還沒有 `title_zh`、且標題含韓文／假名或幾乎是拉丁字母的，每 25 則一批請既有 Gemini 譯成台灣繁中，再經 OpenCC s2twp，最長 200 字。已有 `title_zh` 的跳過；失敗不中斷蒐集。算進當次 `max_ai_calls`，排在一般萃取與規格補完之後，額度不夠就留待下次。
- 每次 `collect` 結束前跑一次；也可 `python -m panel_radar backfill-titles`。合併後不必改金鑰：下次「1. 定期蒐集」排程或手動執行就會補。NAS 網頁會自己同步資料。

## 2027-01-02 狀態頁重 build 誤報與常用頁排版（web 1.23.0）

- 狀態頁一直出現「Dockerfile／compose 改了要重 build」：NAS 上 `COPY` 保留 600，容器 UID 10001 讀 `/opt/di-build` 會 Permission denied，`image_outdated` 把 OSError 當成過期。映像內 `chmod 0644`；讀不到複本視為不知道、不提示；repo 檔不見了仍列出。合併後要再重 build 一次，提示會再出現最後一次。測試 `tests/test_fix_update_rollback.py`。
- 常用頁排版：桌機 ≥1024 加寬、訊號與發想室兩欄、更正表單對齊、查找表日期不折行；手機 ≤640 單欄、長標題換行、底部分頁不擋內容。設定頁區塊可兩欄。測試 `tests/test_layout_1230.py`。

## 2027-01-02 改名 panel-radar（Phase A，web 1.25.0）

- 專案由 display-intel 改名為 panel-radar。Python 套件改為 `panel_radar`；舊的 `python -m display_intel` 由 `src/display_intel/` 轉接一個版本，並發出警告。
- 資料庫改為 `data/panel-radar.sqlite`（`git mv` 保留歷史）。啟動時若新檔不在、舊檔 `data/intel.sqlite` 還在，會改名或沿用舊檔（`config.resolve_database`）。
- 畫面與信件改稱「面板雷達」；回覆舊主旨「顯示器情報」的更正信仍收一個版本。公司名 Intel、品牌 HP 不改。
- NAS 資料夾目前仍是 `/volume1/homes/display-intel`，容器仍叫 `display-intel-web`，compose 的 `env_file: ../../../web-secrets/.env` 不變。`setup.sh` 同時接受之後的 `/volume1/homes/panel-radar`。GitHub repo 改名與 NAS 資料夾搬家見 `docs/NAS網頁版安裝.md`「一次搬家」。測試 `tests/test_rename_panel_radar.py`。
- `nas/web/entry.sh` 啟動時：repo 裡有 `src/panel_radar/__main__.py` 就跑 `panel_radar`，否則跑 `display_intel`。自動退回改名前的 commit 時，已載入的新 entry.sh 仍叫得動舊套件。
