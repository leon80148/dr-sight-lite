"""Fundus assessment sections and conservative parsing of final answers."""
import json
import re


ASSESSMENTS = (
    ("image_quality", "影像品質與可評估範圍",
     "Assess focus, exposure, field of view, and visibility of the optic disc and macula. "
     "State which structures cannot be assessed. Do not infer image laterality."),
    ("dr_evidence", "DR 徵象與分級依據",
     "Describe visible diabetic retinopathy signs and their image locations: microaneurysms, "
     "hemorrhages, hard exudates, cotton wool spots, venous beading, IRMA, and neovascularization. "
     "Explain which visible signs support a DR grade, and which are not assessable. "
     "Do not invent counts or quadrants. Do not exclude diabetic macular edema from a color photo."),
    ("optic_disc", "視神經盤與青光眼相關線索",
     "Describe optic disc margins, color, neuroretinal rim, cupping, and disc hemorrhage if visible. "
     "Consider suspicious cupping, pallor or edema only with supporting visible signs. "
     "Do not invent a cup-to-disc ratio or diagnose or exclude glaucoma from this photo alone."),
    ("macula", "黃斑與黃斑部疾病線索",
     "Describe the macula: visible drusen, pigmentary change, atrophy, exudates, hemorrhage, "
     "or epiretinal membrane signs. Consider macular degeneration or other macular disease only "
     "with supporting visible findings. Do not diagnose or exclude macular edema without OCT."),
    ("vessels", "視網膜血管與阻塞／高血壓相關線索",
     "Describe visible vessel caliber, tortuosity, arteriovenous crossings, vascular distribution "
     "of hemorrhages, and any occlusion-related signs. Consider vascular occlusion or hypertensive "
     "retinopathy only with visible supporting findings. Do not infer blood pressure or systemic disease."),
    ("other_retina", "其他視網膜異常與鑑別診斷",
     "Assess visible retinal areas for findings beyond diabetic retinopathy: myopic or degenerative "
     "changes, scars, pigment abnormalities, retinal elevation or breaks, and other retinal lesions. "
     "List possible non-DR diagnoses only with their visible supporting evidence. "
     "Do not claim unseen peripheral retina is normal. Do not diagnose cataract from this fundus photo."),
)

STATUS_NAMES = {
    "documented": "已取得結構化描述，待醫師覆核",
    "not_assessable": "模型表示無法評估",
    "unstructured": "未完成分項評估：僅取得未結構化回答",
    "insufficient": "未完成分項評估：回答資訊不足",
    "format_error": "未取得可辨識的最終回答",
    "truncated": "輸出截斷，分項評估未完成",
    "error": "此項模型執行失敗",
    "not_assessed": "本次未執行此項評估",
}

def final_answer(raw):
    """Ignore all reasoning, including incomplete reasoning and incomplete answer tags."""
    final = re.sub(r"<think>.*?</think>", "", raw, flags=re.S | re.I)
    if re.search(r"<think>", final, re.I):
        return ""
    answers = re.findall(r"<answer>(.*?)</answer>", final, flags=re.S | re.I)
    if answers:
        return answers[-1].strip()
    if re.search(r"</?answer>", final, re.I):
        return ""
    return final.strip()


def parse_assessment(raw, truncated=False):
    answer = final_answer(raw)
    result = dict(status="insufficient", response=answer, raw_output=raw,
                  assessment="unspecified", findings=[], possible_conditions=[], limitations=[])
    if truncated:
        result["status"] = "truncated"
        return result
    if not answer:
        result["status"] = "format_error"
        return result
    decoder = json.JSONDecoder()
    objects = []
    for match in re.finditer(r"\{", answer):
        try:
            obj, _ = decoder.raw_decode(answer[match.start():])
            if isinstance(obj, dict) and "assessment" in obj:
                objects.append(obj)
        except json.JSONDecodeError:
            pass
    if not objects:
        if answer.strip().rstrip(".").lower() not in {"yes", "no", "normal", "unknown", "uncertain"}:
            result["status"] = "unstructured"
        return result
    obj = objects[-1]
    assessment = obj.get("assessment")
    findings, conditions, limitations = (obj.get(key) for key in ("findings", "possible_conditions", "limitations"))
    if (not isinstance(assessment, str) or assessment not in {"visible_findings", "no_obvious_abnormality", "not_assessable"}
            or not isinstance(findings, list) or not all(isinstance(x, str) for x in findings)
            or not isinstance(limitations, list) or not all(isinstance(x, str) for x in limitations)
            or not isinstance(conditions, list) or not all(
                isinstance(x, dict) and isinstance(x.get("condition"), str)
                and isinstance(x.get("evidence"), str) for x in conditions)):
        result["status"] = "unstructured"
        return result
    findings = [x.strip() for x in findings if x.strip()]
    limitations = [x.strip() for x in limitations if x.strip()]
    conditions = [dict(condition=x["condition"].strip(), evidence=x["evidence"].strip())
                  for x in conditions if x["condition"].strip()]
    result.update(assessment=assessment, findings=findings, possible_conditions=conditions, limitations=limitations)
    if assessment == "not_assessable":
        result["status"] = "not_assessable"
    elif findings and all(x["evidence"] for x in conditions):
        result["status"] = "documented"
    # Valid JSON without any observations is still not a documented assessment.
    return result


def assessment_coverage(sections):
    documented = [key for key, _, _ in ASSESSMENTS if sections.get(key, {}).get("status") == "documented"]
    missing = [key for key, _, _ in ASSESSMENTS if key not in documented]
    return dict(documented=len(documented), total=len(ASSESSMENTS), missing=missing,
                status="complete" if not missing else "partial")
