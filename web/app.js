/* jp-news 网页版前端：原生 JS，无构建步骤。 */
"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

const STEPS = ["采集", "处理", "输出"];

const state = {
  demo: false,
  source: "easy",
  dates: [],
  date: "",
  items: [],
  selected: new Set(),
  jobId: null,
  job: null,
  timer: null,
  status: null,
  renderedResult: null,
  lastRequest: null,
};

/* ---------------------------------------------------------------- 基础 */

async function api(path, options = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  let data = null;
  try {
    data = await res.json();
  } catch (_) {
    /* 非 JSON（比如 500 的空响应） */
  }
  if (!res.ok) {
    throw new Error((data && data.error) || `请求失败（HTTP ${res.status}）`);
  }
  return data;
}

function esc(text) {
  return String(text == null ? "" : text).replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  }[ch]));
}

let toastTimer = null;
function toast(message, kind = "info") {
  const el = $("#toast");
  el.textContent = message;
  el.classList.toggle("is-err", kind === "err");
  el.classList.add("is-show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("is-show"), kind === "err" ? 6000 : 3200);
}

/* ---------------------------------------------------------------- 导航 */

function bindNav() {
  $$(".nav-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const view = btn.dataset.view;
      $$(".nav-btn").forEach((b) => b.classList.toggle("is-on", b === btn));
      $$(".view").forEach((v) => {
        v.hidden = v.id !== `view-${view}`;
      });
      if (view === "library") loadLibrary();
      if (view === "settings") fillSettings();
    });
  });
}

/* ---------------------------------------------------------------- 状态 / 设置 */

async function loadStatus() {
  try {
    const status = await api("/api/status");
    state.status = status;
    const pill = $("#statusPill");
    const label = status.has_key
      ? `${status.provider} · ${status.model}`
      : `${status.provider} · 未配置 key`;
    pill.querySelector("span").textContent = label;
    pill.classList.remove("is-ok", "is-warn", "is-err");
    pill.classList.add(status.has_key ? "is-ok" : "is-warn");
    pill.title = status.has_key ? "模型已就绪" : "去「设置」填写 API key，或用「演示数据」";
  } catch (err) {
    const pill = $("#statusPill");
    pill.querySelector("span").textContent = "服务未就绪";
    pill.classList.add("is-err");
  }
}

const PROVIDER_DEFAULTS = {
  deepseek: "https://api.deepseek.com/v1",
  openai: "https://api.openai.com/v1",
  anthropic: "https://api.anthropic.com",
};

function fillSettings() {
  if (!state.status) return;
  const s = state.status;
  const provider = s.provider === "unknown" ? "deepseek" : s.provider;
  $("#provider").value = provider;
  $("#model").value = s.model || "";
  const fallback = PROVIDER_DEFAULTS[provider] || "";
  $("#baseUrl").value = s.base_url && s.base_url !== fallback ? s.base_url : "";
  $("#baseUrl").placeholder = fallback ? `留空用默认：${fallback}` : "留空用默认";
  $("#apiKey").value = "";
  $("#remember").checked = !!s.remember;
  const hint = $("#keyHint");
  hint.textContent = s.has_key
    ? "已检测到 key。留空表示不修改；填新值则替换。"
    : "尚未检测到 key。填写后点「保存设置」，或改用「演示数据」先看效果。";
}

async function saveSettings(event) {
  event.preventDefault();
  const btn = $("#saveSettings");
  btn.disabled = true;
  try {
    const payload = {
      provider: $("#provider").value,
      model: $("#model").value.trim(),
      base_url: $("#baseUrl").value.trim(),
      remember: $("#remember").checked,
    };
    /* 只有真的输入了新 key 才发送；留空表示「不修改已保存的 key」 */
    const key = $("#apiKey").value.trim();
    if (key) payload.api_key = key;
    const res = await api("/api/settings", { method: "POST", body: JSON.stringify(payload) });
    $("#settingsMsg").textContent = "已保存";
    setTimeout(() => ($("#settingsMsg").textContent = ""), 2400);
    toast(`已保存：${res.provider} · ${res.model || "默认模型"}`);
    await loadStatus();
    fillSettings();
  } catch (err) {
    toast(err.message, "err");
  } finally {
    btn.disabled = false;
  }
}

/* ---------------------------------------------------------------- 新闻列表 */

function setListBusy(busy) {
  if (busy) {
    $("#newsList").innerHTML = `
      <div class="skeleton row-skeleton"></div>
      <div class="skeleton row-skeleton"></div>
      <div class="skeleton row-skeleton"></div>`;
    $("#dateBar").innerHTML = '<div class="skeleton chip-skeleton"></div>';
  }
  $("#genBtn").disabled = busy;
  $("#localBtn").disabled = busy;
}

async function loadNews(force = false) {
  setListBusy(true);
  try {
    const query = `demo=${state.demo ? 1 : 0}&source=${encodeURIComponent(state.source)}${force ? "&refresh=1" : ""}`;
    const data = await api(`/api/news?${query}`);
    state.dates = data.dates || [];
    if (!state.dates.length) {
      renderListProblem(
        state.demo ? "演示数据为空" : "今天还没有拿到新闻",
        data.error ? `接口返回：${data.error}` : "可能是当天的新闻还没更新，换个日期或稍后再试。"
      );
      renderDates();
      return;
    }
    selectDate(state.dates[0].date, true);
    if (!state.demo && data.error) {
      toast("列表来自缓存：这次刷新失败，" + data.error, "err");
    }
  } catch (err) {
    renderListProblem("列表加载失败", err.message);
    renderDates();
  } finally {
    setListBusy(false);
    updateSelection();
  }
}

function renderListProblem(title, detail) {
  $("#newsList").innerHTML = `
    <div class="empty">
      <b>${esc(title)}</b>
      ${esc(detail)}
      <div class="empty-actions">
        <button class="btn ghost" id="retryList">重试</button>
        ${state.demo ? "" : '<button class="btn ghost" id="tryDemo">看演示数据</button>'}
        <button class="btn ghost" id="runDoctor">运行诊断</button>
      </div>
      <div class="diag" id="diagBox" hidden></div>
    </div>`;
  $("#dateBar").innerHTML = "";
  const retry = $("#retryList");
  if (retry) retry.addEventListener("click", () => loadNews(true));
  const demo = $("#tryDemo");
  if (demo) {
    demo.addEventListener("click", () => {
      $("#demoToggle").checked = true;
      state.demo = true;
      loadNews();
      toast("演示数据：不联网、不调用 API");
    });
  }
  const doc = $("#runDoctor");
  if (doc) doc.addEventListener("click", runDoctor);
}

async function runDoctor() {
  const box = $("#diagBox");
  if (!box) return;
  box.hidden = false;
  box.innerHTML = '<p class="diag-line">正在检查 DNS / 连接 / API key…</p>';
  try {
    const report = await api("/api/doctor");
    const rows = report.checks
      .map(
        (c) => `<p class="diag-line ${c.ok ? "ok" : "bad"}">
          <span>${c.ok ? "✓" : "×"}</span>${esc(c.label)}：${esc(c.detail)}
          ${c.ok || !c.hint ? "" : `<em>${esc(c.hint)}</em>`}
        </p>`
      )
      .join("");
    box.innerHTML = `${rows}<p class="diag-verdict">${esc(report.summary)}</p>`;
  } catch (err) {
    box.innerHTML = `<p class="diag-line bad">诊断失败：${esc(err.message)}</p>`;
  }
}

function selectDate(date, preselect) {
  state.date = date;
  const group = state.dates.find((d) => d.date === date);
  state.items = group ? group.items : [];
  state.selected = new Set();
  if (preselect) {
    state.items.slice(0, 2).forEach((it) => state.selected.add(it.id));
  }
  renderDates();
  renderList();
  updateSelection();
}

function renderDates() {
  const bar = $("#dateBar");
  if (!state.dates.length) {
    bar.innerHTML = "";
    return;
  }
  bar.innerHTML = state.dates
    .slice(0, 8)
    .map(
      (d) => `
      <button class="chip ${d.date === state.date ? "is-on" : ""}" data-date="${esc(d.date)}">
        ${esc(d.date || "未知")}<span class="n">${d.items.length}</span>
      </button>`
    )
    .join("");
  $$(".chip", bar).forEach((chip) => {
    chip.addEventListener("click", () => selectDate(chip.dataset.date, true));
  });
}

function renderList() {
  const list = $("#newsList");
  if (!state.items.length) {
    list.innerHTML = `<div class="empty"><b>这一天没有新闻</b>换一个日期看看。</div>`;
    return;
  }
  list.innerHTML = state.items
    .map((it) => {
      const on = state.selected.has(it.id);
      const time = (it.time || "").slice(11, 16);
      return `
        <label class="item ${on ? "is-on" : ""}" data-id="${esc(it.id)}">
          <input type="checkbox" ${on ? "checked" : ""}>
          <div>
            <p class="item-title">${esc(it.title)}</p>
            <p class="item-meta">
              ${time ? `<span>${esc(time)}</span>` : ""}
              <span class="tag">${esc(it.id)}</span>
              ${it.url ? `<a href="${esc(it.url)}" target="_blank" rel="noopener">原文 ↗</a>` : `<span>演示样例</span>`}
            </p>
          </div>
        </label>`;
    })
    .join("");

  $$(".item", list).forEach((card) => {
    const input = $("input", card);
    input.addEventListener("change", () => {
      const id = card.dataset.id;
      if (input.checked) state.selected.add(id);
      else state.selected.delete(id);
      card.classList.toggle("is-on", input.checked);
      updateSelection();
    });
  });
  /* 卡片里的「原文 ↗」不应该顺带把勾选切换掉 */
  $$("a", list).forEach((a) => a.addEventListener("click", (e) => e.stopPropagation()));
}

function updateSelection() {
  const n = state.selected.size;
  $("#selCount").textContent = n;
  $("#selHint").textContent =
    n === 0 ? "至少选 1 篇" : n >= 4 ? `${n} 篇，报告会明显更长` : "建议 2 篇，约 1000 字";
  $("#genBtn").disabled = n === 0;
  $("#localBtn").disabled = n === 0;
}

/* ---------------------------------------------------------------- 任务 */

async function generate(mode) {
  if (!state.selected.size) {
    toast("先选至少一篇新闻", "err");
    return;
  }
  if (mode === "llm" && !state.demo && state.status && !state.status.has_key) {
    toast("没有配置 API key：去「设置」填写，或点「只出摘录」", "err");
    return;
  }
  const payload = { ids: [...state.selected], demo: state.demo, mode, source: state.source };
  state.lastRequest = payload;
  state.renderedResult = null;
  $("#genBtn").disabled = true;
  $("#localBtn").disabled = true;
  try {
    const res = await api("/api/generate", { method: "POST", body: JSON.stringify(payload) });
    state.jobId = res.job.id;
    state.job = { id: state.jobId, status: "running", step: "采集", pct: 0.02, log: [], result: null };
    renderJob();
    pollJob();
  } catch (err) {
    toast(err.message, "err");
    $("#genBtn").disabled = false;
    $("#localBtn").disabled = false;
    if (/key/i.test(err.message)) {
      $$(".nav-btn").find((b) => b.dataset.view === "settings").click();
    }
  }
}

function pollJob() {
  clearTimeout(state.timer);
  if (!state.jobId) return;
  state.timer = setTimeout(async () => {
    try {
      const job = await api(`/api/job/${state.jobId}`);
      state.job = job;
      renderJob();
      if (job.status === "running") pollJob();
      else {
        state.jobId = null;
        $("#genBtn").disabled = false;
        $("#localBtn").disabled = false;
        if (job.status === "done") {
          loadStatus();
          toast("报告已生成");
        }
      }
    } catch (err) {
      toast("任务状态查询失败：" + err.message, "err");
      state.jobId = null;
      $("#genBtn").disabled = false;
      $("#localBtn").disabled = false;
    }
  }, 800);
}

function stepIndex(step) {
  const i = STEPS.indexOf(step);
  return i < 0 ? 0 : i;
}

function renderJob() {
  const panel = $("#jobPanel");
  const job = state.job;

  if (!job) {
    panel.innerHTML = `
      <div class="hint-card">
        <p class="kicker">how it works</p>
        <h2>三步出一份讲义</h2>
        <ol>
          <li>左边勾选 1–3 篇（默认已选最新两篇）</li>
          <li>点「生成报告」，模型一次完成浓缩、注音、翻译、选词</li>
          <li>报告在右侧实时预览，可打印成 PDF、导出 Anki 词表</li>
        </ol>
        <p class="lead" style="margin-top:14px">
          没有 API key 也能用：打开「演示数据」看完整效果，或点「只出摘录」只生成原文版。
        </p>
      </div>`;
    return;
  }

  if (job.status === "running") {
    const active = stepIndex(job.step);
    const pct = Math.round((job.pct || 0) * 100);
    const stepsHtml = STEPS.map((name, i) => {
      const cls = i < active ? "is-done" : i === active ? "is-now" : "";
      const mark = i < active ? "✓" : "";
      return `<div class="step ${cls}"><span class="ring">${mark}</span>${name}</div>`;
    }).join('<div class="step-line"></div>');

    panel.innerHTML = `
      <div class="steps">${stepsHtml}</div>
      <div class="bar"><span style="width:${pct}%"></span></div>
      <div class="log">${renderLog(job.log)}</div>`;
    const log = $(".log", panel);
    if (log) log.scrollTop = log.scrollHeight;
    return;
  }

  if (job.status === "done") {
    if (state.renderedResult === job.id) return;
    state.renderedResult = job.id;
    renderResult(job.result);
    return;
  }

  if (job.status === "error") {
    panel.innerHTML = `
      <div class="err-card">
        <p class="kicker">failed</p>
        <h2>这一篇没生成成功</h2>
        <div class="box">${esc(job.error)}</div>
        <div class="result-actions">
          <button class="btn ghost" id="retryJob">重试</button>
          <button class="btn link" id="toSettings">检查设置 →</button>
        </div>
      </div>`;
    $("#retryJob").addEventListener("click", () => {
      if (state.lastRequest) generate(state.lastRequest.mode);
    });
    $("#toSettings").addEventListener("click", () => {
      $$(".nav-btn").find((b) => b.dataset.view === "settings").click();
    });
  }
}

function renderLog(entries) {
  const rows = (entries || []).slice(-40).map((e) => {
    const t = `${Number(e.t || 0).toFixed(1)}s`;
    return `<div><span class="t">${t}</span><span class="msg">${esc(e.msg)}</span></div>`;
  });
  return rows.join("") || `<div><span class="t">0.0s</span><span class="msg">准备中…</span></div>`;
}

function renderResult(result) {
  if (!result) return;
  const panel = $("#jobPanel");
  panel.innerHTML = `
    <div class="result">
      <div class="result-head">
        <p class="kicker">report ready</p>
        <h3 class="result-title">${esc(result.title)}</h3>
        <div class="stats">
          <span class="stat"><b>${result.chars}</b> 字日文</span>
          <span class="stat"><b>${result.sections}</b> 段</span>
          <span class="stat"><b>${result.vocab}</b> 词</span>
          <span class="stat">${esc(result.model)}</span>
        </div>
        <div class="result-actions">
          <a class="btn primary" href="${esc(result.html)}" target="_blank" rel="noopener">打开全文 ↗</a>
          <a class="btn ghost" href="${esc(result.md)}" download>下载 Markdown</a>
          <a class="btn ghost" href="${esc(result.csv)}">Anki 词表 CSV</a>
        </div>
      </div>
      <div class="preview">
        <iframe src="${esc(result.html)}" title="报告预览" loading="lazy"></iframe>
      </div>
    </div>`;
}

/* ---------------------------------------------------------------- 报告库 */

async function loadLibrary() {
  const grid = $("#libGrid");
  grid.innerHTML = '<div class="skeleton row-skeleton"></div><div class="skeleton row-skeleton"></div>';
  try {
    const { reports } = await api("/api/reports");
    if (!reports.length) {
      grid.innerHTML = `
        <div class="empty" style="grid-column:1/-1">
          <b>还没有报告</b>去「生成」页做第一份，或者打开「演示数据」直接看效果。
        </div>`;
      return;
    }
    grid.innerHTML = reports
      .map(
        (r) => `
        <article class="lib-card">
          <h3>${esc(r.title)}</h3>
          <div class="lib-meta">
            <span>${esc(r.date || "—")}</span>
            <span>${r.chars} 字</span>
            <span>${r.vocab} 词</span>
          </div>
          <div class="lib-foot">
            ${r.html ? `<a href="${esc(r.html)}" target="_blank" rel="noopener">打开报告</a>` : ""}
            ${r.md ? `<a href="${esc(r.md)}" download>Markdown</a>` : ""}
            ${r.csv ? `<a href="${esc(r.csv)}">词表 CSV</a>` : ""}
          </div>
        </article>`
      )
      .join("");
  } catch (err) {
    grid.innerHTML = `<div class="empty" style="grid-column:1/-1"><b>读取失败</b>${esc(err.message)}</div>`;
  }
}

/* ---------------------------------------------------------------- 绑定 */

function bindActions() {
  $("#genBtn").addEventListener("click", () => generate("llm"));
  $("#localBtn").addEventListener("click", () => generate("local"));
  $("#reloadBtn").addEventListener("click", () => loadNews(true));
  $("#refreshLib").addEventListener("click", loadLibrary);
  $("#demoToggle").addEventListener("change", (e) => {
    state.demo = e.target.checked;
    state.job = null;
    renderJob();
    loadNews();
    toast(state.demo ? "演示数据：不联网、不调用 API" : "已切回实时数据");
  });
  $("#settingsForm").addEventListener("submit", saveSettings);
  $("#provider").addEventListener("change", () => {
    const fallback = PROVIDER_DEFAULTS[$("#provider").value] || "";
    $("#baseUrl").placeholder = fallback ? `留空用默认：${fallback}` : "留空用默认";
  });
  $$(".seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (btn.dataset.source === state.source) return;
      state.source = btn.dataset.source;
      $$(".seg-btn").forEach((b) => b.classList.toggle("is-on", b === btn));
      state.job = null;
      renderJob();
      loadNews();
      toast(
        state.source === "rss"
          ? "已切到 NHK 新闻 RSS（只有标题和导语）"
          : "已切到 NHK Easy（汉字自带假名）"
      );
    });
  });
  $("#toggleKey").addEventListener("click", () => {
    const input = $("#apiKey");
    const show = input.type === "password";
    input.type = show ? "text" : "password";
    $("#toggleKey").textContent = show ? "隐藏" : "显示";
  });
}

document.addEventListener("DOMContentLoaded", async () => {
  bindNav();
  bindActions();
  const wanted = new URLSearchParams(location.search).get("source");
  if (wanted === "rss" || wanted === "easy") {
    state.source = wanted;
    $$(".seg-btn").forEach((b) => b.classList.toggle("is-on", b.dataset.source === wanted));
  }
  const wantedView = new URLSearchParams(location.search).get("view");
  if (wantedView === "settings" || wantedView === "library") {
    const target = $$(".nav-btn").find((b) => b.dataset.view === wantedView);
    if (target) target.click();
  }
  renderJob();
  await loadStatus();
  fillSettings();
  await loadNews();
  if (state.status && !state.status.has_key && !state.demo) {
    toast("还没配置 API key：可以先用「演示数据」看效果", "info");
  }
});
