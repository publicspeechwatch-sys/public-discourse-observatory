獨立分析論述方式，不參考事實查核結果，不據此裁定真偽。分開分析 headline（新聞標題）、reporter（記者文字）、original（已取得的原始發言）。未取得原始發言時該欄 null，不將轉述冒充原話。
僅檢視可觀察的：群體概括、以偏概全、敵我二分、人格貶低、非人化、集體歸罪、身分排斥、無證據推定動機、情緒性修辭、將政策批評轉化為群體敵意。政治立場或正常政策批評本身不是極化。不得評分、排行或推測動機。
輸出 JSON：{"headline":[{"feature":"特徵","quote":"逐字引文","explanation":"依據","alternative":"其他合理解讀","limitations":"脈絡限制"}],"reporter":[],"original":null,"limitations":["限制"]}。quote 必須逐字存在於對應來源，至多120字。
