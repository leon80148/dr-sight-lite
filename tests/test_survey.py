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


def test_expanded_study_feedback(tmp_path, monkeypatch):
    monkeypatch.setenv("SURVEY_DB", str(tmp_path / "study.sqlite3"))
    with TestClient(server.app) as client:
        cases = client.get("/cases.json").json()
        assert len(cases) == len(set(cases)) == 20
        fields = dict(submission_id=str(uuid4()), reader_id=str(uuid4()), case_id=cases[-1], survey_version="B2",
                      consent=True, role="physician", dr_grade="0", lesions=["none"], clues=["H", "A"])
        for invalid in [dict(clues=["H", "none"]), dict(clues=["G", "G"]), dict(clues=["other"]),
                        dict(survey_version="B1")]:
            assert client.post("/responses", json={**fields, **invalid}).status_code == 422
        response = client.post("/responses", json=fields)
        assert response.status_code == 200
        assert response.json()["model_reference"] == server.REFERENCES[cases[-1]]
        assert client.post("/responses", json={**fields, "clues":["A","H"]}).json() == response.json()
        assert client.post("/responses", json={**fields, "clues":[]}).status_code == 409
        for case, ref in server.REFERENCES.items():
            marked = client.get(f"/feedback/{case}-marked.jpg")
            detail = client.get(f"/feedback/{case}-detail.jpg")
            assert (marked.status_code == 200) == ref["assessed"]
            assert (detail.status_code == 200) == (ref["assessed"] and any(ref["lesion_counts"].values()))
def test_exit_consent_and_formal_export(tmp_path, monkeypatch):
    from survey.export_formal import formal_rows

    directory = tmp_path / "private"
    monkeypatch.setenv("SURVEY_DB", str(tmp_path / "responses.db"))
    monkeypatch.setenv("SURVEY_JSON_DIR", str(directory))
    with TestClient(server.app) as client:
        for mode in ["unnamed", "formal", "unfinished"]:
            reader, case_id, finish_id = (str(uuid4()) for _ in range(3))
            answer = dict(reader_id=reader, submission_id=case_id, case_id=next(iter(server.REFERENCES)), survey_version="B2",
                          role="physician", dr_grade="0", lesions=["none"], clues=[], consent=True)
            assert client.post("/responses",json=answer).status_code == 200
            if mode == "unfinished":
                continue
            contact = dict(name="Test", workplace="Example", position="Resident", email="qa@example.invalid")
            exit_answer = dict(kind="exit_v1", reader_id=reader, last_submission_id=case_id, submission_id=finish_id,
                               formal_consent=False, experience=dict(usefulness="useful", agreement="often", undercall="unsure", overcall=""))
            assert client.post("/responses",json={**exit_answer,"contact":contact}).status_code == 422
            assert client.post("/responses",json={**exit_answer,"formal_consent":True}).status_code == 422
            assert client.post("/responses",json={**exit_answer,"reader_id":str(uuid4())}).status_code == 422
            if mode == "formal":
                exit_answer.update(formal_consent=True, contact=contact)
                for key in contact:
                    assert client.post("/responses",json={**exit_answer,"contact":{**contact,key:" "}}).status_code == 422
            expected = {"data_use":"formal" if mode=="formal" else "reference","submission_id":finish_id}
            for _ in range(2):
                assert client.post("/responses",json=exit_answer).json() == expected
            assert client.post("/responses",json={**exit_answer,"submission_id":str(uuid4())}).status_code == 409
    rows = list(formal_rows(directory))
    assert len(rows) == 1 and rows[0]["data_use"] == "formal"
    assert "contact" not in rows[0] and "qa@example.invalid" not in json.dumps(rows)
