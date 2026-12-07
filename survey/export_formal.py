"""Export only case labels linked to a complete, explicitly consenting exit survey."""
import argparse
import json
from datetime import datetime
from pathlib import Path

from survey.server import Answer, ExitAnswer


def formal_rows(directory):
    consent = {}
    for path in directory.glob("exit-*.json"):
        record = json.loads(path.read_text(encoding="utf-8-sig"))
        fields = {k: v for k, v in record.items() if k in ExitAnswer.model_fields}
        exit_answer = ExitAnswer.model_validate(fields)
        if record["data_use"] == "formal" and exit_answer.formal_consent:
            reader = str(exit_answer.reader_id)
            if path.stem != "exit-" + reader:
                raise ValueError("結束問卷檔名與識別碼不符")
            consent[reader] = (datetime.fromisoformat(record["submitted_at"].replace("Z", "+00:00")), exit_answer)
    for path in sorted(directory.glob("*.json")):
        if path.stem.startswith("exit-"):
            continue
        record = json.loads(path.read_text(encoding="utf-8-sig"))
        permission = consent.get(record.get("reader_id"))
        if not permission or datetime.fromisoformat(record["submitted_at"].replace("Z", "+00:00")) > permission[0]:
            continue
        fields = {k: v for k, v in record.items() if k in Answer.model_fields}
        case = Answer.model_validate(fields)
        yield {**case.model_dump(mode="json", exclude_unset=True), "image_sha256":record["image_sha256"],
               "data_use":"formal", "experience":permission[1].experience.model_dump()}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("private_directory", type=Path)
    parser.add_argument("new_jsonl", type=Path)
    args = parser.parse_args()
    rows = list(formal_rows(args.private_directory))
    with args.new_jsonl.open("x", encoding="utf-8") as target:
        for row in rows:
            target.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(f"已匯出 {len(rows)} 筆具名同意的病例判讀")
