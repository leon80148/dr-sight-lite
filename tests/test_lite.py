"""Pure-CPU verification suite for Dr Sight Lite (runs with ZERO PyTorch installed)."""
import io
import zipfile
from pathlib import Path

import pytest
from PIL import Image
from pypdf import PdfReader

from sight import analysis
from sight.imaging import decode_image, prepare
from sight.onnx_engine import onnx_status


def _png_bytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_bad_images_rejected():
    with pytest.raises(ValueError):
        decode_image(b"not-an-image")
    with pytest.raises(ValueError, match="過小"):
        decode_image(_png_bytes(Image.new("RGB", (64, 64))))
    with pytest.raises(ValueError, match="全黑"):
        prepare(Image.new("RGB", (512, 512)))


def test_pure_cpu_onnx_single_and_bilateral_end_to_end(monkeypatch, tmp_path):
    assert onnx_status()["full_ready"], "All 4 ONNX models should be present in models/onnx/"
    monkeypatch.setattr(analysis.cfg, "OUTPUT_DIR", tmp_path)
    demo = Path(__file__).resolve().parents[1] / "assets" / "demo_fundus.png"
    raw = demo.read_bytes()

    od_res, od_dir = analysis.analyze(
        raw, demo.name, eye="右眼 OD", analysis_mode="onnx",
        patient_name="公開示例", record_number="DEMO-01", exam_date="2026-12-06",
    )
    assert od_res["segmentation_device"] == "onnx-cpu"
    assert od_res["interpretation"]["backend"] == "onnx"
    assert od_res["interpretation"]["status"] == "complete"
    assert len(od_res["interpretation"]["impression"]) >= 1
    assert (od_dir / "report.pdf").exists()
    assert (od_dir / "focus_crops.png").exists()

    pdf = PdfReader(od_dir / "report.pdf")
    assert len(pdf.pages) >= 3
    all_text = "\n".join(p.extract_text() for p in pdf.pages)
    assert "Impression" in pdf.pages[0].extract_text()
    assert "公開示例" in pdf.pages[0].extract_text()
    assert "判讀醫師簽名" in all_text

    os_res, os_dir = analysis.analyze(raw, demo.name, eye="左眼 OS", analysis_mode="onnx")
    bundle, b_dir = analysis.create_bilateral_package(
        od_res, od_dir, os_res, os_dir,
        patient_name="公開示例", record_number="DEMO-01", exam_date="2026-12-06",
    )
    assert bundle["report_exports"]["pdf"]["status"] == "complete"
    assert (b_dir / "bilateral_report.pdf").exists()
    with zipfile.ZipFile(b_dir / "bilateral_results.zip") as zf:
        assert {"bilateral_report.pdf", "bilateral_report.md", "OD/annotated.png", "OS/annotated.png"}.issubset(set(zf.namelist()))


def test_api_health_and_ready_without_torch():
    from fastapi.testclient import TestClient
    from app import app
    with TestClient(app) as client:
        h = client.get("/health")
        assert h.status_code == 200
        assert h.json()["onnx_full_ready"] is True
        assert h.json()["clinical_validation"] is False
        assert client.get("/ready").status_code == 200
        assert client.get("/").status_code == 200
