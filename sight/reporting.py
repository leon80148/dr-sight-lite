"""Structured clinical report layouts (single-eye & bilateral) in Markdown and printable A4 PDF."""
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from html import escape
from io import BytesIO
from pathlib import Path

from . import config as cfg
from .assessments import ASSESSMENTS, STATUS_NAMES, assessment_coverage

LIMITATIONS = (
    "本報告為 AI 輔助判讀草稿，所有所見與疑似診斷均待醫師覆核，未完成醫師簽核。",
    "僅描述本次照片可見範圍；未提及或未偵測不代表排除病變。",
    "單張彩色眼底照片不能確診或排除青光眼及黃斑水腫；需結合其他臨床資料評估。",
)

MODE_LABELS = {
    "onnx": "輕量 ONNX 全自動（純 CPU 可跑）",
    "seg_only": "病灶分割與標註輔助（未執行文字分級模型）",
    "vlm": "本地視覺模型綜合判讀",
}

GRADE_SEVERITY_ORDER = {"0": 0, "1": 1, "2": 2, "3": 3, "4": 4}


def validate_identity(patient_name, record_number, exam_date):
    if len(patient_name) > 80 or len(record_number) > 64:
        raise ValueError("姓名或病歷號超過長度限制。")
    if exam_date:
        try:
            if date.fromisoformat(exam_date).isoformat() != exam_date:
                raise ValueError
        except ValueError as exc:
            raise ValueError("檢查日期請使用 YYYY-MM-DD 格式。") from exc


def display_time(value):
    if not value:
        return "未記錄"
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            return "未記錄時區"
        return stamp.astimezone(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M (UTC+8)")
    except ValueError:
        return "未記錄"


def _section_badge(status: str, assessment: str) -> tuple[str, str]:
    """Return (concise human-readable badge text, semantic severity level)."""
    if status == "documented":
        if assessment == "visible_findings":
            return "▲ 發現異常徵象", "alert"
        if assessment == "no_obvious_abnormality":
            return "● 未見明顯異常", "ok"
        if assessment == "not_assessable":
            return "？ 無法評估", "warn"
        return "已記錄（待覆核）", "info"
    if status == "not_assessable":
        return "？ 無法評估", "warn"
    if status == "not_assessed":
        return "－ 未執行評估", "muted"
    return STATUS_NAMES.get(status, "狀態未明，需覆核"), "warn"


def _quality_indicator(result: dict) -> tuple[str, str]:
    v = result.get("interpretation", {})
    q_warnings = result.get("quality", {}).get("warnings", [])
    q_sec = v.get("assessments", {}).get("image_quality", {})
    if v.get("dr_grade") == "ungradable" or q_sec.get("assessment") == "not_assessable":
        return "▲ 影像品質不足／無法分級", "alert"
    if q_warnings or q_sec.get("assessment") == "visible_findings":
        return "● 品質具提示（請人工核對）", "warn"
    return "● 影像品質可判讀", "ok"


def _grade_level(grade: str) -> str:
    if grade in {"3", "4"}:
        return "alert"
    if grade in {"1", "2", "ungradable"}:
        return "warn"
    if grade == "0":
        return "ok"
    return "muted"


def build_impression(result: dict, sections: list[dict], candidates: list[dict],
                     mode: str, grade_code: str, positive_classes: list[dict]) -> list[str]:
    """Produce 1-4 concise, clinically scannable Impression lines free of engineering jargon."""
    v = result.get("interpretation", {})
    explicit = v.get("impression")
    if isinstance(explicit, list) and explicit:
        return [str(x).strip() for x in explicit if str(x).strip()][:5]

    if mode == "seg_only":
        if positive_classes:
            names = "、".join(f"{x['name']}({x['count']})" for x in positive_classes)
            return [f"病灶標註檢出：{names}", "未執行分級模型，請醫師依原圖與標註圖判定最終分級"]
        return ["目前閾值下未標出四類疑似病灶區域", "未執行分級模型，仍請醫師檢視原圖確認"]

    if v.get("status") in {"error", "format_error", "truncated"}:
        return ["本次 AI 文字判讀未完成，無法提供自動分級，請醫師直接覆核原圖與病灶標記"]

    grade_map = {
        "0": "未見明顯糖尿病視網膜病變 (No apparent DR)",
        "1": "疑似輕度非增殖性糖尿病視網膜病變 (Mild NPDR)",
        "2": "疑似中度非增殖性糖尿病視網膜病變 (Moderate NPDR)",
        "3": "疑似重度非增殖性糖尿病視網膜病變 (Severe NPDR)",
        "4": "疑似增殖性糖尿病視網膜病變 (PDR)",
        "ungradable": "影像品質不足／無法分級，建議重新拍攝",
        "uncertain": "DR 分級不確定，待醫師覆核",
    }
    lines = [grade_map.get(grade_code, "DR 分級不確定，待醫師覆核")]
    # Add non-DR candidate diagnoses concisely
    for cand in candidates:
        cond = cand["condition"]
        if "糖尿病" in cond and "黃斑水腫" not in cond and "DME" not in cond:
            continue
        if cond not in lines and len(lines) < 4:
            lines.append(cond)
    if len(lines) == 1 and grade_code == "0":
        abn = [s["title"] for s in sections if s["badge_level"] == "alert"]
        if abn:
            lines.append("另見異常部位：" + "、".join(abn))
        else:
            lines.append("其餘評估部位未見顯著異常警示")
    return lines[:5]


def report_view(result):
    v = result["interpretation"]
    sections = v.get("assessments", {})
    rows, candidates = [], []
    seen = set()
    for key, title, _ in ASSESSMENTS:
        section = sections.get(key, {})
        status = section.get("status", "not_assessed")
        assessment = section.get("assessment", "unspecified")
        observations = list(section.get("findings", []))
        if key == "dr_evidence" and not observations:
            observations = list(v.get("findings", []))
        limits = list(section.get("limitations", []))
        if status == "not_assessable" and not limits:
            limits = ["模型未提供無法評估的具體原因。"]
        if status in {"format_error", "unstructured", "insufficient", "truncated", "error", "not_assessed"}:
            if result.get("analysis_mode") != "seg_only":
                limits.append("未取得充分的分項評估，需由醫師補充；不得視為正常。")
        badge_label, badge_level = _section_badge(status, assessment)
        rows.append(dict(
            key=key, title=title, status=status, assessment=assessment,
            status_label=badge_label, badge_level=badge_level,
            findings=observations, limitations=limits,
        ))
        for candidate in section.get("possible_conditions", []):
            condition = str(candidate.get("condition", "")).strip()
            evidence = str(candidate.get("evidence", "")).strip()
            identity = (condition, evidence)
            if condition and identity not in seen:
                seen.add(identity)
                candidates.append(dict(condition=condition, evidence=evidence or "模型未提供可核對的影像依據。", source=title))

    patient = result.get("patient", {})
    mode = result.get("analysis_mode") or (
        "onnx" if v.get("backend") == "onnx" else ("seg_only" if v.get("status") == "skipped" else "vlm")
    )
    summary = v.get("summary") or "未取得綜合描述。"
    if v.get("status") in {"error", "format_error", "truncated"}:
        summary = "本次未取得完整的 AI 文字判讀，不能據此作出診斷結論；已產生的影像與四類病灶標記請見第一頁。"
    elif v.get("status") == "skipped" and mode != "seg_only":
        summary = "本次未執行文字判讀模型；請醫師直接依原圖、四類病灶標記與放大圖判讀。"

    dr_grade_code = v.get("dr_grade", "uncertain")
    grade_text = (
        "純病灶標註模式（未執行分級）"
        if mode == "seg_only"
        else cfg.GRADE_NAMES.get(dr_grade_code, cfg.GRADE_NAMES["uncertain"])
    )
    quality_label, quality_level = _quality_indicator(result)
    lesion_summary = result.get("lesion_summary", [])
    total_lesion_regions = sum(int(x.get("count", 0)) for x in lesion_summary)
    positive_classes = [x for x in lesion_summary if int(x.get("count", 0)) > 0]
    impression = build_impression(result, rows, candidates, mode, dr_grade_code, positive_classes)

    return dict(
        id=result["id"],
        patient_name=patient.get("name") or "未提供",
        record_number=patient.get("record_number") or "未提供",
        exam_date=patient.get("exam_date") or "未提供",
        eye=result.get("eye", "未指定"),
        created_at=display_time(result.get("report_generated_at") or result.get("created_at")),
        mode=mode,
        mode_label=MODE_LABELS.get(mode, mode),
        dr_grade_code=dr_grade_code,
        grade=grade_text,
        grade_level=_grade_level(dr_grade_code),
        quality_label=quality_label,
        quality_level=quality_level,
        impression=impression,
        summary=summary,
        sections=rows,
        candidates=candidates,
        coverage=assessment_coverage(sections),
        flags=list(v.get("grading_validation", [])) + ["模型間回答不一致：" + str(x) for x in v.get("model_conflicts", [])],
        quality_warnings=result.get("quality", {}).get("warnings", []),
        lesion_summary=lesion_summary,
        total_lesion_regions=total_lesion_regions,
        positive_classes=positive_classes,
        anatomy=result.get("anatomy") or v.get("anatomy"),
    )


def _md(value):
    return escape(str(value)).replace("|", "\\|").replace("\n", "<br>")


def make_report(result):
    d = report_view(result)
    lines = [
        "# 眼底影像檢查報告",
        "",
        f"**AI 輔助判讀／待醫師覆核**　｜　模式：`{d['mode_label']}`",
        "",
        "## 一、基本資料",
        "",
        "| 欄位 | 資料 | 欄位 | 資料 |",
        "| --- | --- | --- | --- |",
        f"| 姓名 | {_md(d['patient_name'])} | 病歷號 | {_md(d['record_number'])} |",
        f"| 檢查日期 | {_md(d['exam_date'])} | 眼別 | {_md(d['eye'])} |",
        f"| 檢查編號 | {_md(d['id'])} | 報告產生時間 | {_md(d['created_at'])} |",
        "",
        "## 二、Impression（初步臨床印象｜待醫師覆核）",
        "",
        *[f"{i}. **{_md(line)}**" for i, line in enumerate(d["impression"], 1)],
        "",
        "| 核心指標 | 結果 |",
        "| --- | --- |",
        f"| **DR 分級建議** | **{d['grade']}** |",
        f"| **影像品質** | {d['quality_label']} |",
        f"| **四類病灶標註** | {'檢出 ' + str(len(d['positive_classes'])) + ' 類（共 ' + str(d['total_lesion_regions']) + ' 區）' if d['positive_classes'] else '未檢出超過閾值之病灶區域'} |",
        "",
    ]
    if d["flags"]:
        lines += ["**⚠ 待優先核對事項：**", "", *["- " + _md(x) for x in d["flags"]], ""]
    if result["interpretation"].get("fundus_review"):
        review = result["interpretation"]["fundus_review"]
        lines += ["額外 Fundus-R1 覆核（待覆核）：" + cfg.GRADE_NAMES[review["dr_grade"]] + "。", ""]

    lines += [
        "## 三、四類疑似病灶偵測與分佈速覽",
        "",
        "| 病灶類別 | 偵測狀態 | 區域數 | 面積占比 | 主要分佈位置 |",
        "| --- | --- | --- | --- | --- |",
    ]
    if d["lesion_summary"]:
        for item in d["lesion_summary"]:
            st = "🔴 陽性" if item.get("count", 0) > 0 else "⚪ 未檢出"
            dist = item.get("distribution") or ("已標記" if item.get("count", 0) > 0 else "未偵測到")
            lines.append(f"| {_md(item['name'])} ({item['code']}) | {st} | {item['count']} | {item['area_percent']}% | {_md(dist)} |")
    else:
        lines.append("| 無分割紀錄 | － | 0 | 0% | － |")
    lines += [
        "",
        "> 區域數為 1024 分析圖連通區域估計，非實際病灶數；分割未涵蓋新生血管、靜脈串珠與 IRMA。",
        "",
        "## 四、六大部位分項影像所見",
        "",
        "| 評估部位 | 狀態標示 | 所見與限制 |",
        "| --- | --- | --- |",
    ]
    for row in d["sections"]:
        content = [_md(x) for x in row["findings"]]
        content += ["限制：" + _md(x) for x in row["limitations"]]
        lines.append(f"| {row['title']} | **{row['status_label']}** | {'<br>'.join(content) or '無補充所見。'} |")
    if d["quality_warnings"]:
        lines += ["", "**基本影像品質提示：**", "", *["- " + _md(x) for x in d["quality_warnings"]]]

    lines += [
        "",
        "## 五、疑似診斷與影像依據",
        "",
        "以下僅列模型明確提出的候選，不代表確診；沒有列出候選也不代表已排除其他疾病。",
        "",
    ]
    if d["candidates"]:
        lines += ["| 疑似診斷 | 影像依據 | 來源部位 |", "| --- | --- | --- |"]
        lines += [f"| {_md(x['condition'])} | {_md(x['evidence'])} | {x['source']} |" for x in d["candidates"]]
    else:
        lines += ["未另外提出附有影像依據的候選診斷；請醫師完成評估。"]

    lines += [
        "",
        "## 六、醫師覆核與處置勾選欄",
        "",
        "- **DR 最終分級確認**：□ 0 無明顯 DR　□ 1 Mild NPDR　□ 2 Moderate NPDR　□ 3 Severe NPDR　□ 4 PDR　□ 無法分級",
        "- **AI 判讀核對**：□ 同意 AI 建議　□ 修正分級／所見（填寫於下）　□ 影像不佳需重拍",
        "- **建議追蹤與處置**：□ 例行 1 年追蹤　□ 6 個月追蹤　□ 3 個月內追蹤　□ 安排黃斑 OCT　□ 轉診眼科專科",
        "- **覆核結論／備註**：________________________________________",
        "- **判讀醫師簽名**：________________　**覆核日期／時間**：________________",
        "",
        "以上欄位由醫師填寫；本檔未完成電子簽核。",
        "",
        "## 七、判讀範圍與限制及技術紀錄",
        "",
    ]
    lines += ["- " + x for x in LIMITATIONS]
    v = result["interpretation"]
    lines += [
        "",
        "操作者備註：" + _md(result.get("notes") or "無"),
        "",
        f"- 結構化描述：{d['coverage']['documented']}／{d['coverage']['total']} 項（非診斷正確率）。",
        f"- 病灶分割引擎：{result.get('segmentation_device', '未取得')}；主報告模型：{_md(v.get('model_id', '未取得'))}（{_md(v.get('mode', '未取得'))}）。",
        f"- 模型版本：{_md(v.get('model_digest') or v.get('model_revision') or '未取得')}。",
        f"- 分析耗時：{result.get('seconds', '未取得')} 秒；狀態：{_md(v.get('status', '未取得'))}。",
        "- 原始影像、註記圖、重點放大圖及完整區域清單保存於結果資料夾與 JSON。",
    ]
    return "\n".join(lines)


def make_bilateral_report(bundle: dict) -> str:
    patient = bundle.get("patient", {})
    od = report_view(bundle["od"]) if bundle.get("od") else None
    os_v = report_view(bundle["os"]) if bundle.get("os") else None
    lines = [
        "# 雙眼眼底影像合併檢查報告（OD ＋ OS）",
        "",
        "**AI 輔助判讀／待醫師覆核**",
        "",
        "## 一、基本資料",
        "",
        "| 欄位 | 資料 | 欄位 | 資料 |",
        "| --- | --- | --- | --- |",
        f"| 姓名 | {_md(patient.get('name') or '未提供')} | 病歷號 | {_md(patient.get('record_number') or '未提供')} |",
        f"| 檢查日期 | {_md(patient.get('exam_date') or '未提供')} | 報告編號 | {_md(bundle['id'])} |",
        f"| 報告產生時間 | {_md(display_time(bundle.get('created_at')))} | 備註 | {_md(bundle.get('notes') or '無')} |",
        "",
        "## 二、雙眼核心結果對照（OD vs OS）",
        "",
        "| 比較項目 | 右眼 (OD) | 左眼 (OS) |",
        "| --- | --- | --- |",
        f"| **DR 分級建議** | {od['grade'] if od else '未提供影像'} | {os_v['grade'] if os_v else '未提供影像'} |",
        f"| **影像品質燈號** | {od['quality_label'] if od else '－'} | {os_v['quality_label'] if os_v else '－'} |",
        f"| **病灶分割摘要** | {('、'.join(x['code'] + ':' + str(x['count']) for x in od['positive_classes']) or '未檢出') if od else '－'} | {('、'.join(x['code'] + ':' + str(x['count']) for x in os_v['positive_classes']) or '未檢出') if os_v else '－'} |",
        f"| **Impression（初步印象）** | {'<br>'.join(f'{i}. ' + _md(x) for i, x in enumerate(od['impression'], 1)) if od else '未提供右眼影像'} | {'<br>'.join(f'{i}. ' + _md(x) for i, x in enumerate(os_v['impression'], 1)) if os_v else '未提供左眼影像'} |",
        "",
    ]
    for label, view in [("三、右眼 (OD) 詳細所見", od), ("四、左眼 (OS) 詳細所見", os_v)]:
        lines += [f"## {label}", ""]
        if not view:
            lines += ["本次未提供此眼別影像。", ""]
            continue
        lines += ["| 評估部位 | 狀態標示 | 所見與限制 |", "| --- | --- | --- |"]
        for row in view["sections"]:
            content = [_md(x) for x in row["findings"]] + ["限制：" + _md(x) for x in row["limitations"]]
            lines.append(f"| {row['title']} | **{row['status_label']}** | {'<br>'.join(content) or '無補充所見。'} |")
        lines.append("")
    lines += [
        "## 五、雙眼醫師覆核與處置欄",
        "",
        "- **右眼 (OD) 最終分級**：□ 0　□ 1 Mild　□ 2 Moderate　□ 3 Severe　□ 4 PDR　□ 無法分級　□ 未檢",
        "- **左眼 (OS) 最終分級**：□ 0　□ 1 Mild　□ 2 Moderate　□ 3 Severe　□ 4 PDR　□ 無法分級　□ 未檢",
        "- **雙眼處置建議**：□ 例行 1 年追蹤　□ 6 個月追蹤　□ 3 個月內追蹤　□ 安排黃斑 OCT　□ 轉診眼科專科",
        "- **覆核結論／備註**：________________________________________",
        "- **判讀醫師簽名**：________________　**覆核日期／時間**：________________",
        "",
        "以上欄位由醫師填寫；本檔未完成電子簽核。",
        "",
        "## 六、判讀範圍與限制",
        "",
    ]
    lines += ["- " + x for x in LIMITATIONS]
    return "\n".join(lines)


@lru_cache(maxsize=1)
def _fonts():
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    candidates = [
        (Path("C:/Windows/Fonts/msjh.ttc"), Path("C:/Windows/Fonts/msjhbd.ttc"), 0),
        (Path("/System/Library/Fonts/PingFang.ttc"), Path("/System/Library/Fonts/PingFang.ttc"), 0),
        (Path("/System/Library/Fonts/STHeiti Medium.ttc"), Path("/System/Library/Fonts/STHeiti Medium.ttc"), 0),
        (Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"), Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"), 0),
        (Path("/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc"), Path("/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc"), 0),
    ]
    for reg, bold, idx in candidates:
        if reg.exists():
            pdfmetrics.registerFont(TTFont("SightCJK", str(reg), subfontIndex=idx))
            pdfmetrics.registerFont(TTFont("SightCJKBold", str(bold if bold.exists() else reg), subfontIndex=idx))
            pdfmetrics.registerFontFamily("SightCJK", normal="SightCJK", bold="SightCJKBold",
                                          italic="SightCJK", boldItalic="SightCJKBold")
            return
    raise RuntimeError("找不到中文字型（Windows 需 Microsoft JhengHei，macOS 需 PingFang，Linux 需 NotoSansCJK）。")


def _pdf_helpers(doc_id: str, doc_title: str = "眼底影像檢查報告"):
    from PIL import Image as PILImage
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.pdfgen import canvas as pdfcanvas
    from reportlab.platypus import Image, Paragraph, Table, TableStyle

    _fonts()
    accent = colors.HexColor("#124E5B")
    muted = colors.HexColor("#52606B")
    light = colors.HexColor("#EDF4F6")
    border = colors.HexColor("#CBD7DC")
    badge_bg = {
        "alert": colors.HexColor("#FDECEC"),
        "warn": colors.HexColor("#FEF4E2"),
        "ok": colors.HexColor("#E8F6EE"),
        "muted": colors.HexColor("#F2F4F7"),
        "info": light,
    }
    badge_fg = {
        "alert": "#B42318",
        "warn": "#9A5B00",
        "ok": "#156F3F",
        "muted": "#52606B",
        "info": "#124E5B",
    }

    width = A4[0] - 30 * mm
    styles = {
        "body": ParagraphStyle("body", fontName="SightCJK", fontSize=9.4, leading=14, wordWrap="CJK", spaceAfter=4),
        "small": ParagraphStyle("small", fontName="SightCJK", fontSize=8.2, leading=11.8, wordWrap="CJK", textColor=muted),
        "cell": ParagraphStyle("cell", fontName="SightCJK", fontSize=8.8, leading=12.8, wordWrap="CJK"),
        "heading": ParagraphStyle("heading", fontName="SightCJKBold", fontSize=11.2, leading=15.5,
                                  textColor=accent, spaceBefore=7, spaceAfter=4, keepWithNext=True),
        "label": ParagraphStyle("label", fontName="SightCJKBold", fontSize=8.8, leading=12.8, wordWrap="CJK"),
        "caption": ParagraphStyle("caption", fontName="SightCJK", fontSize=8.5, leading=12, alignment=TA_CENTER, textColor=muted),
        "check": ParagraphStyle("check", fontName="SightCJK", fontSize=9.2, leading=15, wordWrap="CJK", spaceAfter=3),
    }

    def p(text, style="body", color_hex=None, bold=False):
        raw = escape(str(text)).replace("\n", "<br/>")
        if bold:
            raw = f"<b>{raw}</b>"
        if color_hex:
            raw = f'<font color="{color_hex}">{raw}</font>'
        return Paragraph(raw, styles[style])

    def table(rows, widths, header=True, extra_cmds=None):
        cells = [[value if isinstance(value, Paragraph) else p(value, "label" if header and i == 0 else "cell")
                  for value in row] for i, row in enumerate(rows)]
        tbl = Table(cells, colWidths=widths, repeatRows=1 if header else 0, splitInRow=1, hAlign="LEFT")
        commands = [
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ("TOPPADDING", (0, 0), (-1, -1), 4.5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4.5),
            ("GRID", (0, 0), (-1, -1), .35, border),
        ]
        if header:
            commands.append(("BACKGROUND", (0, 0), (-1, 0), light))
        if extra_cmds:
            commands.extend(extra_cmds)
        tbl.setStyle(TableStyle(commands))
        return tbl

    def fit_image(path: Path | None, max_w, max_h):
        if not path or not path.exists():
            return None
        with PILImage.open(path) as source:
            preview = source.convert("RGB")
            preview.thumbnail((1400, 1100))
            stream = BytesIO()
            preview.save(stream, format="JPEG", quality=92)
            stream.seek(0)
        img = Image(stream)
        img._restrictSize(max_w, max_h)
        return img

    class ReportCanvas(pdfcanvas.Canvas):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.page_states = []

        def showPage(self):
            self.page_states.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            total = len(self.page_states)
            for state in self.page_states:
                self.__dict__.update(state)
                self.setStrokeColor(border)
                self.line(15 * mm, 12.5 * mm, A4[0] - 15 * mm, 12.5 * mm)
                self.setFont("SightCJK", 7.5)
                self.setFillColor(muted)
                self.drawString(15 * mm, 8 * mm, "檢查編號：" + str(doc_id))
                self.drawRightString(A4[0] - 15 * mm, 8 * mm, f"第 {self._pageNumber} 頁／共 {total} 頁")
                super().showPage()
            super().save()

    def header(canvas, doc):
        canvas.saveState()
        canvas.setTitle(f"{doc_title} - {doc_id}")
        canvas.setAuthor("Dr Sight")
        canvas.setSubject("AI 輔助判讀，待醫師覆核")
        canvas.setFillColor(accent)
        canvas.setFont("SightCJKBold", 17.5)
        canvas.drawString(15 * mm, A4[1] - 16 * mm, doc_title)
        canvas.setFillColor(colors.HexColor("#B42318"))
        canvas.setFont("SightCJKBold", 10.5)
        canvas.drawRightString(A4[0] - 15 * mm, A4[1] - 16 * mm, "AI 輔助草稿｜待醫師覆核")
        canvas.setFillColor(muted)
        canvas.setFont("SightCJK", 8)
        canvas.drawString(15 * mm, A4[1] - 21.5 * mm, "DR SIGHT  /  FUNDUS SCREENING & LESION REPORT  /  NOT A CERTIFIED MEDICAL DEVICE")
        canvas.setStrokeColor(accent)
        canvas.setLineWidth(1.0)
        canvas.line(15 * mm, A4[1] - 24 * mm, A4[0] - 15 * mm, A4[1] - 24 * mm)
        canvas.restoreState()

    return dict(
        width=width, styles=styles, p=p, table=table, fit_image=fit_image,
        ReportCanvas=ReportCanvas, header=header, colors=colors,
        badge_bg=badge_bg, badge_fg=badge_fg, accent=accent, light=light, border=border,
    )


def write_pdf(result, destination, image_folder=None):
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.platypus import KeepTogether, PageBreak, SimpleDocTemplate, Spacer, Table, TableStyle

    d = report_view(result)
    h = _pdf_helpers(d["id"], "眼底影像檢查報告")
    p, table, width = h["p"], h["table"], h["width"]
    badge_bg, badge_fg = h["badge_bg"], h["badge_fg"]
    destination = Path(destination)

    # ===== PAGE 1: Patient Info + Core Summary Card + 4-Class Lesion Stats + Side-by-Side Images =====
    story = [
        p("一、基本資料", "heading"),
        table([
            ["姓名", d["patient_name"], "病歷號", d["record_number"]],
            ["檢查日期", d["exam_date"], "眼別", d["eye"]],
            ["報告產生", d["created_at"], "分析模式", d["mode_label"]],
        ], [20 * mm, 66 * mm, 20 * mm, width - 106 * mm], header=False),

        p("二、Impression（初步臨床印象｜待醫師覆核）", "heading"),
        table([
            [p("DR 分級建議", "label"), p(d["grade"], "cell", color_hex=badge_fg[d["grade_level"]], bold=True),
             p("影像品質", "label"), p(d["quality_label"], "cell", color_hex=badge_fg[d["quality_level"]], bold=True)],
            [p("Impression", "label"), p("\n".join(f"{i}. {line}" for i, line in enumerate(d["impression"], 1)), "cell", bold=True), "", ""],
        ], [24 * mm, width * 0.42 - 24 * mm, 22 * mm, width * 0.58 - 22 * mm], header=False, extra_cmds=[
            ("SPAN", (1, 1), (3, 1)),
            ("BACKGROUND", (1, 0), (1, 0), badge_bg[d["grade_level"]]),
            ("BACKGROUND", (3, 0), (3, 0), badge_bg[d["quality_level"]]),
            ("BACKGROUND", (0, 0), (0, 1), h["light"]),
            ("BACKGROUND", (2, 0), (2, 0), h["light"]),
        ]),
    ]
    for flag in d["flags"]:
        story.append(p("▲ 待優先核對：" + str(flag), "body", color_hex="#B42318", bold=True))
    if result["interpretation"].get("fundus_review"):
        review = result["interpretation"]["fundus_review"]
        story.append(p("額外 Fundus-R1 覆核：" + cfg.GRADE_NAMES[review["dr_grade"]], "small"))

    # Four-class lesion summary directly on Page 1
    story.append(p("三、四類疑似病灶偵測與分佈速覽", "heading"))
    lesion_rows = [["病灶類別", "狀態", "區域數", "面積占比", "主要分佈位置"]]
    lesion_cmds = []
    if d["lesion_summary"]:
        for idx, item in enumerate(d["lesion_summary"], start=1):
            detected = int(item.get("count", 0)) > 0
            st_text = "陽性偵測" if detected else "未檢出"
            lv = "alert" if detected else "muted"
            dist = item.get("distribution") or ("已標記" if detected else "未偵測到")
            lesion_rows.append([
                f"{item['name']} ({item['code']})",
                p(st_text, "cell", color_hex=badge_fg[lv], bold=detected),
                str(item["count"]),
                f"{item['area_percent']}%",
                dist,
            ])
            lesion_cmds.append(("BACKGROUND", (1, idx), (1, idx), badge_bg[lv]))
    else:
        lesion_rows.append(["無分割資料", "－", "0", "0%", "－"])
    story.append(table(lesion_rows, [38 * mm, 20 * mm, 16 * mm, 20 * mm, width - 94 * mm], extra_cmds=lesion_cmds))
    story.append(p("區域數為 1024 分析圖連通區域估計，非實際病灶數；分割未涵蓋新生血管、靜脈串珠與 IRMA。", "small"))

    # Side-by-side Original vs Annotated directly on Page 1
    story.append(p("四、原始眼底影像與 AI 病灶標註對照", "heading"))
    img_cells = []
    for filename, label in [("original.png", "原始眼底影像（覆核基準）"), ("annotated.png", "AI 疑似病灶編號標註圖")]:
        img = h["fit_image"](Path(image_folder) / filename if image_folder else None, width / 2 - 8 * mm, 66 * mm)
        if img is not None:
            img_cells.append([img, Spacer(1, 2 * mm), p(label, "caption")])
        else:
            img_cells.append([p(label + "：未附影像檔。", "caption")])
    img_tbl = Table([img_cells], colWidths=[width / 2, width / 2])
    img_tbl.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("ALIGN", (0, 0), (-1, -1), "CENTER")]))
    story.append(img_tbl)

    # ===== PAGE 2: 6-Section Clinical Table + Candidate Diagnoses + Focus Crops Zoom =====
    story += [PageBreak(), p("五、六大部位分項影像所見", "heading")]
    sec_rows = [["評估部位", "狀態標示", "所見與限制"]]
    sec_cmds = []
    for idx, row in enumerate(d["sections"], start=1):
        content = list(row["findings"]) + ["限制：" + str(x) for x in row["limitations"]]
        lv = row["badge_level"]
        sec_rows.append([
            row["title"],
            p(row["status_label"], "cell", color_hex=badge_fg[lv], bold=(lv in {"alert", "ok"})),
            "\n".join(content) or "無補充所見。",
        ])
        sec_cmds.append(("BACKGROUND", (1, idx), (1, idx), badge_bg[lv]))
    story.append(table(sec_rows, [34 * mm, 28 * mm, width - 62 * mm], extra_cmds=sec_cmds))
    for warning in d["quality_warnings"]:
        story.append(p("基本品質提示：" + str(warning), "small"))

    story += [
        p("六、疑似診斷與影像依據", "heading"),
        p("以下僅列模型明確提出的候選，均待覆核；未列出其他候選不代表已排除疾病。", "small"),
    ]
    if d["candidates"]:
        cand_rows = [["疑似診斷", "影像依據", "來源部位"]]
        cand_rows += [[x["condition"], x["evidence"], x["source"]] for x in d["candidates"]]
        story.append(table(cand_rows, [46 * mm, width - 82 * mm, 36 * mm]))
    else:
        story.append(p("未另外提出附有影像依據的候選診斷；請醫師完成評估。"))

    # ===== PAGE 3: Focus Crops (if present) + Structured Physician Review Checklist + Limitations =====
    story.append(PageBreak())
    focus_img = h["fit_image"](Path(image_folder) / "focus_crops.png" if image_folder else None, width - 4 * mm, 76 * mm)
    if focus_img is not None:
        story += [
            p("七、重點病灶局部放大檢視", "heading"),
            focus_img,
            Spacer(1, 1.5 * mm),
            p("自動挑選各偵測類別之主要病灶區域，並列呈現原圖與疊圖以利細微特徵核對。", "small"),
        ]

    story += [
        p("醫師覆核與處置勾選欄（由醫師親自填寫）", "heading"),
        table([
            [p("DR 最終分級確認", "label"),
             p("□ 0 無明顯 DR　　□ 1 Mild NPDR　　□ 2 Moderate NPDR\n□ 3 Severe NPDR　□ 4 PDR　　　　□ 無法分級（需重拍）", "check")],
            [p("AI 判讀核對", "label"),
             p("□ 同意 AI 輔助建議　　□ 部分修正（見下欄）　　□ 與 AI 不一致", "check")],
            [p("黃斑／其他異常", "label"),
             p("□ 疑似 DME（建議 OCT）　□ 疑似青光眼視盤線索　□ 疑似 AMD／黃斑病變\n□ 疑似視網膜血管病變　　□ 其他非 DR 異常：_______________________", "check")],
            [p("建議追蹤與處置", "label"),
             p("□ 例行 1 年追蹤　□ 6 個月追蹤　□ 3 個月內追蹤\n□ 安排黃斑 OCT　□ 轉診眼科專科　□ 其他處置：_____________________", "check")],
            [p("覆核結論與備註", "label"),
             p("\n\n________________________________________________________________________\n\n________________________________________________________________________", "body")],
        ], [34 * mm, width - 34 * mm], header=False, extra_cmds=[
            ("BACKGROUND", (0, 0), (0, -1), h["light"]),
        ]),
        Spacer(1, 5 * mm),
        KeepTogether([
            table([
                ["判讀醫師簽名：__________________________", "覆核日期／時間：__________________________"],
            ], [width / 2, width / 2], header=False),
            Spacer(1, 2 * mm),
            p("此欄供醫師親自覆核及簽名。本 PDF 未完成電子簽核，不具核准醫療器材診斷效力。", "small"),
        ]),
        p("判讀範圍與限制", "heading"),
    ]
    story += [p(f"{i}. {text}", "small") for i, text in enumerate(LIMITATIONS, 1)]

    story.append(p("技術分析紀錄（供追溯）", "heading"))
    v = result["interpretation"]
    coverage = d["coverage"]
    tech_rows = [
        ["操作者備註", result.get("notes") or "無"],
        ["病灶分割引擎", f"{result.get('segmentation_device', '未取得')}（閾值 {result.get('parameters', {}).get('threshold', 0.5)} / 最小像素 {result.get('parameters', {}).get('minimum_pixels', 2)}）"],
        ["主報告模型", f"{v.get('model_id', '未取得')}（{v.get('mode', '未取得')}）"],
        ["模型版本", str(v.get("model_digest") or v.get("model_revision") or "未取得")[:68]],
        ["結構化覆蓋／耗時", f"{coverage['documented']}／{coverage['total']} 項（非正確率）；耗時 {result.get('seconds', '未取得')} 秒；狀態 {v.get('status', '未取得')}"],
    ]
    story.append(table(tech_rows, [34 * mm, width - 34 * mm], header=False, extra_cmds=[("BACKGROUND", (0, 0), (0, -1), h["light"])]))

    doc = SimpleDocTemplate(str(destination), pagesize=A4, rightMargin=15 * mm, leftMargin=15 * mm,
                            topMargin=27 * mm, bottomMargin=17 * mm, pageCompression=1)
    doc.build(story, onFirstPage=h["header"], onLaterPages=h["header"], canvasmaker=h["ReportCanvas"])
    return destination


def write_bilateral_pdf(bundle: dict, destination, od_folder: Path | None = None, os_folder: Path | None = None):
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.platypus import KeepTogether, PageBreak, SimpleDocTemplate, Spacer, Table, TableStyle

    patient = bundle.get("patient", {})
    od = report_view(bundle["od"]) if bundle.get("od") else None
    os_v = report_view(bundle["os"]) if bundle.get("os") else None
    h = _pdf_helpers(bundle["id"], "雙眼眼底影像合併檢查報告")
    p, table, width = h["p"], h["table"], h["width"]
    badge_bg, badge_fg = h["badge_bg"], h["badge_fg"]
    destination = Path(destination)

    def eye_lesion_text(view):
        if not view:
            return "未提供影像"
        if not view["positive_classes"]:
            return "未檢出超過閾值區域"
        return "、".join(f"{x['code']}({x['count']}區, {x['area_percent']}%)" for x in view["positive_classes"])

    # ===== PAGE 1: Patient + Bilateral OD vs OS Comparison + 2x2 Fundus Comparison =====
    story = [
        p("一、基本資料", "heading"),
        table([
            ["姓名", patient.get("name") or "未提供", "病歷號", patient.get("record_number") or "未提供"],
            ["檢查日期", patient.get("exam_date") or "未提供", "報告產生", display_time(bundle.get("created_at"))],
        ], [20 * mm, 66 * mm, 20 * mm, width - 106 * mm], header=False),

        p("二、雙眼核心結果對照（OD 右眼 vs OS 左眼）", "heading"),
    ]
    od_gl = od["grade_level"] if od else "muted"
    os_gl = os_v["grade_level"] if os_v else "muted"
    od_ql = od["quality_level"] if od else "muted"
    os_ql = os_v["quality_level"] if os_v else "muted"
    comp_rows = [
        ["比較項目", "右眼 (OD)", "左眼 (OS)"],
        ["DR 分級建議",
         p(od["grade"] if od else "未提供影像", "cell", color_hex=badge_fg[od_gl], bold=bool(od)),
         p(os_v["grade"] if os_v else "未提供影像", "cell", color_hex=badge_fg[os_gl], bold=bool(os_v))],
        ["影像品質燈號",
         p(od["quality_label"] if od else "－", "cell", color_hex=badge_fg[od_ql], bold=bool(od)),
         p(os_v["quality_label"] if os_v else "－", "cell", color_hex=badge_fg[os_ql], bold=bool(os_v))],
        ["四類病灶分割", eye_lesion_text(od), eye_lesion_text(os_v)],
        ["Impression",
         p("\n".join(f"{i}. {line}" for i, line in enumerate(od["impression"], 1)), "cell", bold=True) if od else "未提供右眼影像",
         p("\n".join(f"{i}. {line}" for i, line in enumerate(os_v["impression"], 1)), "cell", bold=True) if os_v else "未提供左眼影像"],
    ]
    story.append(table(comp_rows, [28 * mm, (width - 28 * mm) / 2, (width - 28 * mm) / 2], extra_cmds=[
        ("BACKGROUND", (1, 1), (1, 1), badge_bg[od_gl]),
        ("BACKGROUND", (2, 1), (2, 1), badge_bg[os_gl]),
        ("BACKGROUND", (1, 2), (1, 2), badge_bg[od_ql]),
        ("BACKGROUND", (2, 2), (2, 2), badge_bg[os_ql]),
    ]))

    story.append(p("三、雙眼眼底影像與病灶標註對照", "heading"))
    img_rows = []
    for eye_title, sub_folder in [("右眼 OD", od_folder), ("左眼 OS", os_folder)]:
        row_cells = []
        for fn, cap in [("original.png", f"{eye_title} 原圖"), ("annotated.png", f"{eye_title} AI 標註圖")]:
            img = h["fit_image"](Path(sub_folder) / fn if sub_folder else None, width / 2 - 8 * mm, 46 * mm)
            if img is not None:
                row_cells.append([img, Spacer(1, 1.5 * mm), p(cap, "caption")])
            else:
                row_cells.append([p(cap + "：未提供", "caption")])
        img_rows.append(row_cells)
    img_tbl = Table(img_rows, colWidths=[width / 2, width / 2])
    img_tbl.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                                 ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
    story.append(img_tbl)

    # ===== PAGE 2: OD & OS Detailed Six-Section Findings =====
    story.append(PageBreak())
    for sec_title, view in [("四、右眼 (OD) 分項影像所見", od), ("五、左眼 (OS) 分項影像所見", os_v)]:
        story.append(p(sec_title, "heading"))
        if not view:
            story.append(p("本次未提供此眼別影像。", "small"))
            continue
        rows = [["評估部位", "狀態標示", "所見與限制"]]
        cmds = []
        for idx, row in enumerate(view["sections"], start=1):
            content = list(row["findings"]) + ["限制：" + str(x) for x in row["limitations"]]
            lv = row["badge_level"]
            rows.append([row["title"], p(row["status_label"], "cell", color_hex=badge_fg[lv], bold=(lv in {"alert", "ok"})),
                         "\n".join(content) or "無補充所見。"])
            cmds.append(("BACKGROUND", (1, idx), (1, idx), badge_bg[lv]))
        story.append(table(rows, [34 * mm, 26 * mm, width - 60 * mm], extra_cmds=cmds))

    # ===== PAGE 3: Bilateral Physician Review Checklist + Limitations =====
    story += [
        PageBreak(),
        p("六、雙眼合併醫師覆核與處置勾選欄", "heading"),
        table([
            [p("右眼 (OD) 最終分級", "label"),
             p("□ 0 無明顯 DR　□ 1 Mild　□ 2 Moderate　□ 3 Severe　□ 4 PDR　□ 無法分級　□ 未檢", "check")],
            [p("左眼 (OS) 最終分級", "label"),
             p("□ 0 無明顯 DR　□ 1 Mild　□ 2 Moderate　□ 3 Severe　□ 4 PDR　□ 無法分級　□ 未檢", "check")],
            [p("黃斑／非 DR 核對", "label"),
             p("□ 疑似 DME（□ OD □ OS）　□ 疑似青光眼線索（□ OD □ OS）　□ 疑似 AMD（□ OD □ OS）\n□ 其他異常備註：____________________________________________________", "check")],
            [p("建議追蹤與處置", "label"),
             p("□ 例行 1 年追蹤　□ 6 個月追蹤　□ 3 個月內追蹤\n□ 安排黃斑 OCT　□ 轉診眼科專科　□ 其他處置：_____________________", "check")],
            [p("覆核結論與備註", "label"),
             p("\n\n________________________________________________________________________\n\n________________________________________________________________________", "body")],
        ], [34 * mm, width - 34 * mm], header=False, extra_cmds=[("BACKGROUND", (0, 0), (0, -1), h["light"])]),
        Spacer(1, 6 * mm),
        KeepTogether([
            table([
                ["判讀醫師簽名：__________________________", "覆核日期／時間：__________________________"],
            ], [width / 2, width / 2], header=False),
            Spacer(1, 2 * mm),
            p("此欄供醫師親自覆核及簽名。本 PDF 未完成電子簽核，不具核准醫療器材診斷效力。", "small"),
        ]),
        p("判讀範圍與限制", "heading"),
    ]
    story += [p(f"{i}. {text}", "small") for i, text in enumerate(LIMITATIONS, 1)]
    if bundle.get("notes"):
        story.append(p("操作者備註：" + str(bundle["notes"]), "small"))

    doc = SimpleDocTemplate(str(destination), pagesize=A4, rightMargin=15 * mm, leftMargin=15 * mm,
                            topMargin=27 * mm, bottomMargin=17 * mm, pageCompression=1)
    doc.build(story, onFirstPage=h["header"], onLaterPages=h["header"], canvasmaker=h["ReportCanvas"])
    return destination
