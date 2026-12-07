const byId = (id) => document.getElementById(id);
const frequency = {
  never: "從未",
  rarely: "偶爾",
  sometimes: "有時",
  often: "經常",
  always: "幾乎每例",
};
const questions = {
  usefulness: [
    "若用於您的臨床工作，您預期這項工具有多大幫助？",
    {
      none: "完全沒有幫助",
      little: "幫助不大",
      moderate: "有些幫助",
      useful: "很有幫助",
      very_useful: "非常有幫助",
    },
  ],
  agreement: ["AI 的 DR 分級與您的判讀有多常一致？", frequency],
  overcall: ["您有多常看到 AI 標出您認為並非病灶的區域？", frequency],
  undercall: ["您有多常看到自己注意到的病灶未被 AI 標出？", frequency],
};
export function setupExitSurvey(getState, getEndpoint, save) {
  const form = byId("exit-form"),
    panel = byId("exit-panel"),
    contact = byId("contact-fields");
  const workspace = document.querySelector(".workspace");
  let sending = false;
  for (const [key, [prompt, choices]] of Object.entries(questions)) {
    const select = document.createElement("select");
    select.name = key;
    select.add(new Option("略過此題", ""));
    for (const [value, label] of Object.entries(choices))
      select.add(new Option(label, value));
    select.add(new Option("觀察不足／無法判斷", "unsure"));
    const label = document.createElement("label");
    label.append(prompt, select);
    byId("experience").append(label);
  }
  function present() {
    const state = getState();
    const visible = !!(state.exitOpen || state.exitReceipt);
    panel.hidden = !visible;
    workspace.hidden = visible;
    document.querySelector(".intro").hidden = visible;
    form.hidden = !!state.exitReceipt;
    if (!visible) return;
    byId("exit-heading").textContent = state.exitReceipt
      ? "感謝您的參與"
      : "這次的 AI 判讀對您有幫助嗎？";
    byId("exit-intro").textContent = state.exitReceipt
      ? state.exitReceipt === "formal"
        ? "已收件。您本次的判讀與回饋已納入正式優化資料。"
        : "已收件。您本次的判讀與回饋僅供研究參考。"
      : "您已完成 " +
        (state.index + 1) +
        " 例。請依剛才看過的影像作答。若直接離開，本次判讀只供研究參考。";
  }
  byId("finish-study").onclick = () => {
    const state = getState();
    state.exitOpen = true;
    state.exitId ??= crypto.randomUUID();
    save();
    present();
    byId("exit-heading").focus();
  };
  byId("exit-back").onclick = () => {
    if (sending) return;
    getState().exitOpen = false;
    save();
    present();
    byId("finish-study").focus();
  };
  form.onchange = (event) => {
    if (event.target.name !== "participation") return;
    const formal = event.target.value === "formal";
    contact.hidden = !formal;
    contact.disabled = !formal;
    if (!formal)
      for (const field of contact.querySelectorAll("input")) {
        if (field.type === "checkbox") field.checked = false;
        else field.value = "";
      }
  };
  form.onsubmit = async (event) => {
    event.preventDefault();
    if (sending) return;
    const state = getState(),
      fields = new FormData(form);
    const formal = fields.get("participation") === "formal";
    const record = {
      kind: "exit_v1",
      submission_id: state.exitId,
      reader_id: state.reader,
      last_submission_id: state.receipt.submission_id,
      formal_consent: formal && fields.has("opt_in"),
      experience: Object.fromEntries(
        Object.keys(questions).map((k) => [k, fields.get(k)]),
      ),
    };
    if (formal) {
      record.contact = Object.fromEntries(
        ["name", "workplace", "position", "email"].map((k) => [
          k,
          fields.get(k).trim(),
        ]),
      );
      if (Object.values(record.contact).some((v) => !v)) {
        byId("exit-status").textContent =
          "請填寫全部四項具名資料，或選擇僅供研究參考。";
        return;
      }
    }
    sending = true;
    form.inert = true;
    byId("exit-status").textContent = "正在送出…";
    try {
      const api = getEndpoint();
      const response = await fetch(api, {
        method: "POST",
        headers: {
          "Content-Type":
            new URL(api, location.href).origin === location.origin
              ? "application/json"
              : "text/plain",
        },
        body: JSON.stringify(record),
        signal: AbortSignal.timeout(35000),
      });
      const result = await response.json();
      if (
        !response.ok ||
        result.submission_id !== state.exitId ||
        !["formal", "reference"].includes(result.data_use)
      )
        throw Error();
      state.exitReceipt = result.data_use;
      form.reset();
      contact.hidden = true;
      contact.disabled = true;
      save();
      present();
      byId("exit-heading").focus();
    } catch {
      byId("exit-status").textContent =
        "尚未取得收件確認，請保留此分頁並重試。";
    } finally {
      sending = false;
      form.inert = false;
    }
  };
  return present;
}
