"""Pure-CPU ONNX inference suite for DR grading, multi-disease screening, and OD/macula localization."""
import json
import math
import time
from functools import lru_cache

import cv2
import numpy as np

from . import config as cfg
from .assessments import assessment_coverage

DR_LABELS = {
    0: ("0", "未見明顯糖尿病視網膜病變 (No Apparent DR)"),
    1: ("1", "輕度非增殖性糖尿病視網膜病變 (Mild NPDR)"),
    2: ("2", "中度非增殖性糖尿病視網膜病變 (Moderate NPDR)"),
    3: ("3", "重度非增殖性糖尿病視網膜病變 (Severe NPDR)"),
    4: ("4", "增殖性糖尿病視網膜病變 (PDR)"),
}

# Multi-disease labels aligned with ODIR-5K multi-label screening categories
DISEASE_META = [
    ("D", "糖尿病視網膜病變線索 (DR)", "dr_evidence"),
    ("G", "青光眼相關視神經盤線索", "optic_disc"),
    ("C", "屈光介質混濁／白內障相關影像線索", "image_quality"),
    ("A", "黃斑部退化／AMD 相關線索", "macula"),
    ("H", "高血壓性視網膜血管變化線索", "vessels"),
    ("M", "高度近視／近視性眼底變化線索", "other_retina"),
    ("O", "其他視網膜異常線索", "other_retina"),
]


def onnx_manifest() -> dict:
    path = cfg.ONNX_DIR / "manifest.json"
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def onnx_status() -> dict:
    d = cfg.ONNX_DIR
    files = {
        "lesions_seg": (d / "lesions_seg.onnx").exists(),
        "dr_grader": (d / "dr_grader.onnx").exists(),
        "multidisease": (d / "multidisease.onnx").exists(),
        "anatomy_loc": (d / "anatomy_loc.onnx").exists(),
    }
    return {
        "models": files,
        "seg_ready": files["lesions_seg"],
        "full_ready": files["lesions_seg"] and files["dr_grader"],
        "manifest": onnx_manifest(),
    }


@lru_cache(maxsize=8)
def _session(path_str: str):
    import onnxruntime as ort
    opts = ort.SessionOptions()
    opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    return ort.InferenceSession(path_str, sess_options=opts, providers=["CPUExecutionProvider"])


def _preprocess_square(square_rgb: np.ndarray, size: int) -> np.ndarray:
    resized = cv2.resize(square_rgb, (size, size), interpolation=cv2.INTER_AREA)
    arr = resized.astype(np.float32) / 255.0
    mean = np.array([0.485, 0.456, 0.406], dtype=np.float32)
    std = np.array([0.229, 0.224, 0.225], dtype=np.float32)
    arr = ((arr - mean) / std).transpose(2, 0, 1)[None, ...]
    return np.ascontiguousarray(arr)


def _softmax(x: np.ndarray) -> np.ndarray:
    e = np.exp(x - np.max(x))
    return e / np.maximum(e.sum(), 1e-12)


def _sigmoid(x: np.ndarray) -> np.ndarray:
    return 1.0 / (1.0 + np.exp(-np.clip(x, -30, 30)))


def _square_norm_to_orig(nx: float, ny: float, geometry: dict) -> tuple[float, float]:
    g = geometry
    sx = (g["right"] - g["left"]) / max(1, g["width"])
    sy = (g["bottom"] - g["top"]) / max(1, g["height"])
    res = float(g.get("resolution", 1024))
    px = nx * res
    py = ny * res
    ox = (px - g["px"]) * sx + g["left"]
    oy = (py - g["py"]) * sy + g["top"]
    ox = float(np.clip(ox, 0, g["original_width"]))
    oy = float(np.clip(oy, 0, g["original_height"]))
    return round(ox, 1), round(oy, 1)


def predict_anatomy(square_rgb: np.ndarray, geometry: dict) -> dict | None:
    path = cfg.ONNX_DIR / "anatomy_loc.onnx"
    if not path.exists():
        return None
    sess = _session(str(path))
    inp = sess.get_inputs()[0]
    size = int(inp.shape[2]) if isinstance(inp.shape[2], int) else 384
    tensor = _preprocess_square(square_rgb, size)
    coords = sess.run(None, {inp.name: tensor})[0][0]
    od_nx, od_ny, mac_nx, mac_ny = [float(np.clip(v, 0.0, 1.0)) for v in coords[:4]]
    od_x, od_y = _square_norm_to_orig(od_nx, od_ny, geometry)
    mac_x, mac_y = _square_norm_to_orig(mac_nx, mac_ny, geometry)
    dist_od_mac = math.hypot(od_x - mac_x, od_y - mac_y)
    # Typical OD-to-fovea distance is ~2.5 disc diameters
    disc_diam_est = max(20.0, dist_od_mac / 2.5)
    return {
        "optic_disc": [od_x, od_y],
        "macula": [mac_x, mac_y],
        "od_macula_px": round(dist_od_mac, 1),
        "disc_diameter_est_px": round(disc_diam_est, 1),
        "model": "anatomy_loc.onnx",
    }


def enrich_lesion_anatomy(lesions: list[dict], anatomy: dict | None, eye: str = "未指定") -> None:
    """Attach relative anatomical location labels (macular / peripapillary / quadrant) to lesions."""
    if not anatomy or not lesions:
        return
    od_x, od_y = anatomy["optic_disc"]
    mac_x, mac_y = anatomy["macula"]
    dd = max(20.0, float(anatomy["disc_diameter_est_px"]))
    for item in lesions:
        cx, cy = item["centroid"]
        d_mac = math.hypot(cx - mac_x, cy - mac_y) / dd
        d_od = math.hypot(cx - od_x, cy - od_y) / dd
        if d_mac <= 1.0:
            zone = "黃斑中心鄰近區（<=1 DD，建議留意水腫風險）"
        elif d_mac <= 2.0:
            zone = "黃斑周邊區（1–2 DD）"
        elif d_od <= 1.2:
            zone = "視神經盤周邊區"
        else:
            vert = "上方" if cy < mac_y else "下方"
            if eye == "右眼 OD":
                horiz = "鼻側" if cx > mac_x else "顳側"
            elif eye == "左眼 OS":
                horiz = "鼻側" if cx < mac_x else "顳側"
            else:
                horiz = "視盤側" if (cx - mac_x) * (od_x - mac_x) >= 0 else "遠視盤側"
            zone = f"{vert}{horiz}視網膜"
        item["anatomical_zone"] = zone
        item["macula_distance_dd"] = round(d_mac, 2)


def predict_dr(square_rgb: np.ndarray) -> dict | None:
    path = cfg.ONNX_DIR / "dr_grader.onnx"
    if not path.exists():
        return None
    sess = _session(str(path))
    inp = sess.get_inputs()[0]
    size = int(inp.shape[2]) if isinstance(inp.shape[2], int) else 384
    tensor = _preprocess_square(square_rgb, size)
    outputs = sess.run(None, {inp.name: tensor})
    logits = outputs[0][0]
    raw_probs = _softmax(logits[:5])
    # Apply optional clinic prior calibration (preserves raw_probabilities for auditability)
    cal = onnx_manifest().get("dr_grader", {}).get("clinic_calibration", {})
    mult = cal.get("class_multipliers")
    if isinstance(mult, list) and len(mult) == 5:
        probs = raw_probs * np.array(mult, dtype=np.float32)
        probs = probs / np.maximum(probs.sum(), 1e-12)
    else:
        probs = raw_probs
    pred_idx = int(np.argmax(probs))
    expected_score = float(np.sum(probs * np.arange(5)))
    # Optional 6th logit or 2nd output for quality/ungradable if present
    gradability_prob = None
    if len(outputs) > 1 and outputs[1].size >= 1:
        gradability_prob = float(_sigmoid(outputs[1].reshape(-1)[0]))
    elif logits.size >= 6:
        gradability_prob = float(_sigmoid(logits[5]))
    return {
        "grade_index": pred_idx,
        "dr_grade": str(pred_idx),
        "confidence": round(float(probs[pred_idx]), 4),
        "expected_severity": round(expected_score, 3),
        "probabilities": {str(i): round(float(probs[i]), 4) for i in range(5)},
        "raw_probabilities": {str(i): round(float(raw_probs[i]), 4) for i in range(5)},
        "calibrated": bool(mult),
        "gradable_probability": round(gradability_prob, 4) if gradability_prob is not None else None,
        "model": "dr_grader.onnx",
    }


def predict_multidisease(square_rgb: np.ndarray) -> dict | None:
    path = cfg.ONNX_DIR / "multidisease.onnx"
    if not path.exists():
        return None
    sess = _session(str(path))
    inp = sess.get_inputs()[0]
    size = int(inp.shape[2]) if isinstance(inp.shape[2], int) else 384
    tensor = _preprocess_square(square_rgb, size)
    logits = sess.run(None, {inp.name: tensor})[0][0]
    probs = _sigmoid(logits)
    manifest = onnx_manifest().get("multidisease", {})
    thresholds = manifest.get("thresholds", {})
    disabled = set(manifest.get("disabled_classes", []))
    scores = {}
    for idx, (code, label, section_key) in enumerate(DISEASE_META):
        if idx >= len(probs):
            break
        prob = round(float(probs[idx]), 4)
        thr = float(thresholds.get(code, 0.5))
        scores[code] = {
            "code": code,
            "name": label,
            "section": section_key,
            "probability": prob,
            "threshold": thr,
            "disabled": code in disabled,
            "flagged": (prob >= thr) and (code not in disabled),
        }
    return {"scores": scores, "model": "multidisease.onnx"}


def _section_obj(assessment: str, findings: list[str], conditions: list[dict] | None = None,
                 limitations: list[str] | None = None) -> dict:
    conditions = conditions or []
    limitations = limitations or []
    status = "not_assessable" if assessment == "not_assessable" else "documented"
    return {
        "status": status,
        "assessment": assessment,
        "findings": findings,
        "possible_conditions": conditions,
        "limitations": limitations,
        "response": "ONNX 結構化推論",
    }


def run_onnx_assessment(square_rgb: np.ndarray, geometry: dict, quality: dict,
                        lesions: list[dict], lesion_summary: list[dict], eye: str = "未指定") -> dict:
    """Run all available lightweight ONNX models and synthesize a clear 6-section structured report."""
    t0 = time.monotonic()
    anatomy = predict_anatomy(square_rgb, geometry)
    enrich_lesion_anatomy(lesions, anatomy, eye=eye)
    dr = predict_dr(square_rgb)
    md = predict_multidisease(square_rgb)

    if dr is None:
        return {
            "status": "skipped",
            "backend": "onnx",
            "model_id": "onnx-seg-only",
            "mode": "onnx-cpu",
            "dr_grade": "uncertain",
            "findings": [],
            "assessments": {},
            "anatomy": anatomy,
            "summary": "目前僅安裝病灶分割 ONNX 模型，尚未安裝 DR 分級 ONNX 模型；請醫師依原圖、病灶標記與放大圖判讀。",
            "seconds": round(time.monotonic() - t0, 3),
        }

    # --- 1. Image quality (combine synthetic gradability + calibrated real media-haze/cataract gate) ---
    q_warnings = list(quality.get("warnings", []))
    grad_prob = dr.get("gradable_probability")
    md_scores = (md or {}).get("scores", {})
    c_prob = float(md_scores.get("C", {}).get("probability", 0.0))
    cataract_flag = md_scores.get("C", {}).get("flagged", False)
    ungrad_c_thr = float(onnx_manifest().get("dr_grader", {}).get("clinic_calibration", {}).get("ungradable_c_threshold", 0.85))
    severe_haze_ungradable = c_prob >= ungrad_c_thr
    bright_val = quality.get("mean_brightness")
    metric_note = f"清晰度指標 {quality.get('focus_metric', '-')}" + (f"，平均亮度 {bright_val}" if bright_val is not None else "")
    if (grad_prob is not None and grad_prob < 0.35) or severe_haze_ungradable:
        q_assess = "not_assessable"
        if severe_haze_ungradable:
            q_findings = [f"影像嚴重霧化／屈光介質混濁（混濁指標 {c_prob:.0%}），無法可靠分級，建議重新拍攝或改以裂隙燈檢查。"]
        else:
            q_findings = [f"ONNX 品質模型評定影像可分級機率偏低（{grad_prob:.0%}），建議重拍或人工確認。"]
        q_limits = q_warnings or ["影像清晰度或介質透光不足，自動分級與病灶標記可信度下降。"]
    elif q_warnings or cataract_flag:
        q_assess = "visible_findings"
        q_findings = [f"影像量測：{metric_note}。"]
        if cataract_flag:
            q_findings.append(f"多疾病模型提示屈光介質混濁／霧化線索（分數 {md_scores['C']['probability']:.0%}），可能影響微細病灶辨識。")
        q_limits = q_warnings or ["單張彩照不能確診白內障，請搭配裂隙燈檢查。"]
    else:
        q_assess = "no_obvious_abnormality"
        q_findings = [f"影像清晰度與亮度在可判讀範圍（{metric_note}）。"]
        if anatomy:
            q_findings.append("可定位視神經盤與黃斑相對位置，中央後極部視野完整。")
        q_limits = ["未涵蓋周邊視網膜，周邊病變仍需散瞳檢查。"]

    # --- 2. DR evidence & grading ---
    by_code = {item["code"]: item for item in lesion_summary}
    detected_names = [f"{item['name']}（{item['count']} 區，{item['area_percent']}%）"
                      for item in lesion_summary if item.get("count", 0) > 0]
    dr_grade = dr["dr_grade"]
    if (grad_prob is not None and grad_prob < 0.35) or severe_haze_ungradable:
        dr_grade = "ungradable"
    dr_findings = [
        f"ONNX DR 分級模型評定為 {DR_LABELS[dr['grade_index']][1]}（最高類別機率 {dr['confidence']:.0%}，連續嚴重度估計 {dr['expected_severity']:.2f}/4.0）。"
    ]
    if detected_names:
        dr_findings.append("四類分割偵測到：" + "、".join(detected_names) + "。")
    else:
        dr_findings.append("四類病灶分割在目前閾值下未標出顯著連通區域。")

    dr_conditions = []
    if dr["grade_index"] >= 1:
        dr_conditions.append({
            "condition": f"疑似糖尿病視網膜病變 ({DR_LABELS[dr['grade_index']][1]})",
            "evidence": "DR 分級模型輸出" + (f"；分割見 {'、'.join([item['code'] for item in lesion_summary if item['count'] > 0])}" if detected_names else "；請對照原圖核對細微病變"),
        })
    dr_limits = ["分割模型未直接偵測新生血管、靜脈串珠與 IRMA，重度 NPDR 與 PDR 請醫師務必回看原圖確認。"]
    dr_assess = "visible_findings" if (dr["grade_index"] >= 1 or detected_names) else "no_obvious_abnormality"

    # Cross-check warning between DR grader and lesion segmentation
    flags = []
    total_lesions = sum(item.get("count", 0) for item in lesion_summary)
    if dr["grade_index"] == 0 and total_lesions >= 5:
        flags.append(f"DR 分級模型判為 Grade 0，但病灶分割標出 {total_lesions} 個疑似區域，請優先核對標註圖。")
    elif dr["grade_index"] >= 2 and total_lesions == 0:
        flags.append(f"DR 分級模型判為 Grade {dr['grade_index']}，但四類分割未標出病灶，請人工檢視原圖有無細微病變或假陽性。")

    # --- 3. Optic disc & glaucoma clues ---
    g_info = md_scores.get("G")
    od_findings, od_conds = [], []
    if anatomy:
        od_findings.append(f"已自動定位視神經盤中心（原圖座標 {anatomy['optic_disc'][0]:.0f}, {anatomy['optic_disc'][1]:.0f}）。")
    if g_info and g_info["flagged"]:
        od_assess = "visible_findings"
        od_findings.append(f"多疾病模型提示青光眼相關視盤特徵分數偏高（{g_info['probability']:.0%}，閾值 {g_info['threshold']:.0%}）。")
        od_conds.append({"condition": "疑似青光眼相關視神經盤變化（待眼科評估）", "evidence": f"多疾病視覺模型視盤線索分數 {g_info['probability']:.0%}"})
    elif g_info:
        od_assess = "no_obvious_abnormality"
        od_findings.append(f"多疾病模型未觸發青光眼視盤異常警示（分數 {g_info['probability']:.0%}）。")
    else:
        od_assess = "not_assessable"
        od_findings = ["未載入多疾病 ONNX 模型，視神經盤請醫師直接檢視原圖。"]
    od_limits = ["單張平面眼底照無法確診或排除青光眼，需結合眼壓、OCT 視神經纖維層與視野檢查。"]

    # --- 4. Macula & DME / AMD clues ---
    mac_lesions = [x for x in lesions if "黃斑" in x.get("anatomical_zone", "")]
    mac_ex = [x for x in mac_lesions if x["code"] == "EX"]
    a_info = md_scores.get("A")
    mac_findings, mac_conds = [], []
    if anatomy:
        mac_findings.append(f"已定位黃斑中心（原圖座標 {anatomy['macula'][0]:.0f}, {anatomy['macula'][1]:.0f}）。")
    if mac_ex:
        mac_findings.append(f"黃斑鄰近／周邊區偵測到 {len(mac_ex)} 處疑似硬性滲出物（EX），建議留意黃斑水腫（DME）風險。")
        mac_conds.append({"condition": "疑似糖尿病黃斑水腫 (DME) 風險（建議安排 OCT）", "evidence": f"黃斑周邊見 {len(mac_ex)} 處疑似硬性滲出物"})
    elif mac_lesions:
        mac_findings.append(f"黃斑周邊區偵測到 {len(mac_lesions)} 處疑似病灶區域，請回看放大圖核對。")
    if a_info and a_info["flagged"]:
        mac_findings.append(f"多疾病模型提示黃斑部退化／AMD 相關線索（分數 {a_info['probability']:.0%}）。")
        mac_conds.append({"condition": "疑似黃斑部退化／AMD 相關病變", "evidence": f"多疾病視覺模型黃斑線索分數 {a_info['probability']:.0%}"})
    elif not mac_lesions and a_info:
        mac_findings.append(f"黃斑周邊未見顯著分割病灶，AMD 線索分數未達警示閾值（{a_info['probability']:.0%}）。")
    if not mac_findings:
        mac_findings.append("未見特定黃斑病灶標記，仍請醫師檢視原圖黃斑中心反光與色澤。")
    mac_assess = "visible_findings" if (mac_lesions or (a_info and a_info["flagged"])) else "no_obvious_abnormality"
    mac_limits = ["彩色眼底照不能確診或排除黃斑水腫 (DME)，臨床懷疑時需以 OCT 確認。"]

    # --- 5. Vessels & hypertensive clues ---
    h_info = md_scores.get("H")
    v_findings, v_conds = [], []
    if h_info and h_info["flagged"]:
        v_assess = "visible_findings"
        v_findings.append(f"多疾病模型提示視網膜血管／高血壓相關變化線索（分數 {h_info['probability']:.0%}）。")
        v_conds.append({"condition": "疑似高血壓性或血管性視網膜變化", "evidence": f"多疾病視覺模型血管線索分數 {h_info['probability']:.0%}"})
    elif by_code.get("HE", {}).get("count", 0) > 0 or by_code.get("CWS", {}).get("count", 0) > 0:
        v_assess = "visible_findings"
        v_findings.append("影像可見出血或棉絮斑等微血管缺血／滲漏徵象，請醫師核對靜脈粗細與血管阻塞跡象。")
    elif h_info:
        v_assess = "no_obvious_abnormality"
        v_findings.append(f"多疾病模型未觸發高血壓性血管變化警示（分數 {h_info['probability']:.0%}）。")
    else:
        v_assess = "not_assessable"
        v_findings = ["未載入血管分類模型，請醫師直接檢視動靜脈交叉與血管管徑。"]
    v_limits = ["不能僅憑單張眼底照診斷全身性高血壓。"]

    # --- 6. Other retinal abnormalities ---
    m_info = md_scores.get("M")
    o_info = md_scores.get("O")
    other_findings, other_conds = [], []
    if m_info and m_info["flagged"]:
        other_findings.append(f"多疾病模型提示高度近視／近視性眼底特徵（分數 {m_info['probability']:.0%}）。")
        other_conds.append({"condition": "疑似高度近視性眼底變化", "evidence": f"多疾病視覺模型近視眼底分數 {m_info['probability']:.0%}"})
    if o_info and o_info["flagged"]:
        other_findings.append(f"多疾病模型提示其他非典型視網膜異常線索（分數 {o_info['probability']:.0%}），建議醫師仔細覆核全圖。")
        other_conds.append({"condition": "其他疑似視網膜異常（非 DR 類別）", "evidence": f"多疾病視覺模型其他異常分數 {o_info['probability']:.0%}"})
    if not other_findings:
        if m_info or o_info:
            other_findings.append("多疾病模型未觸發高度近視或其他顯著非 DR 眼底異常警示。")
            other_assess = "no_obvious_abnormality"
        else:
            other_findings.append("未載入多疾病 ONNX 模型，其他視網膜病變請醫師由原圖評估。")
            other_assess = "not_assessable"
    else:
        other_assess = "visible_findings"
    other_limits = ["AI 僅針對已訓練類別提供線索，無法涵蓋所有罕見眼底疾病或周邊裂孔／剝離。"]

    assessments = {
        "image_quality": _section_obj(q_assess, q_findings, [], q_limits),
        "dr_evidence": _section_obj(dr_assess, dr_findings, dr_conditions, dr_limits),
        "optic_disc": _section_obj(od_assess, od_findings, od_conds, od_limits),
        "macula": _section_obj(mac_assess, mac_findings, mac_conds, mac_limits),
        "vessels": _section_obj(v_assess, v_findings, v_conds, v_limits),
        "other_retina": _section_obj(other_assess, other_findings, other_conds, other_limits),
    }

    # Concise clinical impression bullets (no engineering jargon)
    short_grade = {
        "0": "未見明顯糖尿病視網膜病變 (No apparent DR)",
        "1": "疑似輕度非增殖性糖尿病視網膜病變 (Mild NPDR)",
        "2": "疑似中度非增殖性糖尿病視網膜病變 (Moderate NPDR)",
        "3": "疑似重度非增殖性糖尿病視網膜病變 (Severe NPDR)",
        "4": "疑似增殖性糖尿病視網膜病變 (PDR)",
        "ungradable": "影像品質不足／無法分級，建議重拍或人工確認",
    }.get(dr_grade, "DR 分級不確定，待醫師覆核")

    lesion_short_map = {"CWS": "棉絮斑", "EX": "硬性滲出物", "HE": "出血", "MA": "微血管瘤"}
    pos_short = [lesion_short_map[x["code"]] for x in lesion_summary if x.get("count", 0) > 0 and x["code"] in lesion_short_map]
    impression_lines = []
    if dr_grade == "ungradable":
        if severe_haze_ungradable:
            impression_lines.append("影像嚴重霧化／介質混濁，無法可靠分級，建議重拍或人工覆核")
        else:
            impression_lines.append(short_grade)
    elif dr_grade == "0":
        impression_lines.append(short_grade + ("（標記見少量疑似點：" + "、".join(pos_short) + "，建議核對）" if pos_short else ""))
    else:
        detail = f"（可見{'、'.join(pos_short)}）" if pos_short else ""
        laser_note = "；請排除雷射後疤痕並確認新生血管" if dr_grade in {"3", "4"} else ""
        impression_lines.append(f"{short_grade}{detail}{laser_note}")

    if mac_ex:
        impression_lines.append("疑似黃斑水腫風險 (DME) — 黃斑鄰近見硬性滲出物，建議評估安排 OCT")
    elif mac_lesions and dr_grade != "ungradable":
        impression_lines.append("黃斑周邊見疑似病灶，請核對局部放大圖")

    non_dr_short = {
        "G": "疑似青光眼視神經盤線索（需結合眼壓／OCT／視野）",
        "A": "疑似黃斑部退化／AMD 相關線索",
        "H": "疑似視網膜血管／高血壓性變化線索",
        "M": "疑似高度近視性眼底變化",
        "C": "疑似屈光介質混濁／霧化（影響影像清晰度）",
        "O": "另見非 DR 視網膜異常線索，建議全圖覆核",
    }
    for code in ("G", "A", "H", "M", "C", "O"):
        if md_scores.get(code, {}).get("flagged"):
            impression_lines.append(non_dr_short[code])

    if len(impression_lines) == 1 and dr_grade == "0" and not pos_short:
        impression_lines.append("視神經盤、黃斑及血管未見顯著異常警示")

    summary_text = "；".join(impression_lines) + "。"

    loaded_models = ["lesions_seg.onnx", "dr_grader.onnx"]
    if md:
        loaded_models.append("multidisease.onnx")
    if anatomy:
        loaded_models.append("anatomy_loc.onnx")

    manifest = onnx_manifest()
    return {
        "status": "complete",
        "backend": "onnx",
        "model_id": " + ".join(loaded_models),
        "model_revision": manifest.get("version", "onnx-local-v1"),
        "mode": "onnx-cpu",
        "dr_grade": dr_grade,
        "dr_details": dr,
        "disease_scores": md_scores,
        "anatomy": anatomy,
        "findings": dr_findings,
        "assessments": assessments,
        "coverage": assessment_coverage(assessments),
        "grading_validation": flags,
        "impression": impression_lines,
        "summary": summary_text,
        "raw_output": json.dumps({"dr": dr, "multidisease": md, "anatomy": anatomy}, ensure_ascii=False, indent=2),
        "report_status": assessment_coverage(assessments)["status"],
        "seconds": round(time.monotonic() - t0, 3),
    }
