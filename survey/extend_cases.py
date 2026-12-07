"""Extend the 12 B1 cases with eight distinct subjects, then render blind-review feedback."""
import argparse
import hashlib
import io
import json
import random
from collections import defaultdict
from pathlib import Path

from PIL import Image
from sight.analysis import extract_lesions, models, render
from sight.imaging import prepare, restore_labels
from sight.onnx_engine import run_onnx_assessment
from survey.prepare_cases import render_field, subject_key


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def graded_field(data):
    with Image.open(io.BytesIO(data)) as image:
        return run_onnx_assessment(*prepare(image), [], [])


def enrich(data, case, out):
    with Image.open(io.BytesIO(data)) as image:
        square, geometry, quality = prepare(image)
        labels, lesions, summary = extract_lesions(models.segment(square), geometry)
        result = run_onnx_assessment(square, geometry, quality, lesions, summary)
        grade = result["dr_grade"]
        counts = {r["code"]: r["count"] for r in summary}
        clues = [k for k, v in result["disease_scores"].items() if k != "D" and v["flagged"]]
        if any(r["code"] == "EX" and "黃斑" in r.get("anatomical_zone", "") for r in lesions):
            clues.append("DME")
        if grade != "ungradable":
            _, annotated, _, crops = render(image, restore_labels(labels, geometry), lesions, result["anatomy"])
            annotated.save(out / f"{case}-marked.jpg", quality=90)
            if crops is not None:
                crops.save(out / f"{case}-detail.jpg", quality=90)
        return dict(dr_grade=grade, image_sha256=hashlib.sha256(data).hexdigest(), model_version=result["model_revision"],
                    lesion_counts=counts, clues=clues, assessed=grade != "ungradable")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ["photo", "original_mapping", "b1_staging", "output"]:
        parser.add_argument(arg, type=Path)
    args = parser.parse_args()
    out = args.output
    out.mkdir(parents=True, exist_ok=False)
    (out / "feedback").mkdir()
    previous = load(args.original_mapping)["cases"]
    audit = load(args.b1_staging / "private-audit.json")
    excluded = {r["patient_key"] for r in previous + audit}
    known_files = {r["source_sha256"] for r in previous + audit}
    by_subject = defaultdict(list)
    for path in sorted(args.photo.rglob("*.jpg")):
        key = subject_key(path)
        if key not in excluded:
            by_subject[key].append(path)
    rng = random.Random(120720)
    keys = list(by_subject)
    rng.shuffle(keys)
    candidates = []
    for key in keys:
        path = rng.choice(by_subject[key])
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest in known_files:
            continue
        assessment = graded_field(render_field(path))
        candidates.append((path, key, digest, assessment["dr_grade"], assessment["disease_scores"]))
    selected = []
    def take(rows):
        available = [row for row in rows if row not in selected]
        if available:
            selected.append(available[0])
    for flag in ["G", "A", "H", "M", "C"]:
        take(sorted((r for r in candidates if r[4][flag]["flagged"] and r[3] != "ungradable"),
                    key=lambda r: -r[4][flag]["probability"]))
    take(r for r in candidates if r[3] == "3")
    normal = [r for r in candidates if r[3] == "0" and not any(s["flagged"] for s in r[4].values())]
    # A grade of zero alone does not imply a normal fundus. Screen the
    # segmentation as well before using a candidate as a low-finding example.
    quiet_count = 0
    for row in normal:
        with Image.open(io.BytesIO(render_field(row[0]))) as image:
            square, geometry, _ = prepare(image)
            _, regions, _ = extract_lesions(models.segment(square), geometry)
        if not regions and row not in selected:
            selected.append(row)
            quiet_count += 1
            if quiet_count == 2:
                break
    if not quiet_count:
        raise ValueError("No gradable low-finding comparison case was found")
    if len(selected) < 8:
        take(normal)
    for row in candidates:
        if len(selected) == 8:
            break
        take([row])
    if len(selected) != 8:
        raise ValueError("Need eight new subjects")
    originals = load(args.b1_staging / "cases.json")
    images = {case: (args.b1_staging / f"{case}.jpg").read_bytes() for case in originals}
    for path, key, digest, _, _ in selected:
        data = render_field(path)
        case = "B-" + hashlib.sha256(data).hexdigest()[:8]
        images[case] = data
        audit.append(dict(case_id=case, patient_key=key, source_sha256=digest))
    references = {}
    for case, data in images.items():
        (out / f"{case}.jpg").write_bytes(data)
        references[case] = enrich(data, case, out / "feedback")
    write(out / "references.json", references)
    write(out / "private-audit.json", audit)
    write(out / "cases.json", list(images))
    print(f"{len(images)} cases prepared from {len(candidates)} additional candidates", flush=True)


if __name__ == "__main__":
    main()
