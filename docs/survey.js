const $ = (id) => document.getElementById(id);
const roles = {
  intern: "實習醫師",
  physician: "醫師",
  specialist: "專科醫師",
  ophthalmologist: "眼科專科醫師",
};
const grades = {
  0: "0 · 無明顯 DR",
  1: "1 · 輕度 NPDR",
  2: "2 · 中度 NPDR",
  3: "3 · 重度 NPDR",
  4: "4 · 增殖性 DR",
  ungradable: "無法分級",
};
const lesions = {
  MA: "微血管瘤",
  HE: "出血",
  EX: "硬性滲出物",
  CWS: "棉絮斑",
  none: "未見上述病灶",
  uncertain: "無法判定",
};
const titles = ["選擇您的身分", "獨立判讀", "確認這份判讀", "已收到您的判讀"];
const storageKey = "dr-sight-study-b-v1";
let state,
  caseIds,
  api,
  busy = false,
  imageReady = false;
function options(target, choices, name, type) {
  for (const [value, text] of Object.entries(choices)) {
    const input = document.createElement("input");
    Object.assign(input, { type, name, value, required: type === "radio" });
    const label = document.createElement("label");
    label.className = "choice";
    label.append(input, text);
    $(target).append(label);
  }
}
options("roles", roles, "role", "radio");
options("grades", grades, "grade", "radio");
options("lesions", lesions, "lesion", "checkbox");
function save() {
  try {
    sessionStorage.setItem(storageKey, JSON.stringify(state));
  } catch {
    /* In-memory flow remains usable. */
  }
}
function newQuestion() {
  state.submission = crypto.randomUUID();
  state.grade = "";
  state.lesions = [];
  state.pending = false;
  state.receipt = null;
}
function setRows(id, pairs) {
  const elements = pairs.flatMap(([label, value]) => {
    const dt = document.createElement("dt"),
      dd = document.createElement("dd");
    dt.textContent = label;
    dd.textContent = value;
    return [dt, dd];
  });
  $(id).replaceChildren(...elements);
}
function draw(focus = false) {
  const step = state.step;
  const sections = ["identity", "reading", "review", "receipt"];
  sections.forEach((id, index) => {
    $(id).hidden = index !== step;
    for (const el of $(id).querySelectorAll("input"))
      el.disabled = index !== step;
  });
  for (const input of $("form").querySelectorAll("input[name]")) {
    input.checked =
      input.name === "role"
        ? input.value === state.role
        : input.name === "grade"
          ? input.value === state.grade
          : state.lesions.includes(input.value);
  }
  $("consent").checked = state.consent;
  $("heading").textContent = titles[step];
  $("progress").textContent = step === 3 ? "✓" : step + 1 + " / 3";
  const id = state.order[state.index];
  const url = new URL("cases/" + id + ".jpg", document.baseURI).href;
  if ($("fundus").src !== url) {
    imageReady = false;
    $("fundus").src = url;
    $("original").href = url;
  }
  $("case-label").textContent =
    "案例 " +
    String(caseIds.indexOf(id) + 1).padStart(2, "0") +
    " ／ 共 " +
    caseIds.length +
    " 例";
  $("back").hidden = step === 0 || step === 3 || state.pending;
  $("next").hidden = step === 3 && state.index + 1 === state.order.length;
  $("next").textContent = [
    "下一步",
    "確認判讀",
    state.pending ? "重試送出" : "送出判讀",
    "判讀下一例 →",
  ][step];
  $("next").disabled = busy || !imageReady;
  $("message").textContent = "";
  if (step === 2)
    setRows("summary", [
      ["自述身分", roles[state.role]],
      ["DR 分級", grades[state.grade]],
      ["可見病灶", state.lesions.map((x) => lesions[x]).join("、")],
    ]);
  if (step === 3) {
    setRows("comparison", [
      ["您的分級", grades[state.grade]],
      ["AI 模型分級", grades[state.receipt.model_reference.dr_grade]],
      [
        "比對結果",
        state.receipt.grade_agreement ? "兩者分級一致" : "兩者分級不同",
      ],
    ]);
    $("message").textContent =
      "本次已完成 " + (state.index + 1) + " 例，可在此結束。";
  }
  if (focus) $("heading").focus({ preventScroll: false });
  save();
}
$("fundus").onload = () => {
  imageReady = true;
  $("next").disabled = busy;
};
$("fundus").onerror = () => {
  $("message").textContent = "影像載入失敗，請重新整理後作答。";
  $("next").disabled = true;
};
$("form").addEventListener("change", (event) => {
  const el = event.target;
  if (el.name === "role") state.role = el.value;
  if (el.id === "consent") state.consent = el.checked;
  if (el.name === "grade") state.grade = el.value;
  if (el.name === "lesion") {
    const exclusive = ["none", "uncertain"];
    if (el.checked)
      for (const box of $("lesions").querySelectorAll("input")) {
        if (
          box !== el &&
          (exclusive.includes(el.value) || exclusive.includes(box.value))
        )
          box.checked = false;
      }
    state.lesions = [...$("lesions").querySelectorAll(":checked")].map(
      (box) => box.value,
    );
    $("message").textContent = "";
  }
  save();
});
$("back").onclick = () => {
  if (!busy && !state.pending) {
    state.step--;
    draw(true);
  }
};
$("form").onsubmit = async (event) => {
  event.preventDefault();
  if (busy || !imageReady) return;
  if (state.step === 1 && !state.lesions.length) {
    $("message").textContent = "請選擇可見病灶、未見上述病灶或無法判定。";
    $("lesions").querySelector("input").focus();
    return;
  }
  if (state.step === 2) {
    busy = true;
    state.pending = true;
    save();
    $("back").hidden = true;
    $("next").disabled = true;
    $("next").textContent = "送出中…";
    try {
      const contentType =
        new URL(api, location.href).origin === location.origin
          ? "application/json"
          : "text/plain";
      const response = await fetch(api, {
        method: "POST",
        headers: { "Content-Type": contentType },
        signal: AbortSignal.timeout(35000),
        body: JSON.stringify({
          case_id: state.order[state.index],
          submission_id: state.submission,
          reader_id: state.reader,
          survey_version: "B1",
          role: state.role,
          consent: state.consent,
          dr_grade: state.grade,
          lesions: state.lesions,
        }),
      });
      if (!response.ok) throw new Error();
      const result = await response.json();
      if (
        result.submission_id !== state.submission ||
        !(result.model_reference?.dr_grade in grades)
      )
        throw new Error();
      state.receipt = result;
    } catch {
      busy = false;
      draw();
      $("message").textContent =
        "尚未取得收件確認。答案已保留，請稍後按「重試送出」。";
      return;
    }
    busy = false;
  }
  if (state.step === 3) {
    if (state.index + 1 >= state.order.length) return;
    state.index++;
    newQuestion();
    state.step = 1;
  } else state.step++;
  draw(true);
};
async function init() {
  $("next").disabled = true;
  const [manifest, config] = await Promise.all(
    ["cases.json", "config.json"].map(async (name) => {
      const r = await fetch(name, { cache: "no-cache" });
      if (!r.ok) throw new Error();
      return r.json();
    }),
  );
  caseIds = manifest;
  api = config.responses;
  try {
    state = JSON.parse(sessionStorage.getItem(storageKey));
  } catch {
    state = null;
  }
  if (
    !state ||
    state.order.length !== caseIds.length ||
    !state.order.every((id) => caseIds.includes(id))
  ) {
    const order = [...caseIds];
    for (let i = order.length - 1; i > 0; i--) {
      const j = Math.floor(Math.random() * (i + 1));
      [order[i], order[j]] = [order[j], order[i]];
    }
    state = {
      order,
      index: 0,
      reader: crypto.randomUUID(),
      step: 0,
      role: "",
      consent: false,
    };
    newQuestion();
  }
  draw();
}
init().catch(() => {
  $("message").textContent = "問卷載入失敗，請重新整理。";
});
