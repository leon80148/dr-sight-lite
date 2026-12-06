"""One-pass comprehensive reporting via installed, loopback-only Ollama models."""
import base64
import io
import json
import time
from datetime import datetime, timezone

import requests

from .assessments import ASSESSMENTS, assessment_coverage, final_answer, parse_assessment
from .models import parse_answer

OLLAMA_URL = "http://127.0.0.1:11434"
MAX_OUTPUT_TOKENS = 1536

STRINGS = dict(type="array", items=dict(type="string"), maxItems=2)
SECTION_SCHEMA = dict(type="object", additionalProperties=False, properties=dict(
    assessment=dict(type="string", enum=["visible_findings", "no_obvious_abnormality", "not_assessable"]),
    findings=STRINGS,
    possible_conditions=dict(type="array", maxItems=2, items=dict(type="object", additionalProperties=False,
        properties=dict(condition=dict(type="string"), evidence=dict(type="string")), required=["condition", "evidence"])),
    limitations=STRINGS), required=["assessment", "findings", "possible_conditions", "limitations"])
REPORT_SCHEMA = dict(type="object", additionalProperties=False, properties=dict(
    assessments=dict(type="object", additionalProperties=False,
                     properties={key: SECTION_SCHEMA for key, _, _ in ASSESSMENTS},
                     required=[key for key, _, _ in ASSESSMENTS]),
    grading_evidence=dict(type="object", additionalProperties=False, properties=dict(
        pdr_sign=dict(type="string", enum=["neovascularization", "preretinal_or_vitreous_hemorrhage",
                                          "not_demonstrated", "not_assessable"]),
        severe_npdr_sign=dict(type="string", enum=["hemorrhages_4_quadrants", "venous_beading_2_quadrants",
                                                  "irma_1_quadrant", "not_demonstrated", "not_assessable"]),
        location=dict(type="string")), required=["pdr_sign", "severe_npdr_sign", "location"]),
    dr_grade=dict(type="string", enum=["0", "1", "2", "3", "4", "ungradable", "uncertain"]),
    summary=dict(type="string")),
                     required=["dr_grade", "grading_evidence", "summary", "assessments"])

REPORT_PROMPT = '''Review this color fundus photograph for research. In ONE response assess all six sections below.
Return only the requested JSON schema. Write findings, evidence, summary and limitations in Traditional Chinese.
Keep each section to 1-2 SHORT observations. Describe actual visible features with locations if discernible.
Separate observations from candidate diagnoses. Each candidate MUST have a supporting visible sign.
Use empty possible_conditions when no specific alternative diagnosis is supported. Do not list every disease.
Never invent counts, measurements, anatomical quadrants, patient history or unseen peripheral findings.
If evidence is insufficient, use not_assessable and state WHY in limitations.
Every section must have at least one specific observation OR one specific reason it cannot be assessed.
Unmentioned does NOT mean normal. First describe the six sections, then decide the grade from those observations.
For dr_grade choose 0=no apparent DR, 1=mild NPDR, 2=moderate NPDR, 3=severe NPDR, 4=PDR,
ungradable=quality prevents grading, uncertain=insufficient evidence. Give the supporting signs in dr_evidence.
Grade 0 requires no visible DR signs. Grade 1 means MICROANEURYSMS ONLY: visible retinal hemorrhages,
hard exudates or cotton wool spots are incompatible with grade 1. Grade 2 means more than microaneurysms
alone but insufficient signs for grade 3 or 4. Never call a case mild if you describe retinal hemorrhages.
Grade 3 requires severe NPDR 4-2-1 criteria (extensive hemorrhages in all 4 quadrants, venous beading in
at least 2 quadrants, or prominent IRMA in at least 1 quadrant) without PDR. Grade 4 requires visible
neovascularization or preretinal/vitreous hemorrhage. Do not upgrade for hard exudates alone.
Record grading_evidence pdr_sign, severe_npdr_sign and location; use not_assessable if not demonstrable.
Do not diagnose/exclude glaucoma from this photo alone, or diagnose/exclude macular edema without OCT.
Do not diagnose cataract or systemic hypertension from the photo. No treatment or referral instructions.
Sections:
'''+"\n".join(f"{key}: {task}" for key, _, task in ASSESSMENTS)+'''
The root object contains assessments (the SIX section keys above), grading_evidence, dr_grade and summary.
Each section contains assessment, findings (short observations), possible_conditions (condition + evidence),
and limitations (specific unassessable features). Do not copy a template; examine each structure in the image.
grading_evidence contains pdr_sign, severe_npdr_sign and location, as specified by the JSON schema.
Use visible_findings, no_obvious_abnormality or not_assessable for each assessment value.
'''


def _session():
    session = requests.Session()
    session.trust_env = False  # Never route an image through a configured HTTP proxy.
    return session


def available_models():
    try:
        with _session() as session:
            response = session.get(OLLAMA_URL+"/api/tags", timeout=3, allow_redirects=False)
            response.raise_for_status()
            return [model for model in response.json().get("models", []) if "vision" in model.get("capabilities", [])
                    and "cloud" not in model.get("capabilities", []) and "cloud" not in model.get("name", "").lower()
                    and not model.get("remote_host") and not model.get("remote_model")]
    except (requests.RequestException, ValueError):
        return []


def warm_model(model):
    installed = {item["name"] for item in available_models()}
    selected = model if model in installed else model+":latest"
    if selected not in installed:
        raise ValueError("本地視覺模型未安裝或 Ollama 未啟動。")
    with _session() as session:
        response = session.post(OLLAMA_URL+"/api/generate", json=dict(
            model=selected, prompt="", stream=False, keep_alive=_keep_alive(session, selected), options=dict(num_ctx=8192)),
            timeout=(5, 180), allow_redirects=False)
        response.raise_for_status()
    return f"{selected} 已預載，可直接分析；一般閒置 10 分鐘後釋放，既有較長保留時間不縮短。"


def _keep_alive(session, model):
    """Keep our model warm without shortening an existing application's longer residency."""
    try:
        resident = session.get(OLLAMA_URL+"/api/ps", timeout=5, allow_redirects=False)
        resident.raise_for_status()
        for item in resident.json().get("models", []):
            if item.get("name") == model and item.get("expires_at"):
                expiry = datetime.fromisoformat(item["expires_at"].replace("Z", "+00:00"))
                if expiry.year >= 2100:
                    return -1
                return max(600, int((expiry-datetime.now(timezone.utc)).total_seconds())+1)
    except (requests.RequestException, ValueError, TypeError):
        pass
    return 600


def parse_report(raw, truncated=False):
    answer = parse_answer(raw) if not truncated else dict(
        status="truncated", dr_grade="uncertain", findings=[], summary="模型輸出截斷，不能採用自動分級。", raw_output=raw)
    sections = {}
    obj = {}
    try:
        obj = json.loads(final_answer(raw)) if not truncated else {}
        payload = obj.get("assessments", {}) if isinstance(obj, dict) else {}
        if not isinstance(payload, dict):
            payload = {}
    except (ValueError, TypeError):
        payload = {}
    for key, title, _ in ASSESSMENTS:
        if key in payload:
            section = parse_assessment(json.dumps(payload[key], ensure_ascii=False))
        else:
            section = dict(status="truncated" if truncated else "format_error", response="", findings=[],
                           possible_conditions=[], limitations=[])
        section.update(title=title)
        sections[key] = section
    answer.update(assessments=sections, coverage=assessment_coverage(sections), truncated=truncated)
    evidence = obj.get("grading_evidence", {}) if isinstance(obj, dict) else {}
    evidence = evidence if isinstance(evidence, dict) else {}
    answer["grading_evidence"] = evidence
    answer["grading_validation"] = []
    grade = answer["dr_grade"]
    location = evidence.get("location")
    has_location = isinstance(location, str) and bool(location.strip())
    pdr_sign, severe_sign = evidence.get("pdr_sign"), evidence.get("severe_npdr_sign")
    if grade == "4" and (not isinstance(pdr_sign, str) or pdr_sign not in {
            "neovascularization", "preretinal_or_vitreous_hemorrhage"} or not has_location):
        answer["grading_validation"].append("模型提出 PDR，但未提供對應的增殖性徵象與位置；自動分級改列不確定。")
    if grade == "3" and (not isinstance(severe_sign, str) or severe_sign not in {
            "hemorrhages_4_quadrants", "venous_beading_2_quadrants", "irma_1_quadrant"}
            or not has_location):
        answer["grading_validation"].append("模型提出 Severe NPDR，但未提供可核對的 4-2-1 徵象與範圍；自動分級改列不確定。")
    if answer["grading_validation"]:
        answer.update(model_proposed_grade=grade, dr_grade="uncertain")
    answer["findings"] = list(sections["dr_evidence"].get("findings", []))
    answer["report_status"] = (answer["coverage"]["status"]
                               if answer["status"] == "complete" and not answer["grading_validation"] else "partial")
    return answer


def describe_local(image, model):
    installed = {item["name"]: item for item in available_models()}
    # Only use an explicitly installed local model; never download or invoke a cloud model implicitly.
    selected = model if model in installed else model+":latest"
    if selected not in installed:
        raise ValueError("指定的本地視覺模型未安裝或 Ollama 未啟動；請在介面選擇已安裝模型。")
    start = time.monotonic()
    preview = image.copy()
    preview.thumbnail((1280, 1280))
    stream = io.BytesIO()
    preview.save(stream, format="PNG")
    with _session() as session:
        metadata = session.post(OLLAMA_URL+"/api/show", json=dict(model=selected), timeout=10, allow_redirects=False)
        metadata.raise_for_status()
        info = metadata.json()
        if info.get("remote_host") or info.get("remote_model"):
            raise ValueError("僅允許本地模型，不使用遠端或 cloud 模型。")
        request = dict(model=selected, messages=[dict(role="user", content=REPORT_PROMPT,
            images=[base64.b64encode(stream.getvalue()).decode("ascii")])], format=REPORT_SCHEMA,
            stream=False, think=False, options=dict(temperature=0, num_ctx=8192, num_predict=MAX_OUTPUT_TOKENS))
        request["keep_alive"] = _keep_alive(session, selected)
        response = session.post(OLLAMA_URL+"/api/chat", json=request, timeout=(5, 180), allow_redirects=False)
        response.raise_for_status()
        payload = response.json()
    raw = payload.get("message", {}).get("content") or ""
    truncated = payload.get("done_reason") == "length" or not payload.get("done", False)
    result = parse_report(raw, truncated)
    result.update(backend="ollama", model_id=selected, model_digest=installed[selected]["digest"],
                  seconds=round(time.monotonic()-start, 2), mode=installed[selected].get("details", {}).get("quantization_level", "unknown"),
                  input_size=list(preview.size), prompt=REPORT_PROMPT,
                  generation=dict(generated_tokens=payload.get("eval_count"), max_new_tokens=MAX_OUTPUT_TOKENS,
                      done_reason=payload.get("done_reason"),
                      load_seconds=round(payload.get("load_duration", 0)/1e9, 3),
                      prompt_seconds=round(payload.get("prompt_eval_duration", 0)/1e9, 3),
                      cached_prompt_tokens=payload.get("prompt_eval_cached_count"),
                      output_seconds=round(payload.get("eval_duration", 0)/1e9, 3)))
    return result
