import hashlib
import json
import logging
import threading
import time
import uuid
import zipfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from . import config as cfg
from .imaging import decode_image, prepare, restore_labels
from .local_report import describe_local
from .models import Models
from .onnx_engine import enrich_lesion_anatomy, onnx_status, predict_anatomy, run_onnx_assessment
from .reporting import (
    make_bilateral_report,
    make_report,
    validate_identity,
    write_bilateral_pdf,
    write_pdf,
)

log = logging.getLogger(__name__)
MODEL_LOCK = threading.Lock()
models = Models()


def _load_font(size: int):
    for p in (
        Path("C:/Windows/Fonts/msjh.ttc"),
        Path("/System/Library/Fonts/PingFang.ttc"),
        Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
        Path("/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc"),
    ):
        if p.exists():
            return ImageFont.truetype(str(p), size)
    return ImageFont.load_default()


def _summarize_distribution(items: list[dict]) -> str:
    if not items:
        return "未偵測到"
    zones = [x.get("anatomical_zone") or x.get("position", "") for x in items]
    counts = Counter(z for z in zones if z)
    top = counts.most_common(2)
    return "、".join(f"{z}（{c}區）" for z, c in top)


def extract_lesions(probabilities, geometry, threshold=.5, minimum_pixels=2):
    labels = probabilities.argmax(axis=0).astype(np.uint8)
    labels[probabilities.max(axis=0) < threshold] = 0
    g = geometry
    valid = np.zeros(labels.shape, bool)
    valid[g["py"]:g["py"]+g["height"], g["px"]:g["px"]+g["width"]] = True
    labels[~valid] = 0
    sx, sy = (g["right"]-g["left"])/g["width"], (g["bottom"]-g["top"])/g["height"]
    lesions, summary = [], []
    for class_id, code, name, color in cfg.LESIONS:
        n, components, stats, centroids = cv2.connectedComponentsWithStats((labels == class_id).astype(np.uint8), 8)
        items = []
        for component in range(1, n):
            x, y, w, h, area = [int(v) for v in stats[component]]
            region = components == component
            if area < minimum_pixels:
                labels[region] = 0
                continue
            number = len(items)+1
            score = float(probabilities[class_id][region].mean())
            cx = (float(centroids[component][0])-g["px"])*sx+g["left"]
            cy = (float(centroids[component][1])-g["py"])*sy+g["top"]
            # Image coordinates only: do not claim retinal/anatomical quadrants without landmark localization.
            horizontal = "左" if cx/g["original_width"] < .4 else "右" if cx/g["original_width"] > .6 else "中央"
            vertical = "上" if cy/g["original_height"] < .4 else "下" if cy/g["original_height"] > .6 else "中"
            items.append(dict(
                id=f"{code}-{number}", code=code, name=name,
                bbox=[round((x-g["px"])*sx+g["left"]), round((y-g["py"])*sy+g["top"]),
                      max(1, round(w*sx)), max(1, round(h*sy))],
                centroid=[round(cx, 1), round(cy, 1)], position=f"影像{vertical}／{horizontal}",
                analysis_pixels=area, mean_model_probability=round(score, 4),
            ))
        lesions.extend(items)
        summary.append(dict(
            code=code, name=name, count=len(items), detected=len(items) > 0,
            area_percent=round(100*int((labels == class_id).sum())/max(1, valid.sum()), 4),
            distribution=_summarize_distribution(items),
            max_region_pixels=max((x["analysis_pixels"] for x in items), default=0),
            mean_probability=round(sum(x["mean_model_probability"] for x in items)/len(items), 4) if items else 0.0,
            color="#%02x%02x%02x" % color,
        ))
    return labels, lesions, summary


def refresh_summary_distributions(lesions: list[dict], summary: list[dict]) -> None:
    by_code: dict[str, list[dict]] = {}
    for item in lesions:
        by_code.setdefault(item["code"], []).append(item)
    for row in summary:
        row["distribution"] = _summarize_distribution(by_code.get(row["code"], []))


def render_focus_crops(image: Image.Image, overlay: Image.Image, lesions: list[dict]) -> Image.Image | None:
    """Create a 2x2 high-magnification sheet comparing original vs overlay on top lesion clusters."""
    if not lesions:
        return None
    # Pick the largest region from each detected class first, then fill up to 4 slots by area.
    selected, seen_ids = [], set()
    by_class = {}
    for item in lesions:
        by_class.setdefault(item["code"], []).append(item)
    for _, code, _, _ in cfg.LESIONS:
        group = sorted(by_class.get(code, []), key=lambda r: r["analysis_pixels"], reverse=True)
        if group:
            selected.append(group[0])
            seen_ids.add(group[0]["id"])
    remaining = sorted([x for x in lesions if x["id"] not in seen_ids],
                       key=lambda r: r["analysis_pixels"], reverse=True)
    for item in remaining:
        if len(selected) >= 4:
            break
        selected.append(item)
    selected = selected[:4]

    color_by_code = {code: color for _, code, _, color in cfg.LESIONS}
    tile = 280
    pad = 16
    hdr = 38
    panel_w = tile * 2 + 10
    panel_h = hdr + tile + 10
    cols = 2 if len(selected) > 1 else 1
    rows = (len(selected) + cols - 1) // cols
    title_h = 46
    canvas_w = pad + cols * (panel_w + pad)
    canvas_h = title_h + pad + rows * (panel_h + pad)
    sheet = Image.new("RGB", (canvas_w, canvas_h), "#0f1722")
    draw = ImageDraw.Draw(sheet)
    title_font = _load_font(20)
    sub_font = _load_font(15)
    tag_font = _load_font(13)
    draw.text((pad, 11), "重點病灶局部放大檢視（左：原始影像 ／ 右：AI 病灶疊圖）", fill="#e8f1f5", font=title_font)

    iw, ih = image.size
    for idx, item in enumerate(selected):
        r, c = divmod(idx, cols)
        px = pad + c * (panel_w + pad)
        py = title_h + pad + r * (panel_h + pad)
        color = color_by_code.get(item["code"], (255, 255, 255))
        draw.rectangle((px, py, px + panel_w, py + panel_h), fill="#172334", outline=color, width=2)
        loc = item.get("anatomical_zone") or item["position"]
        header_text = f"{item['id']}  {item['name']}｜{loc}"
        if len(header_text) > 38:
            header_text = header_text[:37] + "…"
        draw.text((px + 10, py + 9), header_text, fill=color, font=sub_font)

        x, y, w, h = item["bbox"]
        cx, cy = x + w / 2.0, y + h / 2.0
        half = max(max(w, h) * 1.8, min(iw, ih) * 0.11, 72.0)
        x0 = max(0, int(round(cx - half)))
        y0 = max(0, int(round(cy - half)))
        x1 = min(iw, int(round(cx + half)))
        y1 = min(ih, int(round(cy + half)))
        if x1 - x0 < 16 or y1 - y0 < 16:
            x0, y0, x1, y1 = 0, 0, iw, ih

        orig_crop = image.crop((x0, y0, x1, y1)).resize((tile, tile), Image.Resampling.LANCZOS)
        over_crop = overlay.crop((x0, y0, x1, y1)).resize((tile, tile), Image.Resampling.LANCZOS)
        # Draw subtle target crosshair box on overlay crop
        sx = tile / max(1, x1 - x0)
        sy = tile / max(1, y1 - y0)
        bx0 = int(round((x - x0) * sx))
        by0 = int(round((y - y0) * sy))
        bx1 = int(round((x + w - x0) * sx))
        by1 = int(round((y + h - y0) * sy))
        odraw = ImageDraw.Draw(over_crop)
        odraw.rectangle((max(0, bx0 - 4), max(0, by0 - 4), min(tile - 1, bx1 + 4), min(tile - 1, by1 + 4)),
                        outline=color, width=2)

        sheet.paste(orig_crop, (px + 4, py + hdr))
        sheet.paste(over_crop, (px + 6 + tile, py + hdr))
        draw.rectangle((px + 8, py + hdr + 6, px + 52, py + hdr + 26), fill="#0f1722")
        draw.text((px + 14, py + hdr + 8), "原圖", fill="#ffffff", font=tag_font)
        draw.rectangle((px + 10 + tile, py + hdr + 6, px + 54 + tile, py + hdr + 26), fill="#0f1722")
        draw.text((px + 16 + tile, py + hdr + 8), "疊圖", fill=color, font=tag_font)
    return sheet


def render(image, original_labels, lesions, anatomy: dict | None = None):
    arr = np.array(image)
    colors = np.zeros_like(arr)
    for class_id, _, _, color in cfg.LESIONS:
        colors[original_labels == class_id] = color
    hit = original_labels > 0
    arr[hit] = (.50*arr[hit] + .50*colors[hit]).astype(np.uint8)
    overlay = Image.fromarray(arr)

    # Clean annotated copy: subtle borders + collision-avoiding tags + informative legend with counts.
    annotated = overlay.copy()
    annotated.thumbnail((1800, 1800))
    scale = annotated.width/image.width
    font = _load_font(17)
    legend_font = _load_font(18)
    small_font = _load_font(14)
    legend_h = 114
    canvas = Image.new("RGB", (annotated.width, annotated.height+legend_h), "#0f1722")
    canvas.paste(annotated, (0, 0))
    draw = ImageDraw.Draw(canvas)

    # Optional anatomical landmark indicators (Optic Disc & Macula) when anatomy model is available.
    if anatomy:
        od_x, od_y = [round(v * scale) for v in anatomy["optic_disc"]]
        mc_x, mc_y = [round(v * scale) for v in anatomy["macula"]]
        for (lx, ly), tag, col in [((od_x, od_y), "OD 視盤", "#fde047"), ((mc_x, mc_y), "Macula 黃斑", "#38bdf8")]:
            r = max(10, int(round(14 * scale)))
            draw.ellipse((lx - r, ly - r, lx + r, ly + r), outline=col, width=2)
            draw.line((lx - r - 6, ly, lx + r + 6, ly), fill=col, width=1)
            draw.line((lx, ly - r - 6, lx, ly + r + 6), fill=col, width=1)
            tb = draw.textbbox((lx + r + 4, max(2, ly - 10)), tag, font=small_font)
            draw.rectangle((tb[0]-2, tb[1]-1, tb[2]+3, tb[3]+1), fill="#0f1722")
            draw.text((lx + r + 4, max(2, ly - 10)), tag, fill=col, font=small_font)

    color_by_code = {code: color for _, code, _, color in cfg.LESIONS}
    placed_boxes = []

    def _overlaps(b):
        for pb in placed_boxes:
            if not (b[2] < pb[0] or b[0] > pb[2] or b[3] < pb[1] or b[1] > pb[3]):
                return True
        return False

    # Cap per class to top 10 largest regions to avoid visually drowning the fundus photo.
    for _, code, _, _ in cfg.LESIONS:
        top_items = sorted([r for r in lesions if r["code"] == code],
                           key=lambda r: r["analysis_pixels"], reverse=True)[:10]
        for item in top_items:
            x, y, w, h = [round(v*scale) for v in item["bbox"]]
            color = color_by_code[code]
            x0, y0, x1, y1 = x-3, y-3, x+max(8, w)+3, y+max(8, h)+3
            # Draw clean corner brackets so small lesions remain visible
            arm = max(5, min(14, (x1 - x0) // 3, (y1 - y0) // 3))
            draw.rectangle((x0, y0, x1, y1), outline=color, width=1)
            for cx0, cy0, dx, dy in [(x0, y0, arm, arm), (x1, y0, -arm, arm),
                                     (x0, y1, arm, -arm), (x1, y1, -arm, -arm)]:
                draw.line((cx0, cy0, cx0 + dx, cy0), fill=color, width=3)
                draw.line((cx0, cy0, cx0, cy0 + dy), fill=color, width=3)
            label = item["id"]
            candidates = [(x0, max(2, y0-22)), (x1+4, y0), (x0, min(annotated.height-22, y1+3))]
            chosen = candidates[0]
            for cand in candidates:
                tb = draw.textbbox(cand, label, font=font)
                padded = (tb[0]-3, tb[1]-1, tb[2]+3, tb[3]+1)
                if not _overlaps(padded):
                    chosen = cand
                    placed_boxes.append(padded)
                    break
            tb = draw.textbbox(chosen, label, font=font)
            draw.rectangle((tb[0]-3, tb[1]-1, tb[2]+3, tb[3]+1), fill="#0f1722")
            draw.text(chosen, label, fill=color, font=font)

    counts_by_code = Counter(item["code"] for item in lesions)
    for i, (_, code, name, color) in enumerate(cfg.LESIONS):
        cnt = counts_by_code.get(code, 0)
        tx = 16 + (i % 2) * (canvas.width // 2)
        ty = annotated.height + 10 + (i // 2) * 32
        fill_col = color if cnt > 0 else (110, 125, 140)
        draw.ellipse((tx, ty + 4, tx + 14, ty + 18), fill=fill_col)
        status_str = f"偵測 {cnt} 區" if cnt > 0 else "未偵測"
        draw.text((tx + 22, ty), f"{code} {name}（{status_str}）", fill=fill_col, font=legend_font)
    footer_note = "AI 疑似標記（每類顯示前 10 大區域，完整清單見報告／JSON）"
    if anatomy:
        footer_note += " ｜ 含自動定位視盤／黃斑參考點"
    draw.text((16, annotated.height + 80), footer_note, fill="#b7c6d4", font=small_font)
    focus_crops = render_focus_crops(image, overlay, lesions)
    return overlay, canvas, Image.fromarray(colors), focus_crops


def analyze(data: bytes, filename: str, eye="未指定", notes="", threshold=.5, minimum_pixels=2, with_vlm=True,
            report_model=None, with_fundus_review=False, patient_name="", record_number="", exam_date="",
            analysis_mode=None):
    report_model = cfg.REPORT_MODEL if report_model is None else report_model
    if eye not in {"右眼 OD", "左眼 OS", "未指定"}:
        raise ValueError("眼別值無效。")
    if not .1 <= threshold <= .95 or not 1 <= minimum_pixels <= 100:
        raise ValueError("分割參數超出範圍。")
    if len(notes) > 3000:
        raise ValueError("備註請少於 3000 字。")
    if analysis_mode not in {None, "auto", "onnx", "vlm", "seg_only"}:
        raise ValueError("分析模式無效。")
    validate_identity(patient_name, record_number, exam_date)
    image = decode_image(data, filename)
    square, geometry, quality = prepare(image)
    start = time.monotonic()

    # Resolve effective analysis mode while maintaining full backward compatibility with `with_vlm`.
    if analysis_mode in {None, "auto"}:
        effective_mode = "vlm" if with_vlm else "seg_only"
    else:
        effective_mode = analysis_mode

    anatomy = None
    with MODEL_LOCK:
        probabilities = models.segment(square)
        labels, lesions, summary = extract_lesions(probabilities, geometry, threshold, minimum_pixels)

        if effective_mode == "onnx":
            interpretation = run_onnx_assessment(square, geometry, quality, lesions, summary, eye=eye)
            anatomy = interpretation.get("anatomy")
            refresh_summary_distributions(lesions, summary)
        elif effective_mode == "seg_only":
            anatomy = predict_anatomy(square, geometry)
            enrich_lesion_anatomy(lesions, anatomy, eye=eye)
            refresh_summary_distributions(lesions, summary)
            detected = [f"{s['name']}({s['count']}區)" for s in summary if s["count"] > 0]
            seg_summary = (
                "本次為「純病灶分割與標註輔助模式」（未執行文字分級模型）。偵測到：" + "、".join(detected) + "，請醫師對照原圖、註記圖與放大圖判讀。"
                if detected
                else "本次為「純病灶分割與標註輔助模式」（未執行文字分級模型）。目前閾值下未偵測到超過門檻之四類疑似病灶區域，仍請醫師檢視原圖確認。"
            )
            interpretation = dict(
                status="skipped", backend="seg_only", model_id="segmentation-only", mode=models.seg_device,
                dr_grade="uncertain", findings=[], assessments={}, anatomy=anatomy, summary=seg_summary,
            )
        else:
            # Optional anatomy localization enrichment when model exists (pure CPU, <0.1s)
            anatomy = predict_anatomy(square, geometry)
            enrich_lesion_anatomy(lesions, anatomy, eye=eye)
            refresh_summary_distributions(lesions, summary)
            try:
                interpretation = models.describe(image) if report_model == "fundus-r1" else describe_local(image, report_model)
            except Exception as exc:
                log.exception("VLM inference failed")
                models.unload_vlm()
                interpretation = dict(
                    status="error", dr_grade="uncertain", findings=[],
                    summary=f"文字模型執行失敗，不能提供自動分級。錯誤：{type(exc).__name__}: {str(exc)[:400]}",
                )
            if with_fundus_review and report_model != "fundus-r1":
                try:
                    review = models.describe(image)
                except Exception as exc:
                    log.exception("Fundus-R1 cross-check failed")
                    models.unload_vlm()
                    review = dict(status="error", dr_grade="uncertain", findings=[], error_type=type(exc).__name__)
                interpretation["fundus_review"] = review
                grade, review_grade = interpretation["dr_grade"], review["dr_grade"]
                if grade in {"0", "1", "2", "3", "4"} and review_grade in {"0", "1", "2", "3", "4"} and grade != review_grade:
                    interpretation["model_conflicts"] = [
                        f"DR 分級：主報告為 {cfg.GRADE_NAMES[grade]}；Fundus-R1 為 {cfg.GRADE_NAMES[review_grade]}。不自動選擇其中一個結果。"
                    ]
            if anatomy and "anatomy" not in interpretation:
                interpretation["anatomy"] = anatomy

    overlay, annotated, mask, focus_crops = render(image, restore_labels(labels, geometry), lesions, anatomy=anatomy)
    job_id = uuid.uuid4().hex
    folder = cfg.OUTPUT_DIR / job_id
    folder.mkdir(parents=True)
    result = dict(
        id=job_id, created_at=datetime.now(timezone.utc).isoformat(), eye=eye, notes=notes,
        review_status="pending", image_sha256=hashlib.sha256(data).hexdigest(),
        patient=dict(name=patient_name.strip(), record_number=record_number.strip(), exam_date=exam_date),
        image_size=list(image.size), quality=quality, geometry=geometry, anatomy=anatomy,
        lesion_summary=summary, lesions=lesions, interpretation=interpretation,
        analysis_mode=effective_mode,
        parameters=dict(threshold=threshold, minimum_pixels=minimum_pixels, resolution=1024,
                        report_model=report_model if effective_mode == "vlm" else effective_mode,
                        with_fundus_review=with_fundus_review, analysis_mode=effective_mode),
        model_versions=dict(
            segmentation=dict(id=cfg.SEG_ID, revision=cfg.SEG_REVISION, backend=models.seg_device),
            interpretation=dict(id=interpretation.get("model_id"),
                                revision=interpretation.get("model_digest") or interpretation.get("model_revision")),
            fundus_review=dict(id=cfg.VLM_ID, revision=cfg.VLM_REVISION)
            if effective_mode == "vlm" and with_fundus_review and report_model != "fundus-r1" else None,
            onnx=onnx_status()["models"],
        ),
        report_schema_version="2.2", document_format_version="2.0",
        segmentation_device=models.seg_device, seconds=round(time.monotonic()-start, 2),
    )
    image.save(folder/"original.png")
    overlay.save(folder/"overlay.png")
    annotated.save(folder/"annotated.png")
    mask.save(folder/"mask.png")
    if focus_crops is not None:
        focus_crops.save(folder/"focus_crops.png")
    # Integer class mask: 0=BG, 1=CWS, 2=EX, 3=HE, 4=MA, original image geometry.
    Image.fromarray(restore_labels(labels, geometry)).save(folder/"labels.png")
    (folder/"report.md").write_text(make_report(result), encoding="utf-8")
    result["report_files"] = dict(
        pdf="report.pdf", markdown="report.md", json="result.json", archive="results.zip",
        focus_crops="focus_crops.png" if focus_crops is not None else None,
    )
    try:
        write_pdf(result, folder/"report.pdf", image_folder=folder)
        result["report_exports"] = dict(pdf=dict(status="complete", file="report.pdf"))
    except Exception as exc:
        log.exception("PDF export failed; analysis and images retained")
        (folder/"report.pdf").unlink(missing_ok=True)
        result["report_files"]["pdf"] = None
        result["report_exports"] = dict(pdf=dict(status="error", error_type=type(exc).__name__))
    (folder/"result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    with zipfile.ZipFile(folder/"results.zip", "w", zipfile.ZIP_DEFLATED) as archive:
        files = ["original.png", "overlay.png", "annotated.png", "mask.png", "labels.png", "result.json", "report.md"]
        if focus_crops is not None:
            files.append("focus_crops.png")
        if result["report_files"]["pdf"]:
            files.append("report.pdf")
        for name in files:
            archive.write(folder/name, arcname=name)
    return result, folder


def create_bilateral_package(od_result: dict | None, od_folder: Path | None,
                             os_result: dict | None, os_folder: Path | None,
                             patient_name: str = "", record_number: str = "",
                             exam_date: str = "", notes: str = "") -> tuple[dict, Path]:
    """Bundle right-eye (OD) and left-eye (OS) analyses into a unified bilateral clinical report."""
    if not od_result and not os_result:
        raise ValueError("請至少提供右眼 (OD) 或左眼 (OS) 其中一張影像。")
    validate_identity(patient_name, record_number, exam_date)
    bundle_id = "bi_" + uuid.uuid4().hex[:29]
    folder = cfg.OUTPUT_DIR / bundle_id
    folder.mkdir(parents=True)
    bundle = dict(
        id=bundle_id,
        created_at=datetime.now(timezone.utc).isoformat(),
        report_type="bilateral",
        review_status="pending",
        patient=dict(name=patient_name.strip(), record_number=record_number.strip(), exam_date=exam_date),
        notes=notes,
        od=od_result,
        os=os_result,
        od_id=od_result["id"] if od_result else None,
        os_id=os_result["id"] if os_result else None,
        report_schema_version="2.2",
        document_format_version="2.0",
    )
    md_text = make_bilateral_report(bundle)
    (folder / "bilateral_report.md").write_text(md_text, encoding="utf-8")
    bundle["report_files"] = dict(
        pdf="bilateral_report.pdf", markdown="bilateral_report.md",
        json="bilateral_result.json", archive="bilateral_results.zip",
    )
    try:
        write_bilateral_pdf(bundle, folder / "bilateral_report.pdf", od_folder=od_folder, os_folder=os_folder)
        bundle["report_exports"] = dict(pdf=dict(status="complete", file="bilateral_report.pdf"))
    except Exception as exc:
        log.exception("Bilateral PDF export failed")
        (folder / "bilateral_report.pdf").unlink(missing_ok=True)
        bundle["report_files"]["pdf"] = None
        bundle["report_exports"] = dict(pdf=dict(status="error", error_type=type(exc).__name__))
    (folder / "bilateral_result.json").write_text(json.dumps(bundle, ensure_ascii=False, indent=2), encoding="utf-8")
    with zipfile.ZipFile(folder / "bilateral_results.zip", "w", zipfile.ZIP_DEFLATED) as archive:
        for name in ["bilateral_report.md", "bilateral_result.json"]:
            archive.write(folder / name, arcname=name)
        if bundle["report_files"]["pdf"]:
            archive.write(folder / "bilateral_report.pdf", arcname="bilateral_report.pdf")
        for prefix, sub_folder in [("OD", od_folder), ("OS", os_folder)]:
            if not sub_folder:
                continue
            for img_name in ["original.png", "overlay.png", "annotated.png", "focus_crops.png", "result.json"]:
                p = Path(sub_folder) / img_name
                if p.exists():
                    archive.write(p, arcname=f"{prefix}/{img_name}")
    return bundle, folder
