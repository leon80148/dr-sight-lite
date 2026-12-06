"""Download the 4 ONNX models into models/onnx/ from Hugging Face (default) or GitHub Releases."""
import argparse
import os
import urllib.request
from pathlib import Path

FILES = [
    "lesions_seg.onnx",
    "anatomy_loc.onnx",
    "dr_grader.onnx",
    "multidisease.onnx",
    "manifest.json",
]


def main():
    parser = argparse.ArgumentParser(description="Download Dr Sight Lite ONNX weights")
    parser.add_argument(
        "--hf-repo",
        default=os.environ.get("DR_SIGHT_HF_REPO", "leon80148/dr-sight-lite-onnx"),
        help="Hugging Face model repo (default: leon80148/dr-sight-lite-onnx)",
    )
    parser.add_argument("--github", default="", help="Optional GitHub repo fallback, e.g. leon80148/dr-sight-lite")
    parser.add_argument("--tag", default=os.environ.get("DR_SIGHT_RELEASE_TAG", "v1.0.0"), help="GitHub Release tag")
    parser.add_argument("--dest", type=Path, default=Path(__file__).resolve().parents[1] / "models" / "onnx")
    args = parser.parse_args()

    args.dest.mkdir(parents=True, exist_ok=True)
    for name in FILES:
        target = args.dest / name
        if target.exists() and target.stat().st_size > 1000:
            print(f"[跳過] {name} 已存在")
            continue
        if args.github:
            url = f"https://github.com/{args.github}/releases/download/{args.tag}/{name}"
        else:
            url = f"https://huggingface.co/{args.hf_repo}/resolve/main/{name}"
        print(f"[下載] {url} -> {target}")
        urllib.request.urlretrieve(url, target)
    print("全部模型下載完成！")


if __name__ == "__main__":
    main()
