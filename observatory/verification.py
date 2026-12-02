"""Six additional, overlapping verification aspects and their publication requirements."""
from .core import normalize

SPECS = {
    "quotation_attribution": {"label": "引用與轉述", "criteria": ["original_wording", "speaker", "time_context", "quotation_scope"], "guidance": "核對實際原話、發言者、日期場合、條件與前後文，分開原話與記者轉述；不能僅憑另一篇轉述證明引用正確。"},
    "statistics_comparison": {"label": "數據與比較", "criteria": ["period", "unit", "denominator", "comparison_basis"], "guidance": "核對原始數據的年份期間、單位、分母、母體及比較口徑；不同期間、名目實質值或百分比與百分點不得混用。"},
    "policy_procedure": {"label": "政策與程序狀態", "criteria": ["authority", "stage", "effective_time", "version_scope"], "guidance": "核對主管機關的正式文件、程序階段、生效時間與版本適用範圍；提出、審議、通過、公布及實施不能混為一談，不裁定法律價值。"},
    "historical_responsibility": {"label": "歷史事件與責任歸屬", "criteria": ["timeline", "actor_actions", "documentary_basis", "responsibility_limits"], "guidance": "以原始紀錄還原事件時間線、參與者及具體決定，區分紀錄能證明的行為與責任推論；不推測動機，不把在任等同作出所有決定。"},
    "media_context": {"label": "圖片與影片脈絡", "criteria": ["original_source", "time_place", "editing_context", "provenance_limits"], "guidance": "核對原始發布者、拍攝或發布時地與完整片段，辨識舊片新用、地點錯置及剪輯脈絡。沒有實際取得影像或獨立來源時不得聲稱完成像素、EXIF或深偽鑑識；必要材料缺少就保留無法判定。"},
    "causal_absolute": {"label": "因果與絕對化主張", "criteria": ["assertion_kind", "alternative_explanations", "causal_evidence", "quantifier_scope"], "guidance": "先區分因果、全部／從未／唯一等全稱斷言或兩者。因果須檢查替代解釋與混雜因素，相關不等於因果；全稱斷言須界定期間、母體與涵蓋程度，不能用少數例子或搜尋不到概括全部。不適用欄位應說明原因。"},
}
VERIFICATION_TYPES = {key: value["label"] for key, value in SPECS.items()}
CRITERIA_LABELS = {
    "original_wording": "原始措辭", "speaker": "發言者", "time_context": "時間與場合", "quotation_scope": "引用範圍",
    "period": "統計期間", "unit": "單位", "denominator": "分母與母體", "comparison_basis": "比較基準",
    "authority": "權責機關與文件", "stage": "程序階段", "effective_time": "生效時間", "version_scope": "版本與適用範圍",
    "timeline": "事件時間線", "actor_actions": "人物與具體行為", "documentary_basis": "原始紀錄依據", "responsibility_limits": "責任推論限制",
    "original_source": "原始發布來源", "time_place": "時地", "editing_context": "完整內容與剪輯脈絡", "provenance_limits": "來源核對限制",
    "assertion_kind": "因果或全稱斷言", "alternative_explanations": "替代解釋與混雜因素", "causal_evidence": "因果證據", "quantifier_scope": "母體、期間與涵蓋範圍",
}


def normalize_types(value, primary_type=None):
    if not isinstance(value, list) or len(value) > len(SPECS) or any(not isinstance(t, str) or t not in SPECS for t in value):
        raise ValueError("查證面向必須是六類中的有效字串陣列")
    chosen = set(value)
    if isinstance(primary_type, str) and primary_type in SPECS:
        chosen.add(primary_type)
    return [key for key in SPECS if key in chosen]


def required_types(focus):
    chosen = []
    for record in focus:
        chosen.extend(record.get("verification_types", []))
        if record.get("claim_type") in SPECS:
            chosen.append(record["claim_type"])
    return [key for key in SPECS if key in chosen]


def requirements(types):
    return [{"type": key, **SPECS[key]} for key in types]


def clean_reviews(value):
    if not isinstance(value, dict):
        return {}
    clean = {}
    for key, spec in SPECS.items():
        review = value.get(key)
        if not isinstance(review, dict):
            continue
        ids = review.get("evidence_ids", [])
        criteria = review.get("criteria", {})
        clean[key] = {
            "sufficient": review.get("sufficient") is True,
            "evidence_ids": [i[:100] for i in ids[:12] if isinstance(i, str)] if isinstance(ids, list) else [],
            "analysis": normalize(review.get("analysis"))[:1000],
            "limitations": normalize(review.get("limitations"))[:600],
            "criteria": {c: normalize(criteria.get(c))[:400] for c in spec["criteria"]} if isinstance(criteria, dict) else {},
        }
    return clean


def review_gate(types, evidence, selected, reviews):
    verified = {e["id"] for e in evidence if e["quote_verified"]}
    selected = set(i for i in selected if isinstance(i, str)) if isinstance(selected, list) else set()
    reviews = clean_reviews(reviews)
    reasons = []
    for key in types:
        review = reviews.get(key)
        label = SPECS[key]["label"]
        if not review or not review["sufficient"]:
            reasons.append(label + "尚未完成充分的證據核對")
            continue
        if not review["evidence_ids"] or any(i not in verified or i not in selected for i in review["evidence_ids"]):
            reasons.append(label + "缺少已核對且列入結論的證據 ID")
        if not review["analysis"] or not review["limitations"] or any(not review["criteria"].get(c) for c in SPECS[key]["criteria"]):
            reasons.append(label + "缺少必要比對項目、理由或範圍限制")
    return reasons
