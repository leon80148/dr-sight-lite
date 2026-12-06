"""Re-export an existing result.json into a fresh folder with report.md and report.pdf without rerunning AI."""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sight.reporting import make_report, write_pdf  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description="Re-render Markdown and A4 PDF from an existing result.json")
    parser.add_argument("result_json", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    if args.output.exists():
        raise SystemExit("輸出目錄已存在，為避免覆寫請指定新的目錄。")
    result = json.loads(args.result_json.read_text(encoding="utf-8"))
    args.output.mkdir(parents=True)
    (args.output / "report.md").write_text(make_report(result), encoding="utf-8")
    write_pdf(result, args.output / "report.pdf", image_folder=args.result_json.parent)
    print(f"已匯出至 {args.output}")


if __name__ == "__main__":
    main()
