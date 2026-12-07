// Deploy as owner, accessible to anyone. Only the owner receives Drive permissions.
function doGet() {
  return jsonReply({study:"Dr Sight Lite B2", exit_version:1, status:"ready"});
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
  if (a.kind === "exit_v1") return parseExit(a);
  const keys = ["case_id","consent","dr_grade","lesions","reader_id","role","submission_id","survey_version"];
  const expanded = a.survey_version === "B2";
  if (expanded) keys.splice(1,0,"clues");
  const uuid = /^[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/;
  if (Object.keys(a).sort().join() !== keys.join() || a.consent !== true || (!expanded && a.survey_version !== "B1") ||
      !uuid.test(a.submission_id) || !uuid.test(a.reader_id) || !Object.prototype.hasOwnProperty.call(REFERENCES,a.case_id) ||
      !["intern","physician","specialist","ophthalmologist"].includes(a.role) ||
      !["0","1","2","3","4","ungradable"].includes(a.dr_grade) || !Array.isArray(a.lesions) ||
      a.lesions.length < 1 || a.lesions.length > 4 || new Set(a.lesions).size !== a.lesions.length ||
      a.lesions.some(x => !["MA","HE","EX","CWS","none","uncertain"].includes(x)) ||
      (a.lesions.length > 1 && a.lesions.some(x => ["none","uncertain"].includes(x)))) throw Error("invalid");
  a.lesions.sort();
  if (expanded) {
    if (!Array.isArray(a.clues) || a.clues.length > 6 || new Set(a.clues).size !== a.clues.length ||
        a.clues.some(x => !["G","A","H","M","C","DME","none","uncertain"].includes(x)) ||
        (a.clues.length > 1 && a.clues.some(x => ["none","uncertain"].includes(x)))) throw Error("invalid");
    a.clues.sort();
  }
  return a;
}

function parseExit(a) {
  const uuid = /^[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/;
  const fields = ["kind","submission_id","reader_id","last_submission_id","formal_consent","experience"];
  if (typeof a.formal_consent !== "boolean" ||
      ![a.submission_id,a.reader_id,a.last_submission_id].every(x => typeof x === "string" && uuid.test(x))) throw Error("invalid");
  if (a.formal_consent) {
    fields.push("contact");
    const limits = {name:80,workplace:160,position:100,email:254};
    if (Object.keys(a.contact).sort().join() !== Object.keys(limits).sort().join()) throw Error("invalid");
    for (const key of Object.keys(limits)) {
      if (typeof a.contact[key] !== "string") throw Error("invalid");
      a.contact[key] = a.contact[key].trim();
      if (!a.contact[key] || a.contact[key].length > limits[key]) throw Error("invalid");
    }
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(a.contact.email)) throw Error("invalid");
  }
  if (Object.keys(a).sort().join() !== fields.sort().join() ||
      Object.keys(a.experience).sort().join() !== "agreement,overcall,undercall,usefulness" ||
      !["","unsure","none","little","moderate","useful","very_useful"].includes(a.experience.usefulness) ||
      !["agreement","overcall","undercall"].every(k => ["","unsure","never","rarely","sometimes","often","always"].includes(a.experience[k]))) throw Error("invalid");
  return a;
}

// Only called with validated UUID-derived names.
function readRecord(folder, name) {
  const files = Drive.Files.list({q:"'" + folder + "' in parents and trashed=false and name='" + name + "'",fields:"files(id)",pageSize:1}).files || [];
  if (!files.length) return null;
  const media = Drive.Files.get(files[0].id,{alt:"media"});
  if (typeof media === "string") return JSON.parse(media);
  if (typeof media.getContentText === "function") return JSON.parse(media.getContentText());
  if (typeof media.getDataAsString === "function") return JSON.parse(media.getDataAsString("UTF-8"));
  return media;
}

function createRecord(folder, name, record) {
  Drive.Files.create({name:name,parents:[folder],mimeType:"application/json"}, Utilities.newBlob(JSON.stringify(record,null,2),"application/json",name));
}

function saveExit(folder, a) {
  const last = readRecord(folder, a.last_submission_id + ".json");
  if (!last || last.reader_id !== a.reader_id) return jsonReply({error:"invalid_receipt"});
  const name = "exit-" + a.reader_id + ".json";
  let record = readRecord(folder,name);
  if (!record) {
    record = Object.assign({},a,{submitted_at:new Date().toISOString(),data_use:a.formal_consent ? "formal" : "reference"});
    createRecord(folder,name,record);
  }
  if (record.submission_id !== a.submission_id) return jsonReply({error:"already_closed"});
  return jsonReply({submission_id:record.submission_id,data_use:record.data_use});
}

function doPost(e) {
  let a;
  try { a = parseAnswer(e); } catch (_) { return jsonReply({error:"invalid_answer"}); }
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(15000)) return jsonReply({error:"retry"});
  try {
    const folder = responseFolder();
    if (a.kind === "exit_v1") return saveExit(folder,a);
    const name = a.submission_id + ".json";
    let record = readRecord(folder,name);
    if (record) {
      if (Object.keys(a).some(k => JSON.stringify(a[k]) !== JSON.stringify(record[k]))) return jsonReply({error:"conflict"});
    } else {
      const ref = REFERENCES[a.case_id];
      record = Object.assign({}, a, {submitted_at:new Date().toISOString(), image_sha256:ref.image_sha256,
        model_reference:ref, grade_agreement:a.dr_grade === ref.dr_grade});
      createRecord(folder,name,record);
    }
    return jsonReply({submission_id:record.submission_id, model_reference:record.model_reference, grade_agreement:record.grade_agreement});
  } finally { lock.releaseLock(); }
}
const REFERENCES = {
  "B-9684ae9f": {
    "dr_grade": "4",
    "image_sha256": "9684ae9faed4640d6e7a616cabc8ad48d381e7093caf8c41298a4b73c6d69214",
    "model_version": "onnx-suite-v2.2-dual-doc-calibrated",
    "lesion_counts": {
      "CWS": 0,
      "EX": 18,
      "HE": 1,
      "MA": 0
    },
    "clues": [
      "DME"
    ],
    "assessed": true
  },
  "B-454d1f47": {
    "dr_grade": "0",
    "image_sha256": "454d1f478f6f4d111e0fa5c9928f034e43c845ab81bc9206bda606058aeb4c6a",
    "model_version": "onnx-suite-v2.2-dual-doc-calibrated",
    "lesion_counts": {
      "CWS": 0,
      "EX": 0,
      "HE": 1,
      "MA": 0
    },
    "clues": [],
    "assessed": true
  },
  "B-fecaefbf": {
    "dr_grade": "ungradable",
    "image_sha256": "fecaefbf16aa23eac3de5a9d9dd8eac80cb643a6fa85c56f094db6de077867b0",
    "model_version": "onnx-suite-v2.2-dual-doc-calibrated",
    "lesion_counts": {
      "CWS": 0,
      "EX": 0,
      "HE": 4,
      "MA": 0
    },
    "clues": [
      "C"
    ],
    "assessed": false
  },
  "B-1293b03f": {
    "dr_grade": "0",
    "image_sha256": "1293b03fb4d3a62c4897d18cc43837a5b424aff39e9bc7bc11a6b79d5c63ddaf",
    "model_version": "onnx-suite-v2.2-dual-doc-calibrated",
    "lesion_counts": {
      "CWS": 0,
      "EX": 0,
      "HE": 2,
      "MA": 0
    },
    "clues": [],
    "assessed": true
  },
  "B-c7edee7e": {
    "dr_grade": "0",
    "image_sha256": "c7edee7e96aae28d2f2b5e64735b8d16363c5b06e5e95cf3b9d0e5d8c071ea16",
    "model_version": "onnx-suite-v2.2-dual-doc-calibrated",
    "lesion_counts": {
      "CWS": 0,
      "EX": 1,
      "HE": 6,
      "MA": 0
    },
    "clues": [
      "M",
      "DME"
    ],
    "assessed": true
  },
  "B-3d6239b8": {
    "dr_grade": "1",
    "image_sha256": "3d6239b80fffea9963016c54a9b5e8391b5ae45b3a41b8e6a516c61a793a6d03",
    "model_version": "onnx-suite-v2.2-dual-doc-calibrated",
    "lesion_counts": {
      "CWS": 0,
      "EX": 0,
      "HE": 1,
      "MA": 3
    },
    "clues": [],
    "assessed": true
  },
  "B-ab982217": {
    "dr_grade": "4",
    "image_sha256": "ab982217c6f29549f8b7e95d126ff3aefe87ac0d50455fed911321cf9d944fd4",
    "model_version": "onnx-suite-v2.2-dual-doc-calibrated",
    "lesion_counts": {
      "CWS": 0,
      "EX": 0,
      "HE": 2,
      "MA": 2
    },
    "clues": [],
    "assessed": true
  },
  "B-49100aed": {
    "dr_grade": "1",
    "image_sha256": "49100aed69415efaa563cf51b0b82e617bce5251f5a080c7dbeca57f762d023f",
    "model_version": "onnx-suite-v2.2-dual-doc-calibrated",
    "lesion_counts": {
      "CWS": 0,
      "EX": 0,
      "HE": 3,
      "MA": 1
    },
    "clues": [],
    "assessed": true
  },
  "B-0aeb9069": {
    "dr_grade": "2",
    "image_sha256": "0aeb9069f0630bea6f28057800c75c403a02a7f63d032b94d933ea8b8faad12e",
    "model_version": "onnx-suite-v2.2-dual-doc-calibrated",
    "lesion_counts": {
      "CWS": 0,
      "EX": 2,
      "HE": 1,
      "MA": 2
    },
    "clues": [
      "DME"
    ],
    "assessed": true
  },
  "B-56376d2f": {
    "dr_grade": "2",
    "image_sha256": "56376d2ffee927317b2a2fe380bd15983d544e07f52b895f12a083d0fea074d6",
    "model_version": "onnx-suite-v2.2-dual-doc-calibrated",
    "lesion_counts": {
      "CWS": 1,
      "EX": 0,
      "HE": 2,
      "MA": 0
    },
    "clues": [],
    "assessed": true
  },
  "B-9582b361": {
    "dr_grade": "0",
    "image_sha256": "9582b361b3c81bcea62fd10809b658598c9f2334155ee4b5e536f6e84d4e1176",
    "model_version": "onnx-suite-v2.2-dual-doc-calibrated",
    "lesion_counts": {
      "CWS": 0,
      "EX": 11,
      "HE": 4,
      "MA": 0
    },
    "clues": [
      "M",
      "DME"
    ],
    "assessed": true
  },
  "B-370d592e": {
    "dr_grade": "2",
    "image_sha256": "370d592e43d3d2aa2199e82ed455092122d30f775b140f06dec0f2daedfae90f",
    "model_version": "onnx-suite-v2.2-dual-doc-calibrated",
    "lesion_counts": {
      "CWS": 0,
      "EX": 8,
      "HE": 0,
      "MA": 0
    },
    "clues": [],
    "assessed": true
  },
  "B-2c515262": {
    "dr_grade": "0",
    "image_sha256": "2c5152629a5dff9a8a84e2aa7a15777d0c2b1f8e2c04ccc8047b15387def8a56",
    "model_version": "onnx-suite-v2.2-dual-doc-calibrated",
    "lesion_counts": {
      "CWS": 0,
      "EX": 0,
      "HE": 0,
      "MA": 2
    },
    "clues": [
      "G"
    ],
    "assessed": true
  },
  "B-3e3be2e5": {
    "dr_grade": "0",
    "image_sha256": "3e3be2e534cb8006bc51fee2617e0ad2602776b7f9dcec96643b2e8c42e13687",
    "model_version": "onnx-suite-v2.2-dual-doc-calibrated",
    "lesion_counts": {
      "CWS": 0,
      "EX": 40,
      "HE": 5,
      "MA": 0
    },
    "clues": [
      "A",
      "DME"
    ],
    "assessed": true
  },
  "B-32aca1af": {
    "dr_grade": "2",
    "image_sha256": "32aca1af01273f219b2a8412a2481d053afac7d3b7110983b3557c4726a0e55a",
    "model_version": "onnx-suite-v2.2-dual-doc-calibrated",
    "lesion_counts": {
      "CWS": 3,
      "EX": 7,
      "HE": 6,
      "MA": 1
    },
    "clues": [
      "H",
      "DME"
    ],
    "assessed": true
  },
  "B-426179b3": {
    "dr_grade": "4",
    "image_sha256": "426179b3b77c22fcdc99630a12ed2a526d93fb6758b1ff57e3a70e5631d0e0b5",
    "model_version": "onnx-suite-v2.2-dual-doc-calibrated",
    "lesion_counts": {
      "CWS": 3,
      "EX": 7,
      "HE": 28,
      "MA": 0
    },
    "clues": [
      "M"
    ],
    "assessed": true
  },
  "B-0320763a": {
    "dr_grade": "0",
    "image_sha256": "0320763a460fe681d0fd072cb8531dea94dc586c16a2d7989d9b345b65fc4129",
    "model_version": "onnx-suite-v2.2-dual-doc-calibrated",
    "lesion_counts": {
      "CWS": 0,
      "EX": 0,
      "HE": 0,
      "MA": 0
    },
    "clues": [
      "C"
    ],
    "assessed": true
  },
  "B-0c3c989a": {
    "dr_grade": "0",
    "image_sha256": "0c3c989ab3291302ab8bbe4aa9cf86e67bc9ccc2f5f34b27ac1c15d262ddf0e7",
    "model_version": "onnx-suite-v2.2-dual-doc-calibrated",
    "lesion_counts": {
      "CWS": 0,
      "EX": 0,
      "HE": 0,
      "MA": 0
    },
    "clues": [],
    "assessed": true
  },
  "B-2bdfb583": {
    "dr_grade": "0",
    "image_sha256": "2bdfb5835f644b209dd341f5e1b3fee0f08f1709807a212923ecbed464914ca7",
    "model_version": "onnx-suite-v2.2-dual-doc-calibrated",
    "lesion_counts": {
      "CWS": 0,
      "EX": 0,
      "HE": 0,
      "MA": 0
    },
    "clues": [],
    "assessed": true
  },
  "B-073917dc": {
    "dr_grade": "0",
    "image_sha256": "073917dc4115ea60a05a78b345f2ff32f8327a6eac03dc396fdd96a67297c3f5",
    "model_version": "onnx-suite-v2.2-dual-doc-calibrated",
    "lesion_counts": {
      "CWS": 6,
      "EX": 207,
      "HE": 2,
      "MA": 2
    },
    "clues": [
      "DME"
    ],
    "assessed": true
  }
};
