const $ = (id) => document.getElementById(id);
import { setupExitSurvey } from "./exit-survey.js?v=1";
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
const clues = {
  G: "青光眼樣視盤",
  A: "黃斑退化線索",
  H: "高血壓性血管變化",
  M: "高度近視眼底",
  C: "介質混濁",
  DME: "黃斑水腫風險",
  none: "未見上述線索",
  uncertain: "無法判定",
};
const titles = [
  "選擇您的身分",
  "獨立判讀",
  "確認這份判讀",
  "您的判讀與 AI 比對",
];
const storageKey = "dr-sight-study-b-v1";
let state,
  caseIds,
  api,
  busy = false,
  imageReady = false;
function options(target, choices, name, type) {
  for (const [value, text] of Object.entries(choices)) {
    const input = document.createElement("input");
    Object.assign(input, { type, name, value, disabled: true, required: type === "radio" });
    const label = document.createElement("label");
    label.className = "choice";
    label.append(input, text);
    $(target).append(label);
  }
}
options("roles", roles, "role", "radio");
options("grades", grades, "grade", "radio");
options("lesions", lesions, "lesion", "checkbox");
options("clues", clues, "clue", "checkbox");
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
  state.clues = [];
  state.version = "B2";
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
function describe(values, labels) {
  return values.length ? values.map((key) => labels[key]).join("、") : "未填答";
}
function selectView(view) {
  const original = view === "original";
  const photo = $("fundus");
  const review = $("feedback-image");
  photo.hidden = !original;
  review.hidden = original;
  const id = state.order[state.index];
  if (!original) {
    review.alt =
      view === "marked" ? "AI 病灶標註及解剖定位" : "疑似病灶局部原圖與疊圖";
    review.src = new URL(
      "feedback/" + id + "-" + view + ".jpg",
      document.baseURI,
    ).href;
  }
  $("original").href = original ? photo.src : review.src;
  for (const button of $("image-tools").querySelectorAll("button"))
    button.setAttribute("aria-pressed", String(button.dataset.view === view));
}
$("image-tools").addEventListener("click", (event) => {
  if (event.target.dataset.view && state.step === 3)
    selectView(event.target.dataset.view);
});
$("feedback-image").onerror = () => {
  selectView("original");
  $("message").textContent = "標註圖載入失敗，已切回原圖，可再試一次。";
};
function showFeedback() {
  const ref = state.receipt.model_reference;
  $("reader-grade").textContent = grades[state.grade];
  $("model-grade").textContent = grades[ref.dr_grade];
  const delta = Number(ref.dr_grade) - Number(state.grade);
  $("grade-note").textContent = state.receipt.grade_agreement
    ? "這一例，您與 AI 的 DR 分級一致。"
    : Number.isFinite(delta)
      ? "這一例，AI 分級比您的判讀" +
        (delta > 0 ? "高 " : "低 ") +
        Math.abs(delta) +
        " 級。"
      : "這一例，您與 AI 對影像能否分級有不同判斷。";
  $("findings").hidden = !ref.lesion_counts;
  if (ref.lesion_counts) {
    const detected = Object.keys(ref.lesion_counts).filter(
      (code) => ref.lesion_counts[code] > 0,
    );
    const modelLesions = detected
      .map((code) => lesions[code] + "（" + ref.lesion_counts[code] + " 區）")
      .join("、");
    const rows = [
      [
        "四類病灶",
        describe(state.lesions, lesions),
        modelLesions || "未標出四類病灶",
      ],
      [
        "其他線索",
        describe(state.clues || [], clues),
        ref.clues.map((code) => clues[code]).join("、") || "未觸發所列提示",
      ],
    ];
    $("findings-body").replaceChildren(
      ...rows.map(([topic, reader, model]) => {
        const tr = document.createElement("tr");
        const th = document.createElement("th");
        th.scope = "row";
        th.textContent = topic;
        tr.append(th);
        for (const value of [
          reader,
          ref.assessed ? model : "影像無法可靠評估",
        ]) {
          const td = document.createElement("td");
          td.textContent = value;
          tr.append(td);
        }
        return tr;
      }),
    );
    const extra = detected.filter((code) => !state.lesions.includes(code));
    const readerOnly = state.lesions.filter(
      (code) => code in ref.lesion_counts && !detected.includes(code),
    );
    $("look-again").textContent = !ref.assessed
      ? (ref.clues.includes("C") ? "模型偵測到介質混濁線索。" : "") +
        "AI 將這張影像列為無法分級，可回看原圖的清晰度與可見範圍。"
      : extra.length
        ? "AI 標出了" +
          describe(extra, lesions) +
          "，可切換到局部放大，檢視對應區域。"
        : readerOnly.length
          ? "您觀察到的" +
            describe(readerOnly, lesions) +
            "未被模型標出，可對照原圖再看一次。"
          : detected.length
            ? "可切換局部放大，對照您和模型都注意到的病灶。"
            : "可對照原圖與標註圖，查看 AI 定位的視盤與黃斑位置。";
    $("image-tools").hidden = !ref.assessed;
    $("image-tools").querySelector('[data-view="detail"]').hidden =
      !detected.length;
  }
  const count = state.index + 1,
    total = state.order.length;
  $("completion-label").textContent =
    count === total
      ? "已完成全部 " + total + " 例，感謝您的判讀。"
      : "已完成 " + count + " / " + total + " 例，可在此結束或繼續下一例。";
  $("case-progress").max = total;
  $("case-progress").value = count;
  $("finish-study").hidden = false;
}
function draw(focus = false) {
  const step = state.step;
  $("finish-study").hidden = true;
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
          : (input.name === "clue" ? state.clues : state.lesions).includes(
              input.value,
            );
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
  $("image-tools").hidden = true;
  selectView("original");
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
      ["其他影像線索", describe(state.clues, clues)],
    ]);
  if (step === 3) {
    showFeedback();
  }
  showExit();
  if (focus) $("heading").focus({ preventScroll: false });
  save();
}
const showExit = setupExitSurvey(() => state, () => api, save);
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
  if (el.name === "lesion" || el.name === "clue") {
    const group = el.name === "lesion" ? "lesions" : "clues";
    const exclusive = ["none", "uncertain"];
    if (el.checked)
      for (const box of $(group).querySelectorAll("input")) {
        if (
          box !== el &&
          (exclusive.includes(el.value) || exclusive.includes(box.value))
        )
          box.checked = false;
      }
    state[group] = [...$(group).querySelectorAll(":checked")].map(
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
          survey_version: state.version,
          ...(state.version === "B2" ? { clues: state.clues } : {}),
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
  if (state.step === 1) $("fundus").scrollIntoView({ block: "start" });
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
  if (state?.order?.every((id) => caseIds.includes(id))) {
    const added = caseIds.filter((id) => !state.order.includes(id));
    state.order.push(...added);
    state.clues ??= [];
    state.version ??= state.pending ? "B1" : "B2";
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
