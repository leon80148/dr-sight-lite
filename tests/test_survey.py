import json
import sqlite3
from uuid import uuid4

from fastapi.testclient import TestClient

from survey import server


def test_blind_submission_retry_and_export(tmp_path, monkeypatch):
    db = tmp_path / "responses.sqlite3"
    monkeypatch.setenv("SURVEY_DB", str(db))
    monkeypatch.setenv("SURVEY_JSON_DIR", str(tmp_path / "private"))
    with TestClient(server.app) as client:
        assert client.get("/").status_code == 200
        cases = client.get("/cases.json").json()
        assert set(cases) == set(server.REFERENCES)
        assert client.get("/references.json").status_code == 404
        case_id = cases[0]
        response_id = str(uuid4())
        fields = dict(submission_id=response_id, reader_id=str(uuid4()), case_id=case_id, survey_version="B1",
                      consent=True, role="intern", dr_grade="ungradable", lesions=["uncertain"])
        for invalid in [dict(consent=False), dict(role="bad"), dict(lesions=[]), dict(lesions=["MA", "none"]),
                        dict(case_id="B-ffffffff"), dict(patient_name="test")]:
            assert client.post("/responses", json={**fields, **invalid}).status_code == 422
        first = client.post("/responses", json=fields)
        assert first.status_code == 200
        assert client.post("/responses", json=fields).json() == first.json()
        assert client.post("/responses", json={**fields, "dr_grade":"0"}).status_code == 409
        assert client.get("/responses").status_code in {404, 405}
    with sqlite3.connect(db) as conn:
        rows = conn.execute("SELECT record FROM responses").fetchall()
    assert len(rows) == 1
    saved = json.loads(rows[0][0])
    assert saved == json.loads((tmp_path / "private" / (response_id + ".json")).read_text(encoding="utf-8"))
    assert saved["image_sha256"] == server.REFERENCES[case_id]["image_sha256"]
