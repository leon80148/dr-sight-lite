"""Run each complete inference in a disposable process to release CUDA reliably."""
import json
import os
import subprocess
import sys
import threading
import uuid

from . import config as cfg
from .imaging import MAX_BYTES, decode_image
from .reporting import validate_identity

WORKER_LOCK = threading.Lock()


def analyze_isolated(data, filename, eye="未指定", notes="", threshold=.5, minimum_pixels=2, with_vlm=True,
                     report_model=None, with_fundus_review=False, patient_name="", record_number="", exam_date="",
                     analysis_mode=None):
    # Validate before the expensive process launch, without initializing CUDA in the server.
    if len(data) > MAX_BYTES:
        raise ValueError("請提供小於 40MB 的影像。")
    validate_identity(patient_name, record_number, exam_date)
    decode_image(data, filename)
    if eye not in {"右眼 OD", "左眼 OS", "未指定"} or not .1 <= threshold <= .95 or not 1 <= minimum_pixels <= 100 or len(notes) > 3000:
        raise ValueError("眼別、備註或分割參數無效。")
    if analysis_mode not in {None, "auto", "onnx", "vlm", "seg_only"}:
        raise ValueError("分析模式無效。")
    with WORKER_LOCK:
        folder = cfg.ROOT/"runtime"/"jobs"/uuid.uuid4().hex
        folder.mkdir(parents=True)
        image_path = folder/"input.bin"
        request_path, reply_path = folder/"request.json", folder/"reply.json"
        image_path.write_bytes(data)
        request_path.write_text(json.dumps(dict(filename=filename, eye=eye, notes=notes,
            threshold=threshold, minimum_pixels=minimum_pixels, with_vlm=with_vlm,
            report_model=report_model, with_fundus_review=with_fundus_review, patient_name=patient_name,
            record_number=record_number, exam_date=exam_date, analysis_mode=analysis_mode), ensure_ascii=False), encoding="utf-8")
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        try:
            with (folder/"worker.log").open("w", encoding="utf-8") as output:
                completed = subprocess.run([sys.executable, "-X", "utf8", "-m", "sight.worker", str(folder)],
                    cwd=cfg.ROOT, stdout=output, stderr=subprocess.STDOUT, creationflags=flags, timeout=1200)
            if not reply_path.exists():
                raise RuntimeError(f"分析程序異常結束（{completed.returncode}），日誌：{folder/'worker.log'}")
            reply = json.loads(reply_path.read_text(encoding="utf-8"))
            if reply.get("error"):
                if reply.get("error_type") == "ValueError":
                    raise ValueError(reply["error"])
                raise RuntimeError(reply["error"])
            output_folder = cfg.OUTPUT_DIR/reply["id"]
            result = json.loads((output_folder/"result.json").read_text(encoding="utf-8"))
            return result, output_folder
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("分析超過 20 分鐘，工作程序已停止。請檢查本機日誌。") from exc
        finally:
            # Only remove our per-job temporary source and request, never the user's source file.
            image_path.unlink(missing_ok=True)
            request_path.unlink(missing_ok=True)
