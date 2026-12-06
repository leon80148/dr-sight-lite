import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
os.environ.setdefault("GRADIO_ANALYTICS_ENABLED", "False")
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
os.environ.setdefault("GRADIO_TEMP_DIR", str(ROOT / "runtime" / "gradio"))

SEG_DIR = ROOT / "models" / "lesions"
ONNX_DIR = ROOT / "models" / "onnx"
VLM_DIR = ROOT / "models" / "fundus-r1-3b"
OUTPUT_DIR = ROOT / "outputs"
DEMO_IMAGE = ROOT / "assets" / "demo_fundus.png"

PORT = int(os.environ.get("SIGHT_PORT", "8765"))
HOST = os.environ.get("SIGHT_HOST", "127.0.0.1")
SEG_DEVICE = os.environ.get("SIGHT_SEG_DEVICE", "auto")
SEG_BACKEND = os.environ.get("SIGHT_SEG_BACKEND", "auto")
VLM_MODE = os.environ.get("SIGHT_VLM_MODE", "4bit")
REPORT_MODEL = os.environ.get("SIGHT_REPORT_MODEL", "qwen3.5:9b")
RESEARCH_UI = os.environ.get("SIGHT_RESEARCH_UI", "0").strip().lower() in {"1", "true", "yes"}

SEG_REVISION = "a2cfcb594e483d8baa17f24e1152009641cb9847"
VLM_REVISION = "4fde766b5a1040b272d1c0a9c34a3d094cc211a5"
SEG_ID = "ClementP/fundus-lesions-segmentation-unet_seresnext50_32x4d"
VLM_ID = "Kimokcheon/Fundus-R1-3B"

LESIONS = [
    (1, "CWS", "疑似棉絮斑", (255, 185, 60)),
    (2, "EX", "疑似硬性滲出物", (68, 222, 140)),
    (3, "HE", "疑似視網膜出血", (64, 170, 255)),
    (4, "MA", "疑似微血管瘤", (255, 82, 157)),
]
GRADE_NAMES = {
    "0": "未見明顯 DR（AI 建議）",
    "1": "Mild NPDR（AI 建議）",
    "2": "Moderate NPDR（AI 建議）",
    "3": "Severe NPDR（AI 建議）",
    "4": "PDR（AI 建議）",
    "ungradable": "影像無法分級（AI 建議）",
    "uncertain": "AI 無法可靠提供分級",
}
