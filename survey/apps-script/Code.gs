// Deploy as owner, accessible to anyone. Only the owner receives Drive permissions.
function doGet() {
  return jsonReply({study:"Dr Sight Lite B1", status:"ready"});
}

function jsonReply(data) {
  return ContentService.createTextOutput(JSON.stringify(data)).setMimeType(ContentService.MimeType.JSON);
}

// Called under the script lock. Keep the folder private in the owner's My Drive.
function responseFolder() {
  const properties = PropertiesService.getScriptProperties();
  const id = properties.getProperty("responseFolderId");
  if (id) return id;
  const folder = Drive.Files.create({name:"Dr Sight Lite 判讀回覆 B1", mimeType:"application/vnd.google-apps.folder"});
  properties.setProperty("responseFolderId", folder.id);
  return folder.id;
}

function parseAnswer(e) {
  if (!e || !e.postData || e.postData.length > 3072) throw Error("invalid");
  const a = JSON.parse(e.postData.contents);
  const keys = ["case_id","consent","dr_grade","lesions","reader_id","role","submission_id","survey_version"];
  const uuid = /^[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/;
  if (Object.keys(a).sort().join() !== keys.join() || a.consent !== true || a.survey_version !== "B1" ||
      !uuid.test(a.submission_id) || !uuid.test(a.reader_id) || !Object.prototype.hasOwnProperty.call(REFERENCES,a.case_id) ||
      !["intern","physician","specialist","ophthalmologist"].includes(a.role) ||
      !["0","1","2","3","4","ungradable"].includes(a.dr_grade) || !Array.isArray(a.lesions) ||
      a.lesions.length < 1 || a.lesions.length > 4 || new Set(a.lesions).size !== a.lesions.length ||
      a.lesions.some(x => !["MA","HE","EX","CWS","none","uncertain"].includes(x)) ||
      (a.lesions.length > 1 && a.lesions.some(x => ["none","uncertain"].includes(x)))) throw Error("invalid");
  a.lesions.sort();
  return a;
}

function doPost(e) {
  let a;
  try { a = parseAnswer(e); } catch (_) { return jsonReply({error:"invalid_answer"}); }
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(15000)) return jsonReply({error:"retry"});
  try {
    const folder = responseFolder();
    const name = a.submission_id + ".json";
    const existing = Drive.Files.list({q:"'" + folder + "' in parents and trashed=false and name='" + name + "'",fields:"files(id)",pageSize:1}).files || [];
    let record;
    if (existing.length) {
      const media = Drive.Files.get(existing[0].id,{alt:"media"});
      if (typeof media === "string") record = JSON.parse(media);
      else if (typeof media.getContentText === "function") record = JSON.parse(media.getContentText());
      else if (typeof media.getDataAsString === "function") record = JSON.parse(media.getDataAsString("UTF-8"));
      else record = media;
      if (Object.keys(a).some(k => JSON.stringify(a[k]) !== JSON.stringify(record[k]))) return jsonReply({error:"conflict"});
    } else {
      const ref = REFERENCES[a.case_id];
      record = Object.assign({}, a, {submitted_at:new Date().toISOString(), image_sha256:ref.image_sha256,
        model_reference:ref, grade_agreement:a.dr_grade === ref.dr_grade});
      Drive.Files.create({name:name,parents:[folder],mimeType:"application/json"}, Utilities.newBlob(JSON.stringify(record,null,2),"application/json",name));
    }
    return jsonReply({submission_id:record.submission_id, model_reference:record.model_reference, grade_agreement:record.grade_agreement});
  } finally { lock.releaseLock(); }
}
const REFERENCES = {
  "B-9684ae9f": {
    "dr_grade": "4",
    "image_sha256": "9684ae9faed4640d6e7a616cabc8ad48d381e7093caf8c41298a4b73c6d69214",
    "model_version": "onnx-suite-v2.2-dual-doc-calibrated"
  },
  "B-454d1f47": {
    "dr_grade": "0",
    "image_sha256": "454d1f478f6f4d111e0fa5c9928f034e43c845ab81bc9206bda606058aeb4c6a",
    "model_version": "onnx-suite-v2.2-dual-doc-calibrated"
  },
  "B-fecaefbf": {
    "dr_grade": "ungradable",
    "image_sha256": "fecaefbf16aa23eac3de5a9d9dd8eac80cb643a6fa85c56f094db6de077867b0",
    "model_version": "onnx-suite-v2.2-dual-doc-calibrated"
  },
  "B-1293b03f": {
    "dr_grade": "0",
    "image_sha256": "1293b03fb4d3a62c4897d18cc43837a5b424aff39e9bc7bc11a6b79d5c63ddaf",
    "model_version": "onnx-suite-v2.2-dual-doc-calibrated"
  },
  "B-c7edee7e": {
    "dr_grade": "0",
    "image_sha256": "c7edee7e96aae28d2f2b5e64735b8d16363c5b06e5e95cf3b9d0e5d8c071ea16",
    "model_version": "onnx-suite-v2.2-dual-doc-calibrated"
  },
  "B-3d6239b8": {
    "dr_grade": "1",
    "image_sha256": "3d6239b80fffea9963016c54a9b5e8391b5ae45b3a41b8e6a516c61a793a6d03",
    "model_version": "onnx-suite-v2.2-dual-doc-calibrated"
  },
  "B-ab982217": {
    "dr_grade": "4",
    "image_sha256": "ab982217c6f29549f8b7e95d126ff3aefe87ac0d50455fed911321cf9d944fd4",
    "model_version": "onnx-suite-v2.2-dual-doc-calibrated"
  },
  "B-49100aed": {
    "dr_grade": "1",
    "image_sha256": "49100aed69415efaa563cf51b0b82e617bce5251f5a080c7dbeca57f762d023f",
    "model_version": "onnx-suite-v2.2-dual-doc-calibrated"
  },
  "B-0aeb9069": {
    "dr_grade": "2",
    "image_sha256": "0aeb9069f0630bea6f28057800c75c403a02a7f63d032b94d933ea8b8faad12e",
    "model_version": "onnx-suite-v2.2-dual-doc-calibrated"
  },
  "B-56376d2f": {
    "dr_grade": "2",
    "image_sha256": "56376d2ffee927317b2a2fe380bd15983d544e07f52b895f12a083d0fea074d6",
    "model_version": "onnx-suite-v2.2-dual-doc-calibrated"
  },
  "B-9582b361": {
    "dr_grade": "0",
    "image_sha256": "9582b361b3c81bcea62fd10809b658598c9f2334155ee4b5e536f6e84d4e1176",
    "model_version": "onnx-suite-v2.2-dual-doc-calibrated"
  },
  "B-370d592e": {
    "dr_grade": "2",
    "image_sha256": "370d592e43d3d2aa2199e82ed455092122d30f775b140f06dec0f2daedfae90f",
    "model_version": "onnx-suite-v2.2-dual-doc-calibrated"
  }
};
