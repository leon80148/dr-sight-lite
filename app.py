import html
import logging
import uuid
from pathlib import Path

from sight import config as cfg

import gradio as gr
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from sight.analysis import create_bilateral_package
from sight.imaging import MAX_BYTES
from sight.local_report import available_models, warm_model
from sight.onnx_engine import onnx_status
from sight.reporting import make_bilateral_report, make_report, report_view
from sight.runner import analyze_isolated as analyze

MODE_AUTO = "自動（輕量快速，純 CPU 免顯卡）"
MODE_SEG = "僅病灶標記（不產生分級）"
MODE_VLM = "深度文字報告（需本地 Ollama）"
MODE_TO_CODE = {
    MODE_AUTO: "onnx",
    MODE_SEG: "seg_only",
    MODE_VLM: "vlm",
}


def default_mode_choice() -> str:
    return MODE_AUTO if onnx_status()["full_ready"] else MODE_SEG


def report_model_choices():
    names = [item["name"] for item in available_models()]
    preferred = ["medgemma2:e4b", "qwen3.5:9b", "qwen3.5:4b", "qwen3-vl:8b-instruct"]
    names = sorted(names, key=lambda name: (preferred.index(name) if name in preferred else len(preferred), name))
    return list(dict.fromkeys([cfg.REPORT_MODEL, *names]))


def raw_answers(interpretation):
    blocks = [f"模型：{interpretation.get('model_id', '未取得')}（{interpretation.get('backend', 'local')}）",
              str(interpretation.get("raw_output", ""))]
    return "\n\n".join(b for b in blocks if b)


def preload_model(model):
    try:
        return warm_model(model)
    except Exception:
        logging.exception("Ollama preload skipped")
        return "Ollama 未啟動；預設輕量 ONNX 模式不需要 Ollama。"


def _level_style(level: str) -> tuple[str, str, str]:
    return {
        "alert": ("#fef2f2", "#dc2626", "#991b1b"),
        "warn": ("#fffbeb", "#d97706", "#92400e"),
        "ok": ("#f0fdf4", "#16a34a", "#166534"),
        "muted": ("#f8fafc", "#94a3b8", "#475569"),
    }.get(level, ("#f8fafc", "#0f4c5c", "#0f4c5c"))


def _single_card_html(result: dict, heading_override: str | None = None) -> str:
    d = report_view(result)
    bg, bd, fg = _level_style(d["grade_level"])
    q_bg, _, q_fg = _level_style(d["quality_level"])
    title = heading_override or d["eye"]

    detected = [x for x in d["lesion_summary"] if int(x.get("count", 0)) > 0]
    if detected:
        lesion_tags = "".join(
            f'<span class="cl-tag cl-tag-hit">{html.escape(x["name"])} <b>{x["count"]}</b></span>'
            for x in detected
        )
    else:
        lesion_tags = '<span class="cl-tag cl-tag-none">未檢出四類疑似病灶</span>'

    flag_html = ""
    if d["flags"]:
        flag_items = "".join(f"<div>• {html.escape(str(f))}</div>" for f in d["flags"])
        flag_html = f'<div class="cl-flag">{flag_items}</div>'

    imp_items = "".join(f"<li>{html.escape(line)}</li>" for line in d["impression"])
    return f"""
    <div class="cl-card" style="border-top:3px solid {bd};">
      <div class="cl-card-head">
        <span class="cl-eye">{html.escape(title)}</span>
        <span class="cl-qpill" style="background:{q_bg};color:{q_fg};">{html.escape(d["quality_label"])}</span>
      </div>
      <div class="cl-grade-box" style="background:{bg};color:{fg};">
        <div class="cl-grade-lbl">Impression（初步印象｜待覆核）</div>
        <ol class="cl-imp-list">{imp_items}</ol>
      </div>
      <div class="cl-section-lbl">偵測病灶</div>
      <div class="cl-tags">{lesion_tags}</div>
      {flag_html}
    </div>
    """


def render_result_summary(od_res: dict | None, os_res: dict | None) -> str:
    if od_res and os_res:
        return (
            '<div class="cl-grid-2">'
            + _single_card_html(od_res, "右眼 (OD)")
            + _single_card_html(os_res, "左眼 (OS)")
            + "</div>"
        )
    res = od_res or os_res
    if not res:
        return EMPTY_SUMMARY_HTML
    return f'<div class="cl-grid-1">{_single_card_html(res)}</div>'


EMPTY_SUMMARY_HTML = """
<div class="cl-empty">
  <div class="cl-empty-title">請於左側上傳眼底照片，點擊「開始分析」</div>
  <div class="cl-empty-sub">支援單眼上傳，或同時上傳右眼 (OD) 與左眼 (OS) 自動產出雙眼合併報告。</div>
</div>
"""

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
api = FastAPI(title="Dr Sight Lite", version="1.0.0")


@api.middleware("http")
async def request_headers(request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cache-Control"] = "no-store"
    return response


def status():
    ost = onnx_status()
    return dict(
        status="ok",
        engine="onnx-cpu",
        segmentation_installed=ost["seg_ready"],
        interpretation_installed=ost["full_ready"],
        onnx_models=ost["models"],
        onnx_full_ready=ost["full_ready"],
        listen_host=cfg.HOST,
        clinical_validation=False,
    )


@api.get("/health")
def health():
    return status()


@api.get("/ready")
def ready():
    s = status()
    return JSONResponse(s, status_code=200 if s["segmentation_installed"] and s["interpretation_installed"] else 503)


@api.post("/api/analyze")
async def analyze_api(
    file: UploadFile = File(...), eye: str = Form("未指定"), notes: str = Form(""),
    threshold: float = Form(.60), minimum_pixels: int = Form(8), with_vlm: bool = Form(False),
    report_model: str = Form(cfg.REPORT_MODEL), with_fundus_review: bool = Form(False),
    patient_name: str = Form("", max_length=80), record_number: str = Form("", max_length=64),
    exam_date: str = Form("", max_length=10), analysis_mode: str = Form("onnx"),
):
    data = await file.read(MAX_BYTES + 1)
    try:
        result, folder = await run_in_threadpool(
            analyze, data, file.filename or "image.png", eye, notes,
            threshold, minimum_pixels, with_vlm, report_model, with_fundus_review,
            patient_name, record_number, exam_date, analysis_mode,
        )
        return dict(result=result, output_directory=str(folder))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except Exception:
        error_id = uuid.uuid4().hex[:8]
        logging.exception("Analysis failed (%s)", error_id)
        raise HTTPException(500, f"分析失敗，請查看本機日誌。錯誤編號 {error_id}")


@api.post("/api/analyze_bilateral")
async def analyze_bilateral_api(
    od_file: UploadFile | None = File(None), os_file: UploadFile | None = File(None),
    notes: str = Form(""), threshold: float = Form(.60), minimum_pixels: int = Form(8),
    analysis_mode: str = Form("onnx"), report_model: str = Form(cfg.REPORT_MODEL),
    patient_name: str = Form("", max_length=80), record_number: str = Form("", max_length=64),
    exam_date: str = Form("", max_length=10),
):
    if not od_file and not os_file:
        raise HTTPException(422, "請至少上傳右眼 (OD) 或左眼 (OS) 其中一張眼底影像。")
    try:
        od_res = od_dir = os_res = os_dir = None
        if od_file:
            od_data = await od_file.read(MAX_BYTES + 1)
            od_res, od_dir = await run_in_threadpool(
                analyze, od_data, od_file.filename or "od.png", "右眼 OD", notes,
                threshold, minimum_pixels, analysis_mode == "vlm", report_model, False,
                patient_name, record_number, exam_date, analysis_mode,
            )
        if os_file:
            os_data = await os_file.read(MAX_BYTES + 1)
            os_res, os_dir = await run_in_threadpool(
                analyze, os_data, os_file.filename or "os.png", "左眼 OS", notes,
                threshold, minimum_pixels, analysis_mode == "vlm", report_model, False,
                patient_name, record_number, exam_date, analysis_mode,
            )
        bundle, folder = await run_in_threadpool(
            create_bilateral_package, od_res, od_dir, os_res, os_dir,
            patient_name, record_number, exam_date, notes,
        )
        return dict(result=bundle, output_directory=str(folder))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except Exception:
        error_id = uuid.uuid4().hex[:8]
        logging.exception("Bilateral analysis failed (%s)", error_id)
        raise HTTPException(500, f"雙眼分析失敗，請查看本機日誌。錯誤編號 {error_id}")


def _gallery_for_eye(folder: Path, prefix: str = "") -> list[tuple[str, str]]:
    p = f"{prefix} " if prefix else ""
    items = [
        (str(folder / "original.png"), f"{p}原始影像"),
        (str(folder / "annotated.png"), f"{p}AI 病灶標註"),
    ]
    if (folder / "focus_crops.png").exists():
        items.append((str(folder / "focus_crops.png"), f"{p}重點病灶放大"))
    return items


def run_unified_ui(
    od_path, os_path, patient_name, record_number, exam_date, notes,
    mode_choice, report_model, threshold, minimum_pixels,
    progress=gr.Progress(),
):
    if not od_path and not os_path:
        raise gr.Error("請先上傳至少一張眼底照片（右眼 OD 或左眼 OS）。")
    mode_code = MODE_TO_CODE.get(mode_choice, "onnx")
    if mode_code == "onnx" and not onnx_status()["full_ready"]:
        mode_code = "seg_only"
    try:
        od_res = od_dir = os_res = os_dir = None
        if od_path:
            if Path(od_path).stat().st_size > MAX_BYTES:
                raise ValueError("右眼影像超過 40MB。")
            progress(.15, desc="正在分析右眼 (OD)…")
            od_res, od_dir = analyze(
                Path(od_path).read_bytes(), Path(od_path).name, "右眼 OD", notes or "",
                float(threshold), int(minimum_pixels), mode_code == "vlm", report_model, False,
                patient_name or "", record_number or "", exam_date or "", analysis_mode=mode_code,
            )
        if os_path:
            if Path(os_path).stat().st_size > MAX_BYTES:
                raise ValueError("左眼影像超過 40MB。")
            progress(.55, desc="正在分析左眼 (OS)…")
            os_res, os_dir = analyze(
                Path(os_path).read_bytes(), Path(os_path).name, "左眼 OS", notes or "",
                float(threshold), int(minimum_pixels), mode_code == "vlm", report_model, False,
                patient_name or "", record_number or "", exam_date or "", analysis_mode=mode_code,
            )

        summary_rows, lesion_rows, raw_blocks = [], [], []
        for tag, res in [("OD", od_res), ("OS", os_res)]:
            if not res:
                continue
            for s in res["lesion_summary"]:
                summary_rows.append([
                    tag, s["name"], "陽性" if s["count"] > 0 else "未檢出",
                    s["count"], f"{s['area_percent']}%", s.get("distribution", "－"),
                ])
            for item in res["lesions"]:
                lesion_rows.append([
                    tag, item["id"], item["name"],
                    item.get("anatomical_zone") or item["position"],
                    item["mean_model_probability"],
                ])
            raw_blocks.append(f"=== {tag} ===\n" + raw_answers(res["interpretation"]))

        if od_res and os_res:
            progress(.85, desc="整合雙眼 A4 報告…")
            bundle, out_dir = create_bilateral_package(
                od_res, od_dir, os_res, os_dir,
                patient_name or "", record_number or "", exam_date or "", notes or "",
            )
            gallery_items = _gallery_for_eye(od_dir, "右眼 OD") + _gallery_for_eye(os_dir, "左眼 OS")
            report_text = make_bilateral_report(bundle)
            pdf_path = out_dir / "bilateral_report.pdf" if bundle.get("report_exports", {}).get("pdf", {}).get("status") == "complete" else None
            zip_path = out_dir / "bilateral_results.zip"
            md_path = out_dir / "bilateral_report.md"
            json_path = out_dir / "bilateral_result.json"
        else:
            res = od_res or os_res
            out_dir = od_dir or os_dir
            eye_tag = "右眼 OD" if od_res else "左眼 OS"
            gallery_items = _gallery_for_eye(out_dir, eye_tag)
            report_text = make_report(res)
            pdf_path = out_dir / "report.pdf" if res.get("report_exports", {}).get("pdf", {}).get("status") == "complete" else None
            zip_path = out_dir / "results.zip"
            md_path = out_dir / "report.md"
            json_path = out_dir / "result.json"

        if not pdf_path:
            report_text = "**PDF 匯出失敗；文字報告已保留。**\n\n" + report_text

        progress(1.0, desc="完成")
        return (
            render_result_summary(od_res, os_res),
            gallery_items,
            str(pdf_path) if pdf_path else None,
            report_text,
            summary_rows,
            lesion_rows,
            str(zip_path),
            str(md_path),
            str(json_path),
            "\n\n".join(raw_blocks),
        )
    except ValueError as exc:
        raise gr.Error(str(exc)) from exc
    except Exception as exc:
        logging.exception("UI analysis failed")
        raise gr.Error(f"分析失敗：{type(exc).__name__}。請確認影像格式或查看本機日誌。") from exc


def reset_ui():
    return (
        None, None, "", "", "", "",
        EMPTY_SUMMARY_HTML, [], None, "", [], [], None, None, None, "",
    )


css = """
.gradio-container {
    max-width: 1320px !important;
    font-family: 'Microsoft JhengHei', 'PingFang TC', 'Noto Sans TC', system-ui, sans-serif;
    background: #f6f8fa;
}
.cl-topbar {
    display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px;
    background: #ffffff; border: 1px solid #e2e8f0; border-radius: 12px;
    padding: 14px 20px; margin-bottom: 14px;
}
.cl-brand {font-size: 20px; font-weight: 700; color: #0f4c5c; letter-spacing: .01em;}
.cl-brand-sub {font-size: 13px; color: #64748b; margin-left: 10px; font-weight: 400;}
.cl-notice {
    font-size: 12px; font-weight: 600; color: #9a3412;
    background: #fff7ed; border: 1px solid #fed7aa; padding: 4px 10px; border-radius: 999px;
}
.cl-sidebar {
    background: #ffffff; border: 1px solid #e2e8f0; border-radius: 12px; padding: 16px;
}
.cl-step {font-size: 14px; font-weight: 700; color: #1e293b; margin: 2px 0 8px 0;}
.cl-hint {font-size: 12.5px; color: #64748b; margin-bottom: 8px;}
.cl-empty {
    background: #ffffff; border: 1px dashed #cbd5e1; border-radius: 12px;
    padding: 36px 20px; text-align: center; margin-bottom: 12px;
}
.cl-empty-title {font-size: 16px; font-weight: 600; color: #334155;}
.cl-empty-sub {font-size: 13px; color: #64748b; margin-top: 6px;}
.cl-grid-1 {display: grid; grid-template-columns: 1fr; gap: 12px; margin-bottom: 12px;}
.cl-grid-2 {display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; margin-bottom: 12px;}
.cl-card {background: #ffffff; border: 1px solid #e2e8f0; border-radius: 12px; padding: 16px 18px;}
.cl-card-head {display: flex; justify-content: space-between; align-items: center; gap: 8px; margin-bottom: 10px;}
.cl-eye {font-size: 15px; font-weight: 700; color: #0f172a;}
.cl-qpill {font-size: 12px; font-weight: 600; padding: 3px 9px; border-radius: 999px;}
.cl-grade-box {border-radius: 8px; padding: 12px 14px; margin-bottom: 12px;}
.cl-grade-lbl {font-size: 12px; opacity: .85; font-weight: 700; letter-spacing: .02em;}
.cl-imp-list {margin: 6px 0 0 18px; padding: 0; font-size: 15px; font-weight: 700; line-height: 1.65;}
.cl-imp-list li {margin-bottom: 2px;}
.cl-section-lbl {font-size: 12px; color: #64748b; font-weight: 600; margin-bottom: 6px;}
.cl-tags {display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 10px;}
.cl-tag {font-size: 12.5px; padding: 3px 10px; border-radius: 6px;}
.cl-tag-hit {background: #fef2f2; color: #991b1b; border: 1px solid #fecaca;}
.cl-tag-none {background: #f1f5f9; color: #475569;}
.cl-flag {
    margin-top: 10px; padding: 8px 10px; border-radius: 8px;
    background: #fef2f2; color: #991b1b; font-size: 12.5px; line-height: 1.5;
}
.cl-pdf-bar {background: #ffffff; border: 1px solid #e2e8f0; border-radius: 12px; padding: 10px 14px; margin-top: 10px;}
footer {display: none !important;}
@media (max-width: 900px) { .cl-grid-2 {grid-template-columns: 1fr;} }
"""

with gr.Blocks(
    title="Dr Sight Lite｜眼底影像輔助判讀",
    theme=gr.themes.Soft(primary_hue="teal", neutral_hue="slate"),
    css=css,
    analytics_enabled=False,
) as demo:
    gr.HTML(
        '<div class="cl-topbar">'
        '<div><span class="cl-brand">Dr Sight Lite 眼底影像輔助判讀</span>'
        '<span class="cl-brand-sub">純 CPU 輕量本地分析・上傳單眼或雙眼快速產出 Impression 與 A4 報告</span></div>'
        '<span class="cl-notice">研究測試版・非核准醫材・待醫師覆核</span>'
        '</div>'
    )

    with gr.Row():
        with gr.Column(scale=1, min_width=310, elem_classes=["cl-sidebar"]):
            gr.HTML('<div class="cl-step">1. 上傳眼底照片</div><div class="cl-hint">可只傳單眼，或兩眼都傳自動合併報告</div>')
            od_file = gr.File(
                label="右眼 (OD)",
                file_types=[".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".dcm", ".dicom"],
                type="filepath",
                height=105,
            )
            os_file = gr.File(
                label="左眼 (OS)",
                file_types=[".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".dcm", ".dicom"],
                type="filepath",
                height=105,
            )

            with gr.Accordion("2. 病患資料（選填）", open=False):
                patient_name = gr.Textbox(label="姓名", max_length=80)
                record_number = gr.Textbox(label="病歷號", max_length=64)
                exam_date = gr.Textbox(label="檢查日期", placeholder="YYYY-MM-DD", max_length=10)
                notes = gr.Textbox(label="臨床備註", placeholder="選填", lines=2, max_length=3000)

            run_btn = gr.Button("開始分析", variant="primary", size="lg")
            with gr.Row():
                demo_btn = gr.Button("載入示例圖", size="sm")
                clear_btn = gr.Button("清除重來", size="sm")

            with gr.Accordion("進階／研究設定（一般使用免調整）", open=False, visible=cfg.RESEARCH_UI):
                mode_choice = gr.Radio([MODE_AUTO, MODE_SEG, MODE_VLM], value=default_mode_choice(), label="分析引擎")
                report_model = gr.Dropdown(choices=report_model_choices(), value=cfg.REPORT_MODEL, label="Ollama 模型（選配）")
                preload_btn = gr.Button("預載 Ollama 模型", size="sm")
                preload_msg = gr.Markdown("")
                threshold = gr.Slider(.1, .95, value=.60, step=.05, label="病灶偵測閾值")
                minimum_pixels = gr.Slider(1, 100, value=8, step=1, label="最小區域像素")

        with gr.Column(scale=3):
            summary_html = gr.HTML(EMPTY_SUMMARY_HTML)
            gallery = gr.Gallery(
                label="眼底影像與病灶標註（點圖可放大）",
                columns=3, height=420, object_fit="contain", preview=True,
            )
            with gr.Group(elem_classes=["cl-pdf-bar"]):
                pdf_file = gr.File(label="下載 A4 檢查報告（PDF，可直接列印供醫師簽核）", height=72)
            with gr.Accordion("完整文字檢查報告（六大部位詳述）", open=False):
                report_md = gr.Markdown("分析完成後於此顯示完整六大部位檢查報告。", sanitize_html=True)
            with gr.Accordion("詳細病灶清單與其他下載檔（ZIP / Markdown / JSON）", open=False):
                summary_df = gr.Dataframe(headers=["眼別", "疑似病灶", "狀態", "區域數", "面積", "主要位置"], interactive=False)
                lesions_df = gr.Dataframe(headers=["眼別", "編號", "疑似病灶", "位置", "像素機率"], interactive=False)
                with gr.Row():
                    zip_file = gr.File(label="全部結果 ZIP")
                    md_file = gr.File(label="文字報告 Markdown")
                    json_file = gr.File(label="結構化 JSON")
            with gr.Accordion("技術與原始輸出紀錄（研究核對用）", open=False, visible=cfg.RESEARCH_UI):
                raw_txt = gr.Textbox(label="模型原始輸出", lines=10, interactive=False)

    run_btn.click(
        run_unified_ui,
        [od_file, os_file, patient_name, record_number, exam_date, notes,
         mode_choice, report_model, threshold, minimum_pixels],
        [summary_html, gallery, pdf_file, report_md, summary_df, lesions_df, zip_file, md_file, json_file, raw_txt],
        api_name="analyze", concurrency_limit=1,
    )
    demo_btn.click(lambda: str(cfg.DEMO_IMAGE), outputs=od_file, api_name=False)
    clear_btn.click(
        reset_ui,
        outputs=[od_file, os_file, patient_name, record_number, exam_date, notes,
                 summary_html, gallery, pdf_file, report_md, summary_df, lesions_df, zip_file, md_file, json_file, raw_txt],
        api_name=False,
    )
    preload_btn.click(preload_model, inputs=report_model, outputs=preload_msg, api_name=False, concurrency_limit=1)

demo.queue(max_size=8)
app = gr.mount_gradio_app(
    api, demo, path="/",
    allowed_paths=[str(cfg.OUTPUT_DIR), str(cfg.DEMO_IMAGE.parent)],
    max_file_size="40mb",
)

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=cfg.HOST, port=cfg.PORT, log_level="info")
