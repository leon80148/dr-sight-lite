"""Upload Dr Sight Lite ONNX weights and Model Card to Hugging Face Hub."""
import argparse
import os
from pathlib import Path

os.environ["HF_HUB_OFFLINE"] = "0"
os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"

from huggingface_hub import HfApi  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
ONNX_DIR = ROOT / "models" / "onnx"

HF_YAML_HEADER = """---
license: other
license_name: non-commercial-research-only
license_link: LICENSE
tags:
  - medical
  - ophthalmology
  - fundus
  - retinal-imaging
  - diabetic-retinopathy
  - onnx
  - computer-vision
datasets:
  - APTOS-2019
  - Messidor-2
  - IDRiD
  - EyePACS
  - ODIR-5K
  - RFMiD
  - REFUGE
pipeline_tag: image-classification
---

"""


def main():
    parser = argparse.ArgumentParser(description="Upload ONNX models and Model Card to Hugging Face")
    parser.add_argument("--repo", required=True, help="Target HF model repo, e.g. leon80148/dr-sight-lite-onnx")
    parser.add_argument("--private", action="store_true", help="Create as private repository")
    args = parser.parse_args()

    api = HfApi()
    me = api.whoami()
    print(f"Authenticated on Hugging Face as: {me.get('name')}", flush=True)

    api.create_repo(repo_id=args.repo, repo_type="model", private=args.private, exist_ok=True)

    # Build Hugging Face README.md by prepending HF metadata YAML to MODEL_CARD.md
    card_body = (ROOT / "MODEL_CARD.md").read_text(encoding="utf-8")
    hf_readme = ROOT / "build_cache" / "HF_README.md"
    hf_readme.parent.mkdir(parents=True, exist_ok=True)
    hf_readme.write_text(HF_YAML_HEADER + card_body, encoding="utf-8")

    uploads = [
        (hf_readme, "README.md"),
        (ROOT / "LICENSE", "LICENSE"),
        (ONNX_DIR / "manifest.json", "manifest.json"),
        (ONNX_DIR / "lesions_seg.onnx", "lesions_seg.onnx"),
        (ONNX_DIR / "anatomy_loc.onnx", "anatomy_loc.onnx"),
        (ONNX_DIR / "dr_grader.onnx", "dr_grader.onnx"),
        (ONNX_DIR / "multidisease.onnx", "multidisease.onnx"),
    ]
    for local_path, repo_path in uploads:
        if not local_path.exists():
            raise FileNotFoundError(f"Missing file: {local_path}")
        size_mb = local_path.stat().st_size / 1e6
        print(f"Uploading {repo_path} ({size_mb:.1f} MB) -> {args.repo} ...", flush=True)
        api.upload_file(
            path_or_fileobj=str(local_path),
            path_in_repo=repo_path,
            repo_id=args.repo,
            repo_type="model",
        )
    print(f"\nDONE! Model repo live at: https://huggingface.co/{args.repo}", flush=True)


if __name__ == "__main__":
    main()
