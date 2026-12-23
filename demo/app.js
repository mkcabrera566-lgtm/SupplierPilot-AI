"use strict";
const $ = (id) => document.getElementById(id);
const names = ["恒屿精密制造", "云川电子科技", "北辰新材料", "澄海工业设备"];
const files = { pdf: "体系认证证书", xlsx: "资质台账", docx: "供应商确认函" };
const formats = Object.keys(files);
let current, source, reviews;

function reset() {
  reviews = samples.map(() => ({ seen: new Set(), note: "", outcome: "" }));
  select(0);
}
function select(index) {
  current = index;
  source = "pdf";
  render();
}
function category(sample) {
  if (sample.conflicts.length) return "日期冲突";
  return sample.fields.docx ? "日期一致" : "字段缺失";
}
function locate(ext, sample) {
  const loc = sample.locations[ext];
  if (ext === "pdf") return `第 ${loc} 页`;
  if (ext === "xlsx") return "资质台账 ! " + loc;
  return loc ? `正文第 ${Number(loc.match(/\d+/)[0]) + 1} 段` : "正文 · 未配对";
}
function render() {
  const sample = samples[current],
    review = reviews[current];
  const conflict = sample.conflicts.length > 0;
  const missing = !sample.fields.docx;
  const clean = !conflict && !missing;
  review.seen.add(source);
  const done = reviews.filter((r) => r.outcome).length;
  $("count").textContent = `${4 - done} 待办`;
  $("progress").innerHTML =
    `<span>已复核　<b>${done} / 4</b></span><progress value="${done}" max="4"></progress>`;
  document.querySelector("nav").innerHTML = samples
    .map(
      (s, i) => `
    <button data-id="${i}" aria-pressed="${current === i}">
      <b>${names[i]}</b><div class="bar"><code>${s.fields.pdf[0]}</code><span class="spacer"></span>
      <span class="${reviews[i].outcome ? "ok" : s.conflicts.length ? "bad" : s.fields.docx ? "ok" : "warn"}">${reviews[i].outcome || category(s)}</span></div>
    </button>`,
    )
    .join("");
  $("name").textContent = names[current] + "　·　" + sample.fields.pdf[0];
  $("status").textContent = review.outcome || "待复核";
  $("notice").className = clean ? "ok" : missing ? "warn" : "bad";
  $("notice").innerHTML = `<b>${category(sample)}</b> ${
    clean
      ? "三份材料的证书编号与到期日一致，请核对原文。"
      : missing
        ? "确认函中的编号与日期分属两段，请人工核对后补证。"
        : (sample.fields.pdf[1] !== sample.fields.xlsx[1] ? "台账" : "确认函") +
          "与证书的到期日不一致，请核对差异并退回补证。"
  }`;
  $("sources").innerHTML = formats
    .map((ext) => {
      const value = sample.fields[ext]?.[1];
      return `<button data-file="${ext}" aria-pressed="${ext === source}">
      <div><em class="${ext}">${ext.toUpperCase()}</em>${files[ext]}</div>
      <strong class="${!value ? "warn" : value !== sample.fields.pdf[1] ? "bad" : ""}">${value || "未提取"}</strong>
      <small>${locate(ext, sample)} ${review.seen.has(ext) ? " ✓" : ""}</small></button>`;
    })
    .join("");
  $("location").innerHTML =
    `<b>原文证据</b>　${files[source]}.${source} <span class="spacer"></span>${locate(source, sample)}`;
  const excerpt = $("excerpt");
  excerpt.className = source;
  excerpt.replaceChildren();
  // Render only text nodes from the generated documents.
  for (const line of sample.text[source].split("\n")) {
    const row = document.createElement("div");
    for (const token of line.split(/(\d{4}[-/年]\d{1,2}[-/月]\d{1,2}日?)/)) {
      if (/^202[678]/.test(token)) {
        const mark = document.createElement("mark");
        mark.textContent = token;
        row.append(mark);
      } else row.append(token);
    }
    excerpt.append(row);
  }
  $("checked").textContent = `已查看 ${review.seen.size} / 3 份原文`;
  const panel = $("decision");
  if (review.outcome) {
    panel.innerHTML =
      '<p></p><div class="actions"><button id="download">导出复核记录 ↓</button><button class="primary" id="next">下一项 →</button></div>';
    panel.querySelector("p").textContent = review.outcome + "　" + review.note;
    $("download").onclick = download;
    const next = reviews.findIndex((r) => !r.outcome);
    $("next").disabled = next < 0;
    $("next").onclick = () => select(next);
    return;
  }
  panel.innerHTML = `<div class="actions">
    <input maxlength="160" aria-label="复核意见" placeholder="填写复核意见，或使用预填建议">
    <button id="suggest">填入建议</button>
    <button id="submit" class="primary">${clean ? "确认通过" : "退回补证"}</button>
  </div><small id="hint"></small>`;
  const input = panel.querySelector("input");
  input.value = review.note;
  function validate() {
    review.note = input.value;
    const reason =
      review.seen.size < 3
        ? "查看全部材料后可提交复核。"
        : !review.note.trim()
          ? "请先填写复核意见。"
          : "";
    $("submit").disabled = !!reason;
    $("hint").textContent = reason;
  }
  input.oninput = validate;
  $("suggest").onclick = () => {
    input.value = clean
      ? "编号及有效期一致，材料核验通过。"
      : missing
        ? "请在同一段落列明证书编号和到期日，并核实确认函日期。"
        : "请核实到期日差异，补交最新证书及修订后的材料。";
    validate();
  };
  $("submit").onclick = () => {
    validate();
    if ($("submit").disabled) return;
    review.outcome = clean ? "已通过" : "已退回";
    render();
  };
  validate();
}
function download() {
  const { outcome, note } = reviews[current];
  const data = {
    simulation: true,
    supplier: names[current],
    ...samples[current],
    outcome,
    note,
  };
  const a = document.createElement("a");
  a.href = URL.createObjectURL(
    new Blob([JSON.stringify(data, null, 2)], { type: "application/json" }),
  );
  a.download = samples[current].fields.pdf[0] + "-demo.json";
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}
document.querySelector("nav").onclick = (e) => {
  const button = e.target.closest("button");
  if (button) select(Number(button.dataset.id));
};
$("sources").onclick = (e) => {
  const button = e.target.closest("button");
  if (!button) return;
  source = button.dataset.file;
  render();
  document
    .querySelector('[data-file="' + source + '"]')
    .focus({ preventScroll: true });
};
$("reset").onclick = reset;
reset();
