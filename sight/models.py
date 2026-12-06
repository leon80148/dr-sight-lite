"""Pure-CPU ONNX lesion segmentation engine (zero PyTorch required for default inference)."""
import gc
import json
import re
import time

import numpy as np
from PIL import Image

from . import config as cfg
from .assessments import final_answer


def parse_answer(raw: str) -> dict:
    """Never infer a grade from reasoning text or silently manufacture a result."""
    final = final_answer(raw)
    decoder = json.JSONDecoder()
    candidates = []
    for match in re.finditer(r"\{", final):
        try:
            obj, _ = decoder.raw_decode(final[match.start():])
            if isinstance(obj, dict) and "dr_grade" in obj:
                candidates.append(obj)
        except json.JSONDecodeError:
            pass
    if not candidates:
        answers = re.findall(r"<answer>(.*?)</answer>", final, flags=re.S | re.I)
        label = (answers[-1] if answers else final).strip().rstrip(".").lower()
        label = re.sub(r"\s+", " ", label)
        aliases = {
            "0": ["0", "grade 0", "no dr", "no apparent dr", "no diabetic retinopathy",
                  "no apparent diabetic retinopathy", "no apparent retinopathy"],
            "1": ["1", "grade 1", "mild npdr", "mild non-proliferative diabetic retinopathy", "mild nonproliferative diabetic retinopathy"],
            "2": ["2", "grade 2", "moderate npdr", "moderate non-proliferative diabetic retinopathy", "moderate nonproliferative diabetic retinopathy"],
            "3": ["3", "grade 3", "severe npdr", "severe non-proliferative diabetic retinopathy", "severe nonproliferative diabetic retinopathy"],
            "4": ["4", "grade 4", "pdr", "proliferative diabetic retinopathy"],
            "ungradable": ["ungradable", "ungradable image"],
            "uncertain": ["uncertain", "cannot determine"],
        }
        grade = next((k for k, values in aliases.items() if label in values), None)
        if grade is not None:
            return dict(
                status="complete", dr_grade=grade, findings=[], answer_format="explicit_label",
                summary=f"原圖文字模型的分級回答：{label}。請與原圖及病灶標記分開核對。",
                raw_output=raw,
            )
        return dict(
            status="format_error", dr_grade="uncertain", findings=[],
            summary="模型未回傳可辨識的最終分級答案，不能採用自動分級。", raw_output=raw,
        )
    obj = candidates[-1]
    grade = str(obj.get("dr_grade", "uncertain")).strip().lower()
    if grade not in cfg.GRADE_NAMES:
        grade = "uncertain"
    findings = obj.get("findings", [])
    if not isinstance(findings, list):
        findings = [str(findings)]
    return dict(
        status="complete", dr_grade=grade, findings=[str(v)[:1000] for v in findings[:12]],
        image_quality=str(obj.get("image_quality", "未提供"))[:500],
        summary=str(obj.get("summary", ""))[:2000], raw_output=raw,
    )


def parse_lesion_answer(raw):
    """Translate explicit final findings; never mine a reasoning trace for evidence."""
    final = final_answer(raw)
    answers = re.findall(r"<answer>(.*?)</answer>", final, flags=re.S | re.I)
    answer = (answers[-1] if answers else final).strip()
    names = {
        "hard exudate": "疑似硬性滲出物", "hard exudates": "疑似硬性滲出物",
        "intraretinal hemorrhage": "疑似視網膜內出血", "hemorrhages": "疑似視網膜出血",
        "intraretinal haemorrhage": "疑似視網膜內出血", "haemorrhages": "疑似視網膜出血",
        "microaneurysm": "疑似微血管瘤", "microaneurysms": "疑似微血管瘤",
        "cotton wool spot": "疑似棉絮斑", "cotton wool spots": "疑似棉絮斑",
        "soft exudate": "疑似棉絮斑", "neovascularization": "疑似新生血管（需眼科核對）",
    }
    parts = re.split(r"\s+and\s+|[,;\n]", answer, flags=re.I)
    return [names.get(part.strip().lower().rstrip("."), f"模型原文：{part.strip()}") for part in parts if part.strip()][:12]


class Models:
    def __init__(self):
        self.seg = None
        self.seg_onnx = None
        self.vlm = None
        self.processor = None
        self.seg_device = "onnx-cpu"

    def _segment_onnx(self, square: np.ndarray):
        import onnxruntime as ort
        onnx_path = cfg.ONNX_DIR / "lesions_seg.onnx"
        if not onnx_path.exists():
            raise FileNotFoundError(
                f"找不到病灶分割模型：{onnx_path}。請先將 ONNX 模型放入 models/onnx/ 或執行 scripts/download_models.py。"
            )
        if self.seg_onnx is None:
            opts = ort.SessionOptions()
            opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            self.seg_onnx = ort.InferenceSession(str(onnx_path), sess_options=opts, providers=["CPUExecutionProvider"])
        self.seg_device = "onnx-cpu"
        arr = square.astype(np.float32) / 255.0
        mean = np.array([0.485, 0.456, 0.406], dtype=np.float32)
        std = np.array([0.229, 0.224, 0.225], dtype=np.float32)
        arr = ((arr - mean) / std).transpose(2, 0, 1)[None, ...]
        return self.seg_onnx.run(["probabilities"], {"input": np.ascontiguousarray(arr)})[0][0]

    def segment(self, square: np.ndarray):
        onnx_path = cfg.ONNX_DIR / "lesions_seg.onnx"
        use_onnx = (cfg.SEG_BACKEND == "onnx" or (cfg.SEG_BACKEND == "auto" and onnx_path.exists()))
        if use_onnx:
            return self._segment_onnx(square)

        # Optional PyTorch fallback only if explicitly requested and installed
        import torch
        import torchseg
        from safetensors.torch import load_file
        if self.seg is None:
            self.seg = torchseg.create_model(
                arch="unet", encoder_name="seresnext50_32x4d",
                encoder_weights=None, in_channels=3, classes=5,
            )
            state = load_file(str(cfg.SEG_DIR / "model.safetensors"))
            state = {k.removeprefix("model."): v for k, v in state.items()}
            self.seg.load_state_dict(state, strict=True)
            self.seg.eval()
        device = cfg.SEG_DEVICE
        if device == "auto":
            device = "cuda" if torch.cuda.is_available() and torch.cuda.mem_get_info()[0] > 3 * 1024**3 else "cpu"
        self.seg_device = device
        self.seg.to(device)
        tensor = torch.from_numpy(square.copy()).permute(2, 0, 1).unsqueeze(0).float() / 255
        mean = torch.tensor([.485, .456, .406]).view(1, 3, 1, 1)
        std = torch.tensor([.229, .224, .225]).view(1, 3, 1, 1)
        tensor = ((tensor - mean) / std).to(device)
        try:
            with torch.inference_mode():
                probs = self.seg(tensor).softmax(dim=1)[0].float().cpu().numpy()
        finally:
            self.seg.to("cpu")
            del tensor
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        return probs

    def unload_vlm(self):
        self.vlm = None
        gc.collect()
        try:
            import torch
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except ImportError:
            pass

    def describe(self, image: Image.Image):
        """Optional research VLM fallback (requires optional torch/transformers install)."""
        import torch
        from transformers import AutoProcessor, BitsAndBytesConfig, Qwen2_5_VLForConditionalGeneration
        start = time.monotonic()
        if self.processor is None:
            self.processor = AutoProcessor.from_pretrained(
                str(cfg.VLM_DIR), local_files_only=True, min_pixels=256 * 28 * 28, max_pixels=1024 * 28 * 28,
            )
        mode = cfg.VLM_MODE if torch.cuda.is_available() else "cpu"
        if self.vlm is None:
            args = dict(local_files_only=True, attn_implementation="sdpa")
            if mode == "4bit":
                args.update(
                    device_map={"": 0}, torch_dtype=torch.bfloat16,
                    quantization_config=BitsAndBytesConfig(
                        load_in_4bit=True, bnb_4bit_quant_type="nf4",
                        bnb_4bit_compute_dtype=torch.bfloat16, bnb_4bit_use_double_quant=True,
                    ),
                )
            elif mode == "bf16":
                args.update(device_map={"": 0}, torch_dtype=torch.bfloat16)
            else:
                args.update(device_map={"": "cpu"}, torch_dtype=torch.float32)
            self.vlm = Qwen2_5_VLForConditionalGeneration.from_pretrained(str(cfg.VLM_DIR), **args).eval()
        prompt = (
            'Assess this color fundus photograph for diabetic retinopathy. Return JSON: '
            '{"image_quality":"...", "findings":["..."], "dr_grade":"0|1|2|3|4|ungradable|uncertain", "summary":"..."}.'
        )
        try:
            messages = [dict(role="user", content=[dict(type="image", image=image), dict(type="text", text=prompt)])]
            text = self.processor.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)
            inputs = self.processor(text=[text], images=[image], padding=True, return_tensors="pt").to(self.vlm.device)
            with torch.inference_mode():
                tokens = self.vlm.generate(**inputs, max_new_tokens=512, do_sample=False, use_cache=True)
            generated = tokens[0, inputs.input_ids.shape[1]:]
            raw = self.processor.batch_decode(generated.unsqueeze(0), skip_special_tokens=True)[0].strip()
            answer = parse_answer(raw)
            answer.update(backend="transformers", model_id=cfg.VLM_ID, seconds=round(time.monotonic() - start, 2))
            return answer
        finally:
            self.unload_vlm()
