"""Prepare the second reader-study set. Keep the private audit manifest outside docs/."""
import argparse
import hashlib
import io
import json
import random
import re
from pathlib import Path

from PIL import Image, ImageDraw
from sight.imaging import prepare
from sight.onnx_engine import onnx_manifest, run_onnx_assessment


def subject_key(path):
    identity = path.parent.name
    if identity in {"photo", "0"}:
        identity = re.split(r"_Retina", path.stem, flags=re.I)[0]
    return hashlib.sha256(identity.encode()).hexdigest()[:16]


def render_field(path):
    with Image.open(path) as source:
        if source.size != (4096, 3072):
            raise ValueError("Only the reviewed 4096 × 3072 camera layout is supported")
        radius = 1344
        cx, cy = source.width // 2, source.height // 2
        field = source.convert("RGB").crop((cx-radius, cy-radius, cx+radius, cy+radius))
        field = field.resize((1536, 1536), Image.Resampling.LANCZOS)
    mask = Image.new("L", field.size)
    ImageDraw.Draw(mask).ellipse((0, 0, 1535, 1535), fill=255)
    clean = Image.new("RGB", field.size)
    clean.paste(field, mask=mask)
    stream = io.BytesIO()
    clean.save(stream, "JPEG", quality=94, optimize=True)
    return stream.getvalue()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("photo", type=Path)
    parser.add_argument("previous_mapping", type=Path)
    parser.add_argument("output", type=Path, help="New private staging directory for review")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    previous = json.loads(args.previous_mapping.read_text(encoding="utf-8"))["cases"]
    excluded = {r["patient_key"] for r in previous}
    previous_files = {r["source_sha256"] for r in previous}
    subjects = {}
    for path in sorted(args.photo.rglob("*.jpg")):
        key = subject_key(path)
        if key not in excluded:
            subjects.setdefault(key, []).append(path)
    rng = random.Random(81207)
    keys = list(subjects)
    rng.shuffle(keys)
    candidates = []
    for key in keys[:48]:
        path = rng.choice(subjects[key])
        source_hash = hashlib.sha256(path.read_bytes()).hexdigest()
        if source_hash in previous_files:
            continue
        raw = render_field(path)
        with Image.open(io.BytesIO(raw)) as image:
            grade = run_onnx_assessment(*prepare(image), [], [])["dr_grade"]
        candidates.append((grade, key, source_hash, raw))
    groups = {}
    for row in candidates:
        groups.setdefault(row[0], []).append(row)
    selected = []
    while len(selected) < 12 and any(groups.values()):
        for group in groups.values():
            if group and len(selected) < 12:
                selected.append(group.pop())
    rng.shuffle(selected)
    references, audit = {}, []
    for grade, key, source_hash, raw in selected:
        digest = hashlib.sha256(raw).hexdigest()
        case_id = "B-" + digest[:8]
        (args.output / (case_id + ".jpg")).write_bytes(raw)
        references[case_id] = dict(dr_grade=grade, image_sha256=digest, model_version=onnx_manifest()["version"])
        audit.append(dict(case_id=case_id, patient_key=key, source_sha256=source_hash))
    for name, data in [("references", references), ("private-audit", audit), ("cases", list(references))]:
        (args.output / (name + ".json")).write_text(json.dumps(data, indent=2), encoding="utf-8")
    print(f"Selected {len(selected)} cases after excluding {len(excluded)} previous subjects")


if __name__ == "__main__":
    main()
