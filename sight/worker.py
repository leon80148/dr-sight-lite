import json
import sys
import traceback
from pathlib import Path

from .analysis import analyze


def main():
    folder = Path(sys.argv[1])
    try:
        request = json.loads((folder/"request.json").read_text(encoding="utf-8"))
        result, _ = analyze((folder/"input.bin").read_bytes(), **request)
        reply = dict(id=result["id"])
    except Exception as exc:
        traceback.print_exc()
        reply = dict(error=str(exc), error_type=type(exc).__name__)
    (folder/"reply.json").write_text(json.dumps(reply, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
