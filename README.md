# 公共言論觀測站

可部署至 GitHub Pages 的台灣公共言論觀測 MVP。Python 收集公開 RSS、保存 SQLite 新聞版本、執行 Gemini 六代理兩輪查核，輸出 HTML／JSON／CSV。查核憲章原文保存在 [CHARTER.md](CHARTER.md)。

**網站已於 2026-12-03 上線：[公共言論觀測站](https://publicspeechwatch-sys.github.io/public-discourse-observatory/)。首次雲端發布收錄 24 篇報導、公開 2 筆真實初篩；尚無完成的查核結論，工作依用量限制分批續跑。本機先前另收錄 27 篇，未將本機私有資料庫上傳到程式庫。Gemini 金鑰已存入 GitHub Secrets，YouTube API 金鑰仍待設定。沒有把模擬模型輸出當成查核結果。** 詳細測試與限制見 [docs/VALIDATION.md](docs/VALIDATION.md)，來源實測見 [docs/SOURCES.md](docs/SOURCES.md)。

## 部署：必要設定

1. 建立 **public GitHub repository**，預設分支 `main`，將本專案根目錄的檔案推送進去，包括 `.github/`。不要上傳 `state/`、`.env` 或金鑰。
2. 在 Settings → Secrets and variables → Actions → Secrets 設定 `GEMINI_API_KEY`。使用未連結帳單的免費 Gemini 專案；本程式不會建立帳單或升級付費，但無法從 API 金鑰驗證你是否已自行連結帳單。
3. 影音收集另設定 `YOUTUBE_API_KEY`，並在該專案啟用 YouTube Data API v3。這次實測 YouTube robots 不允許一般收集器的 `/feeds/videos.xml`，所以目前環境要完成影音收集，需要此金鑰。程式用 `channels.list` + uploads `playlistItems.list`，不下載影片、不抓未授權字幕。
4. Settings → Pages → Build and deployment → Source 選 **GitHub Actions**；啟用 Actions。`github-pages` environment 不要設定 required reviewers，才能維持全自動發布。若 GitHub 帳號／組織政策要求部署批准，需由管理員調整。
5. Actions → **Collect, check and publish** → Run workflow。部署成功後，網址出現在工作流程與 Pages 設定頁。`SITE_URL` 由 configure-pages 自動提供，支援 `https://OWNER.github.io/REPO/` 子路徑。

尚無金鑰時可在本機收集／建置；Actions 會清楚失敗並要求設定金鑰，避免把含新聞全文的未加密狀態上傳。

設定 Secret 後，可手動執行 Actions → **Tests** → Run workflow 驗證金鑰與目前設定模型的實際生成。這項人工維運測試只傳測試文字，最多一次請求、128 個輸出 tokens，不重試、不切換模型、不記錄金鑰或回應全文，也不發布網站。此測試請求另計於平台配額，未寫入正式營運資料庫的每日計數；勿重複執行。PR 測試不呼叫 API。

## 本機執行

Python 3.11+（建議 3.12）。核心收集、AI HTTP、建置與測試只用標準函式庫。Windows 建議使用 `python -X utf8`，避免終端機編碼影響顯示。

```powershell
# 無金鑰也能收集真實新聞，AI 顯示待設定
python -X utf8 -m observatory run

# 只建置，不連網、不呼叫 AI
python -X utf8 -m observatory build

# 本機預覽，請透過 HTTP 開啟；直接 file:// 會無法 fetch JSON
python -m http.server 8765 --bind 127.0.0.1 --directory dist

# 所有回歸測試（加密測試需下列依賴）
python -m pip install -r requirements-state.txt
python -X utf8 -m unittest discover -s tests -v
python scripts/check_site.py dist
node --check web/app.js

# 正式收集器重新驗證所有已設定 feed，含停用候選，公開結果不含全文
python -X utf8 -m observatory probe --out docs/live-probes
```

本機使用 Gemini 時，透過環境變數設定金鑰，勿把值寫入命令歷史、程式碼或前端。`.env.example` 僅列變數名稱，程式不自動讀取 `.env`。GitHub 使用 Secrets 即可。

## 專案結構

```text
CHARTER.md                  十二條最高查核憲章
config.json                 模型、呼叫上限、頻率、容量及所有本地限制
sources.json                15 家指定媒體及官方影音頻道、啟停原因與權利備註
observatory/core.py         SQLite schema、雜湊、設定及運作紀錄
observatory/network.py      公開 HTTPS、robots、IP 綁定、主文擷取
observatory/collect.py      RSS/Atom/YouTube API、事件初步合併、版本與證據追蹤
observatory/ai.py           Provider 介面、Gemini REST、六代理、交叉檢驗與發布關卡
observatory/site.py         靜態頁面、SEO、公開資料與事件永久網址
prompts/                    A–F、第二輪、整合、擷取、反極化、Meta AI Prompt
web/                        無框架 HTML/CSS/JS 資產，無前端 API 金鑰
scripts/state_crypto.py     Actions 私有營運狀態加解密
scripts/screenshot.py       選用、受授權設定控制的 Playwright 標題區塊截圖
scripts/check_site.py       產物連結、語系與私有欄位檢查
tests/                      確定性回歸測試；測試替身只存在測試內
.github/workflows/          收集／續跑／部署與 PR 測試
.github/ISSUE_TEMPLATE/     錯誤回報／重查表單
docs/                       實測來源、驗證結果與功能限制
state/                      本機營運狀態（Git 忽略，勿公開）
dist/                       建置後可部署網站（Git 忽略）
```

## 自動收集、版本與查核

- 每小時 UTC 第 17、47 分由 Actions 執行。新聞每輪最多每來源 8 筆、全站 24 篇；YouTube 以資料庫時間判斷距上次嘗試至少一小時。這是受資源限制的抽樣收錄，並非全媒體、全文或全影音完整覆蓋。
- 標題＋主要內文正規化後 SHA-256。廣告、推薦區、導航、footer 等排除；使用 JSON-LD articleBody 或 article/main 主文，無可靠主文時保留 RSS，不能用整頁文字冒充主文。
- 相同連續內容不新增觀察；內容返回先前版本時重用快照，但保留新的觀察時間與差異。全文及完整 diff 留在加密營運狀態，公開改動類型與 hash。
- 新聞追蹤依收錄年齡：24 小時內每小時、2–3 天每 3 小時、4–7 天每 12 小時、8–30 天每天、31–90 天每週、之後每月；每輪最多追蹤 12 篇。執行延遲／工作上限可能造成缺漏。
- 初步事件合併要求同日期與高標題相似度；各媒體報導始終分別保存。這不是完整語意事件辨識，可能漏合併或誤合併，頁面有標示。
- 主張以文字、人物、分析對象、期間／地區／母體／條件及發言日期保守去重。精確吻合才重用，不以模糊語意相似度把不同期間或分母的主張混在一起。
- 第一輪 A–F 各自取得相同來源資料，不看到其他代理答案。程式輪流取各代理的候選網址、擷取後逐字核對引文；第二輪各代理看到第一輪結果與證據核對狀態；最後整合，不以票數判斷真假。
- 所有網頁、影片、代理輸出都視為不可信資料。模型沒有執行程式或任意工具的權限；候選 URL 僅允許公開 HTTPS，實際連線綁定已驗證的公開 IP，阻擋本機／私有位址與 DNS rebinding。
- 發布關卡要求可核對的證據鏈、第一手官方網域文件及明確理由；原始發言不能確認、來源不足或犯罪指控會保守降級。未解決分歧公開為「證據存在衝突」。原官方網域不是自動真實認證，引用吻合也不是邏輯正確的保證。
- 已知證據每 24 小時重新擷取，每輪最多 6 筆；內容或可用性改變會自動排隊重查。新聞修改也會重查。系統不能保證發現尚未被收錄或引用的新證據。
- 所有成功步驟可快取續跑；每輪最多 3 次新 API 請求，優先完成既有主張。遇到 429 立即停 AI 並冷卻，503／超時有限次重試，失敗請求也計入本地上限。
- 反極化分析另行呼叫，不參考查核結論；只接受來源中確實存在的必要引文。標題、記者敘述、原始發言分開。未取得原始發言時保持 null，不產生人物排行榜。

## 免費額度與實際處理能力

本地上限預設 **20 請求／美西日、150,000 tokens／日、4 RPM、每輪 3 次新請求**；這些是本地資源設定，**不是 Google 保證的免費額度**。實際上限須到 AI Studio 的 Rate limits 頁確認；不要提高到超出自己的免費專案配額。

一個完整主張需要 6＋6＋1＝13 次查核呼叫，另有每篇 1 次主張擷取及 1 次反極化分析。若一篇只有一個主張、沒有重試，合計約 15 次；會分多輪續跑。這是程式呼叫數推算，不是免費吞吐量實測。Token、實際配額、失敗、影片與證據缺漏可能讓主張跨日處理或無法判定。

**完成的正式查核結論仍為 0**：2026-12-02 的小型 Gemini JSON 生成測試成功，2026-12-03 首次雲端發布亦已執行真實初篩並保存未完成工作；尚未驗證完整六代理查核結論、每日可完成主張數、免費 RPD/RPM 或影音理解成功率。AI Studio 的配額頁當時回傳權限不足，未把本地限制當成平台保證。首次雲端收錄 24 篇，不代表可每天完整查核全台政治新聞。

目前選用 `gemini-3.5-flash-lite`，官方文件於 2026-11-30 確認有免費 input/output 層。免費 API 不啟用 Google Search grounding；模型建議網址並不等於有搜尋引擎。沒有找到原始文件就保留未定狀態。未來 OpenAI／Claude 可實作 `Provider` 介面，預設不呼叫其他廠商。

YouTube 直接理解介面已實作，但未以金鑰實測。預設僅分析前 3 分鐘，避免長片消耗整日 tokens；此範圍外的發言不會被冒充已分析。AI 節錄、人物辨識與時間位置都有誤差，不自動標為已驗證原話。原始播放器可查看完整影片，取得時間位置時嵌入前後各 60 秒範圍。

GitHub Pages／Actions 也有平台限制。使用 public repository 以免費方案為目標，不會自動購買儲存、提高預算或啟用付費。排程可能延遲或被略過，公開儲存庫長期無活動可能被 GitHub 停用排程；需在 Actions 重新啟用。容量達上限會停止收集／拒絕部署並保留歷史，需操作者處理容量，不能承諾永久零成本無限保存。

## 私有狀態、備份與公開透明

SQLite 包含來源主文、完整 diff、請求、原始模型回應及失敗紀錄，不得直接公開。Actions 使用 AES-256-GCM 及 scrypt，以 `GEMINI_API_KEY` 派生加密金鑰，保存加密 `state.enc`；金鑰不寫入檔案或 shell 參數。

每份加密 snapshot 都含完整歷史。工作流程只保留最近兩份完整 snapshot；更舊的重複 artifact 會移除，**不刪除最新資料庫中的任何新聞版本或查核歷史**。部署後同樣只保留最新 website build artifact，避免每 30 分鐘累積儲存費用。預設本機狀態與公開網站各 100 MB 上限。請另下載加密備份保存；artifact retention 設為 90 天，不能當永久備份。

先前成功運作後找不到狀態，或金鑰不同導致解密失敗，工作流程會停止，不能默默重設歷史或每日配額。**更換 Gemini 金鑰前，要先用舊金鑰解密備份，再用新金鑰重新加密並以受控維運流程恢復**；不可直接換掉 Secret 然後期待舊狀態可讀。禁止把解密後的 `state/` 提交到 Git。

公開網站提供 Prompt 模板、模型實際版本、執行時間、輸入 SHA-256、代理輸出、必要引文、證據核對結果、來源成功／失敗率與查核歷史；完整請求含受著作權保護的來源，故不公開逐字輸入全文。`data/api-attempts.json` 列出包括失敗／拒答的請求紀錄，原始失敗回應留在加密狀態。六個代理仍使用同一模型，可能共享偏誤。

## 錯誤回報、重新查核與緊急停止

- 訪客在網站的「回報與更正」開啟 GitHub Issues 表單，附主張 ID／永久網址與新證據。
- 建立 `recheck` label，由具有 write／maintain／admin 權限的管理員加上標籤；Actions 驗證 24 字元 ID 後自動重新排隊。也可 Run workflow 填 `recheck_claim_id`。這是防濫用的操作控制，非逐篇查核發布審核。
- 本機：`python -m observatory recheck --claim-id <24字元ID>`。
- 持續緊急停止：Repository variables 設定 **`PUBLICATION_PAUSED=true`**，再手動 Run workflow。新的 AI 查核與結論停止，保留既有網站結果並加上暫停提示。設回 `false` 後恢復。只勾選 Run workflow 的 pause 選項僅適用該輪。
- 需要立即停止整個站務時，可由儲存庫管理員停用 observe workflow 或 GitHub Pages。尚在進行中的工作不會因變數變更立刻中止；平台快取也可能讓橫幅延後可見。

## 截圖與內容使用

預設不公開全文、完整逐字稿或新聞截圖。必要節錄上限 120 字，完整文字與 diff 僅本機／加密保存。收集器每次動態檢查 robots，403、付費牆與限制不繞過。

截圖模組已實作 Playwright → 必要標題區塊 → WebP，需先確認來源的合法使用範圍，再將該來源 `screenshots_permitted=true` 及全域 `screenshots_enabled=true`。這不是程式自動判定授權。安裝選用依賴與 Chromium 後，每輪最多 2 張；預設尚未啟用或執行。Chrome 頁面停用 JS，截圖路由亦拒絕非公開 IP，原始影片不重新上傳。

```text
python -m pip install -e ".[screenshots]"
python -m playwright install chromium
python -m scripts.screenshot <article_id>
```

免費 Gemini 服務可能將輸入用於產品改進，操作者需確認 Google 服務條款、資料處理設定與來源使用限制。不可把未授權的完整來源轉載到網站，或擴大傳送到第三方 AI 的範圍。

## 已知限制

不是全媒體完整監測；另有 12 家指定媒體保持停用或待授權，不捏造可用端點。聯合新聞網候選 XML HTTP 200 但實際沒有新聞項目。主要政黨／行政院與政論節目尚未全部確認頻道 ID。模型候選網址檢索有限，PDF 與複雜動態官方文件可能無法解析。搜尋是免費瀏覽器本機 JSON 搜尋，尚無分片索引；大量歷史資料時需擴充。YouTube API、影音與完整六代理結論仍待實測。雲端 Actions／Pages 已成功部署，首頁與初篩頁已完成桌面視覺檢查；尚未完成手機實機 QA。

官方參考（開發時確認）：

- [Gemini 模型](https://aistudio.google.com/docs/models/gemini-3.5-flash-lite)
- [Gemini 價格](https://aistudio.google.com/docs/pricing#gemini-3.5-flash-lite)
- [Gemini 配額](https://aistudio.google.com/docs/rate-limits)
- [YouTube 影音理解](https://aistudio.google.com/docs/video-understanding#youtube)
- [YouTube 官方 API](https://developers.google.com/youtube/data/reference/rest/v3/channels/list)
- [GitHub Pages 限制](https://docs.github.com/en/pages/getting-started-with-github-pages/github-pages-limits)
- [GitHub 排程限制](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)

## 授權

本專案程式碼與自行撰寫的分析工具依 MIT LICENSE。新聞、影音、照片、引文與官方文件的著作權、授權及使用條件由原權利人保留；MIT 不涵蓋那些第三方內容。

## 人物分類

首頁提供「依人物查看」與人物篩選；`/people/` 可搜尋人物姓名，每位人物有獨立網址。人物頁依「發言者」「被指涉人物」「報導文字提及」與查核狀態篩選，事件頁提供人物連結；公開索引另存於 `/data/people.json`。

人物由現行初篩、關聯主張與具逐字依據的人物擷取建立，團體指控的對象不當作個人。已辨識名單可在其他新聞目前版本的標題／全文直接比對，保存必要節錄；歸屬不必等待事實查核。可能有同名或文字歧義，頁面有標示；同名人物尚未自動區分，別名不自動合併。新姓名會隨後續擷取逐步加入；首頁仍可選「尚待辨識人物」查看其餘報導。本功能不增加模型呼叫。


## 查核必要性初篩（新增）

六代理之前，現有 Gemini 擷取呼叫會同時回傳每項初篩，沒有新增一個額外分類呼叫。五類分流：

| 分類 | 處理 |
| --- | --- |
| 需要查核 | 具體且脈絡足夠的事實主張進入六代理佇列 |
| 一般報導，僅歸檔 | 單純行程、活動資訊等，保存人物歸屬與初篩依據，不建立待查主張；混合爭議事實必須拆出 |
| 非事實主張 | 純意見、價值、願景或未來承諾，不判定真假，可另做論述分析 |
| 需補充脈絡 | 原話、完整來源或期間／條件不足，保留節錄與缺漏理由，不當成免查 |
| 沿用既有查核 | 由程式精確比對主張、人物、分析對象、日期與適用條件，確認來源版本與證據未變且未過期，再連結既有查核版本 |

初篩不預判真假，不依媒體名聲、政黨或立場免查；混合評價與事實的句子需拆開。每項保存分類、原模型分類、理由、至多120字原文節錄、是否逐字核對、來源版本、模型、分類器版本、時間及沿用查核 ID。新聞中的政治人物引文仍是記者轉述；AI 影音引文未獨立核實時，保留「需補充脈絡」。

網站新增 `/screening/` 分類篩選頁，首頁卡片與事件頁顯示初篩；公開 `/data/screenings.json`、`/data/screenings.csv` 及 public.json 的 screenings。歷史批次保留，`is_current` 區分現行與舊紀錄；「尚未初篩」不是免查結論。

集中設定 `screening.max_items_per_article`（預設8項）及 `screening.reuse_max_age_hours`（預設24小時）。這是有限擷取，不保證涵蓋每篇全文全部語句；相同期間與條件才沿用，來源改版、證據失效、過期或主動重查不沿用。

重新初篩：`python -m observatory rescreen --article-id <24字元報導ID>`，再執行 run。舊分類不刪除，重新初篩完成前保留待處理。舊版資料庫會自動新增資料表，已擷取但無初篩的報導回到待初篩；不虛構補填分類。沒有 GEMINI_API_KEY 時，現有真實報導顯示尚未初篩。


### 初篩重點修正（2026-12-01）

優先辨識「對個人的具體事實指控」「對團體的具體事實指控」「對過往說法的澄清／否認」。單純辱罵、強烈批評、價值判斷仍是非事實主張，不能因語氣負面就送查。否認做過某行為，查核其涉及的爭議事實；只有「有沒有說過／原話是否被曲解」要求歷史發言比對。

初篩與公開 JSON／CSV 新增 `claim_type`、`claim_type_label`、`target`，網站可依事實類型篩選；指控對象無法從來源確認時保留待補脈絡。重複主張的身分比對包含指控／澄清類型與對象，不能把不同人的指控混成同一查核。

已分類的待查核主張，先處理已要求重查的案件，再優先上述三類，其他可驗證事實保留一般順位。這是既有來源與額度限制下的排序，不能保證發現所有尚未擷取的指控或澄清。

脈絡代理須對照當前澄清、被指稱的過往說法與實際找到的歷史原話。整合輸出對這類澄清必須提供 `history_comparison` 的已核對歷史證據 ID、比對理由與查證範圍；缺少時降為無法判定，不把「搜尋不到」當成「沒說過」。引文與推論的關聯仍需 AI 證據分析，不構成真實性的機械保證。

分類器升為 screening-v2。舊初篩歷史保留為類型待確認，回到待重新初篩，不替真實新聞補造指控對象或分類。


### 六類查證面向（2026-12-01）

初篩及查核流程新增六類，可作為主分類或重疊面向：

| 代碼 | 面向 | 必要核對 |
| --- | --- | --- |
| quotation_attribution | 引用與轉述 | 原話、發言者、時間場合、引用範圍 |
| statistics_comparison | 數據與比較 | 期間、單位、分母／母體、比較基準 |
| policy_procedure | 政策與程序狀態 | 權責機關、程序階段、生效時間、版本適用範圍 |
| historical_responsibility | 歷史事件與責任歸屬 | 時間線、具體行為、原始文件、責任推論限制 |
| media_context | 圖片與影片脈絡 | 原始來源、時地、完整內容／剪輯脈絡、來源核對限制 |
| causal_absolute | 因果與絕對化主張 | 斷言類型、替代解釋與混雜、因果證據、母體與涵蓋範圍 |

`claim_type` 保留主張性質；`verification_types` 是可重疊的六類標籤。例如團體補助金額的指控可保留 group_accusation 主分類，同時標註 statistics_comparison 與 policy_procedure，仍有指控優先順位。已要求重查的案件先處理，其次為個人指控、團體指控與過往說法澄清，再處理六類及其他事實。純意見不因包含數字或「全部」就變成事實主張。

六代理兩輪與整合均收到各面向的查證要求，未增加模型呼叫輪數。整合輸出 `verification_reviews` 保存每面向的核對項目、證據 ID、分析、限制及充分性提案。確定性結論若缺少任一要求面向、可核對且列入最終引用的證據、必要項目或限制，發布關卡會保守降為無法判定；不要求不足案件捏造完整結論。模型的 sufficient=true 不是程式對事實真實性的認證。

網站可依主分類或重疊面向篩選；事件頁顯示各面向分析及限制。JSON schema_version 升為3，screenings 公開 verification_types／verification_type_labels 陣列；CSV 中陣列以 JSON 字串編碼。來源與查核歷史保留。

影像來源與脈絡查核不等同像素、EXIF或深偽鑑識。現有免費流程以已取得的文字、metadata及設定範圍內的影音分析為限；缺少原始影像或獨立材料時保持未定，不宣稱已完成影像鑑識。因果不以相關性代替，全稱斷言不以少數例子或搜尋不到代替完整範圍證據。

分類器升為 screening-v3；舊紀錄不自動補造六類標籤，重新排入初篩。新增面向也納入主張身分及查核提示快取，避免把未完成新增查證要求的舊結果直接視為已完成。API 上限與待處理佇列維持原設定，多面向可能因 Token 額度跨日續跑。


### 一般新聞人物歸屬（2026-12-04）

人物歸屬獨立於事實查核：新增一般行程／活動資訊 routine_report（僅歸檔），與 non_factual（純意見）分開；混合指控、澄清或六類查證面向不能略過。純意見初篩保留發言者，同一次擷取可透過 people 陣列辨識其他被提及人物。姓名、逐字必要節錄、來源範圍與版本綁定保存於 person_mentions；已辨識姓名可在其他新聞目前版本的全文直接比對，不增加 Gemini 呼叫，也不建立待查主張。新姓名仍須等待有來源依據的結構化擷取；不猜測別名、同名身分或發言關係。

人物頁提供初篩處理篩選：僅歸檔（本次有限初篩未擷取到可查核主張）、含可查核主張、需補充脈絡、已歸屬但尚待初篩。既有指控、澄清及六類事實面向維持原有查核流程與優先順序。來源內容更新後，舊人物歸屬保留於營運資料，不作為新版本的現行歸屬。公開必要節錄與版本雜湊，全文仍不公開。


### 歷史新聞補處理（2026-12-04）

升級後第一次 run 會在收集新資料前固定歷史範圍，已有效完成v4初篩者可沿用，其餘進入加密保存的 historical_backfill 佇列。批次 Gemini 請求同時辨識人物與新聞級分流，最多10篇、正文合計12000字、每篇最多6000字；每輪最多3批，維持原模型、每日20請求／150000 tokens及每輪3請求上限，額度不足由既有排程續跑。來源摘要、影音或截斷文字不得據此直接歸檔。

完整新聞分為一般資訊或純意見者，接回原初篩保存分類、理由及逐字節錄並直接歸檔；有待查事實者僅保存新聞級分流，仍等待主張擷取與六代理。既有現行待查事實不因補歸屬被改成免查。模型輸出缺篇或版本錯誤時拒絕該批，依請求上限重試較小批；新聞級節錄不符時改用實際標題作來源節錄、降為需補充脈絡，不直接歸檔。人物候選另回原文定位，非自然人或無法核對姓名的候選不建立歸屬，不丟棄其他已核對人物。重複證據錯誤保留需另行檢視，不冒稱完成。

首頁與查核初篩頁公開歷史補處理進度，public.json 提供 article_triage、status.backfill 與人物歸屬依據。新新聞不會無限擴大這次歷史範圍。`python -m observatory backfill` 可只續跑該歷史佇列，不額外收集新新聞；GitHub Actions 手動輸入 backfill_only=true 使用相同加密還原／保存與網站發布流程。

發布會以 upload-pages-artifact 回傳的 artifact_id，經 GitHub REST 驗證本輪 run ID 與 commit，再使用既有 Pages／OIDC 權限部署；避免產物剛上傳後列舉結果延遲造成找不到網站產物。補處理可重驗先前已接收的有效回應，成功採用者僅結算一次實際用量，請求次數不歸零；HTTP失敗的未知用量仍保守保留。
