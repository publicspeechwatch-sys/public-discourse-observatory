# 資料來源實測紀錄

實測時間：2026-11-30T12:44:01.437Z（UTC）。HTTP 200 不等於已取得全文、授權或逐字稿。預設啟用三家新聞訂閱服務與七個官方 YouTube 頻道設定；YouTube 正式收集受 robots 限制，目前需 YOUTUBE_API_KEY。其餘保持停用並公開原因。

|來源|類型|啟用|技術觀察／限制|
|---|---|---|---|
|自由時報|news|是|官方首頁 HTTP 200；robots HTTP 200；端點 HTTP 200（XML 解析另見實測報告） 已確認官方訂閱服務；非商業、標明來源、僅公開必要節錄。|
|公視新聞|news|是|官方首頁 HTTP 200；robots HTTP 200；端點 HTTP 200（XML 解析另見實測報告） 已確認官方訂閱服務；非商業、標明來源、僅公開必要節錄。|
|聯合新聞網|news|否|官方首頁 HTTP 200；robots HTTP 200；端點 HTTP 200（XML 解析另見實測報告） 候選端點 HTTP 200，但正式 XML 解析為 0 則新聞；授權也待確認，維持停用。|
|中央社|news|是|官方首頁 HTTP 200；robots HTTP 200；端點 HTTP 200（XML 解析另見實測報告） 已確認官方訂閱服務；非商業、標明來源、僅公開必要節錄。|
|中時新聞網|news|否|官方首頁 HTTP 403；robots HTTP 200 官方首頁／robots 回應 403，不繞過限制。|
|民視新聞網|news|否|官方首頁 HTTP 403；robots HTTP 403 官方首頁／robots 回應 403，不繞過限制。|
|三立新聞網|news|否|官方首頁 HTTP 200；robots HTTP 200 本次未在官方首頁找到可確認且適用的 RSS；不代表該媒體不存在 RSS。|
|東森新聞|news|否|官方首頁 HTTP 200；robots HTTP 200 本次未在官方首頁找到可確認且適用的 RSS；不代表該媒體不存在 RSS。|
|ETtoday|news|否|官方首頁 HTTP 200；robots HTTP 200 本次未在官方首頁找到可確認且適用的 RSS；不代表該媒體不存在 RSS。|
|TVBS|news|否|官方首頁 HTTP 200；robots HTTP 200 本次未在官方首頁找到可確認且適用的 RSS；不代表該媒體不存在 RSS。|
|鏡新聞|news|否|官方首頁 HTTP 200；robots HTTP 200 本次未在官方首頁找到可確認且適用的 RSS；不代表該媒體不存在 RSS。|
|中天新聞|news|否|官方首頁 HTTP 200；robots HTTP 200；端點 HTTP 200（XML 解析另見實測報告） 端點可讀，但再利用範圍待確認。|
|新頭殼|news|否|官網 RSS 目錄提供此連結；正式解析100筆；分類與再利用範圍仍待確認 先保留候選端點，不啟用收集。|
|壹電視|news|否|官方首頁 HTTP 200；robots HTTP 200；端點 HTTP 200（XML 解析另見實測報告） 端點可讀，但再利用範圍待確認。|
|風傳媒|news|否|官方首頁 HTTP 200；robots HTTP 200 本次未在官方首頁找到可確認且適用的 RSS；不代表該媒體不存在 RSS。|
|公視新聞網|youtube|是|官方 Atom HTTP 200；15 筆；頻道名稱 公視新聞網；正式收集器 robots 檢查：不允許 /feeds/videos.xml 官方 Atom 直接請求可讀，但正式收集器遵守 robots 後拒絕此路徑；目前請設定 YOUTUBE_API_KEY 使用官方 API。|
|TVBS NEWS|youtube|是|官方 Atom HTTP 200；15 筆；頻道名稱 TVBS NEWS；正式收集器 robots 檢查：不允許 /feeds/videos.xml 官方 Atom 直接請求可讀，但正式收集器遵守 robots 後拒絕此路徑；目前請設定 YOUTUBE_API_KEY 使用官方 API。|
|udn video|youtube|是|官方 Atom HTTP 200；15 筆；頻道名稱 udn video；正式收集器 robots 檢查：不允許 /feeds/videos.xml 官方 Atom 直接請求可讀，但正式收集器遵守 robots 後拒絕此路徑；目前請設定 YOUTUBE_API_KEY 使用官方 API。|
|三立新聞網 SETN|youtube|是|官方 Atom HTTP 200；15 筆；頻道名稱 三立新聞網SETN；正式收集器 robots 檢查：不允許 /feeds/videos.xml 官方 Atom 直接請求可讀，但正式收集器遵守 robots 後拒絕此路徑；目前請設定 YOUTUBE_API_KEY 使用官方 API。|
|總統府 presidentialoffice|youtube|是|官方 Atom HTTP 200；15 筆；頻道名稱 presidentialoffice；正式收集器 robots 檢查：不允許 /feeds/videos.xml 官方 Atom 直接請求可讀，但正式收集器遵守 robots 後拒絕此路徑；目前請設定 YOUTUBE_API_KEY 使用官方 API。|
|國會頻道|youtube|是|官方 Atom HTTP 200；15 筆；頻道名稱 國會頻道；正式收集器 robots 檢查：不允許 /feeds/videos.xml 官方 Atom 直接請求可讀，但正式收集器遵守 robots 後拒絕此路徑；目前請設定 YOUTUBE_API_KEY 使用官方 API。|
|立法院|youtube|是|官方 Atom HTTP 200；15 筆；頻道名稱 立法院；正式收集器 robots 檢查：不允許 /feeds/videos.xml 官方 Atom 直接請求可讀，但正式收集器遵守 robots 後拒絕此路徑；目前請設定 YOUTUBE_API_KEY 使用官方 API。|
|行政院|youtube|否|官方 FAQ 指向「行政院開麥啦-2」；本機首頁未取得有效內容，頻道 ID 尚待官方 API 確認。 官方 FAQ 指向「行政院開麥啦-2」；本機首頁未取得有效內容，頻道 ID 尚待官方 API 確認。|
|民主進步黨|youtube|否|官網連結 youtube.com/user/dppsng；尚未以官方 API 解析頻道 ID。 官網連結 youtube.com/user/dppsng；尚未以官方 API 解析頻道 ID。|
|中國國民黨|youtube|否|官網可讀；尚未確認穩定官方頻道 ID。 官網可讀；尚未確認穩定官方頻道 ID。|
|台灣民眾黨|youtube|否|官方網站 HTTP 403；不繞過限制，頻道 ID 待確認。 官方網站 HTTP 403；不繞過限制，頻道 ID 待確認。|

官方授權說明：

- [中央社 RSS](https://www.cna.com.tw/about/rss.aspx)
- [公視 RSS](https://about.pts.org.tw/rss/index.html)（搜尋索引可讀；本機此說明頁回應 502。首頁直接提供有效 feed。）
- [自由時報 RSS](https://service.ltn.com.tw/RSS)

完整端點、權利備註及停用原因見 sources.json；詳細 HTTP 觀察見 source-verification.json。來源 robots.txt 每次執行動態確認。尚未逐一確認主要政論節目與所有政治人物頻道，不冒充完整覆蓋。
