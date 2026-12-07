"""Standalone research survey. Public routes expose only the fixed case and intake."""
import hashlib
import json
import os
import sqlite3
from contextlib import asynccontextmanager, closing
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal
from uuid import UUID

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "docs"
REFERENCES = json.loads(Path(__file__).with_name("references.json").read_text(encoding="utf-8"))


class Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    submission_id: UUID
    reader_id: UUID
    case_id: str = Field(pattern=r"^B-[a-f0-9]{8}$")
    survey_version: Literal["B1", "B2"]
    consent: Literal[True]
    role: Literal["intern", "physician", "specialist", "ophthalmologist"]
    dr_grade: Literal["0", "1", "2", "3", "4", "ungradable"]
    lesions: list[Literal["MA", "HE", "EX", "CWS", "none", "uncertain"]] = Field(min_length=1, max_length=4)
    clues: list[Literal["G", "A", "H", "M", "C", "DME", "none", "uncertain"]] = Field(default_factory=list, max_length=6)

    @model_validator(mode="after")
    def check_version(self):
        if ("clues" in self.model_fields_set) != (self.survey_version == "B2"):
            raise ValueError("題組版本與疾病線索欄位不符")
        return self

    @field_validator("lesions", "clues")
    @classmethod
    def validate_lesions(cls, values):
        if len(values) != len(set(values)) or (len(values) > 1 and {"none", "uncertain"}.intersection(values)):
            raise ValueError("不確定與未見病灶須單獨選取")
        return sorted(values)


def database_path():
    return Path(os.environ.get("SURVEY_DB", ROOT / "runtime" / "survey" / "responses.sqlite3"))


@asynccontextmanager
async def lifespan(app):
    for case_id, reference in REFERENCES.items():
        image = STATIC / "cases" / (case_id + ".jpg")
        if hashlib.sha256(image.read_bytes()).hexdigest() != reference["image_sha256"]:
            raise RuntimeError("案例影像與模型參考版本不符")
    path = database_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS responses (id TEXT PRIMARY KEY, record TEXT NOT NULL)")
    yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(CORSMiddleware, allow_origins=["https://leon80148.github.io"],
                   allow_methods=["POST"], allow_headers=["Content-Type"])


@app.get("/config.json")
def local_config():
    return {"responses": "/responses"}


def write_json_copy(directory, record):
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / (record["submission_id"] + ".json")
    with NamedTemporaryFile(dir=directory, delete=False, mode="w", encoding="utf-8") as stream:
        temporary = Path(stream.name)
        try:
            json.dump(record, stream, ensure_ascii=False, indent=2)
            stream.close()
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)


@app.post("/responses")
def submit(answer: Answer):
    fields = answer.model_dump(mode="json", exclude_unset=True)
    key = fields["submission_id"]
    reference = REFERENCES.get(answer.case_id)
    if reference is None:
        raise HTTPException(422, "案例不存在")
    record = dict(fields, submitted_at=datetime.now(timezone.utc).isoformat(), image_sha256=reference["image_sha256"],
                  model_reference=reference, grade_agreement=(answer.dr_grade == reference["dr_grade"]))
    try:
        with closing(sqlite3.connect(database_path(), timeout=10)) as db, db:
            db.execute("INSERT INTO responses VALUES (?, ?) ON CONFLICT(id) DO NOTHING", (key, json.dumps(record)))
            saved = json.loads(db.execute("SELECT record FROM responses WHERE id=?", (key,)).fetchone()[0])
            if any(saved[name] != value for name, value in fields.items()):
                raise HTTPException(409, "此回覆已送出，內容與先前紀錄不同。")
        if directory := os.environ.get("SURVEY_JSON_DIR"):
            write_json_copy(Path(directory), saved)
    except (sqlite3.Error, OSError) as exc:
        raise HTTPException(503, "暫時無法確認儲存，請稍後重試。") from exc
    return {"submission_id": key, "model_reference": saved["model_reference"], "grade_agreement": saved["grade_agreement"]}


app.mount("/", StaticFiles(directory=STATIC, html=True))


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="將所有回覆匯出為個別 JSON，亦可補同步既有回覆")
    parser.add_argument("directory", type=Path)
    destination = parser.parse_args().directory
    with closing(sqlite3.connect(database_path().resolve().as_uri() + "?mode=ro", uri=True)) as db:
        count = 0
        for (row,) in db.execute("SELECT record FROM responses ORDER BY id"):
            write_json_copy(destination, json.loads(row))
            count += 1
    print(f"已匯出 {count} 筆至 {destination.resolve()}")
