"use strict";
// Everything shown here can come from a repository or a model, so text only ever
// reaches the page through textContent. There is no innerHTML in this file.

const TOKEN = document.querySelector("meta[name=factory-token]").content;
const $ = (id) => document.getElementById(id);

const state = { accounts: [], only: [], stacks: [], ais: [], runs: [], detail: null, repos: {}, account: "", repo: null, showDemo: false, view: null };
const drafts = {};            // typed text survives redraws
const opened = new Set();     // so do opened sections

const STATUS = {
  queued: ["Queued", ""], running: ["Running", "good"], stopping: ["Stopping after this step", ""],
  publishing: ["Publishing", "good"], awaiting_approval: ["Spec ready for you", "call"],
  ready: ["Ready to publish", "call"], published: ["Pull request open", "good"], pr_failing: ["PR checks failing", "bad"],
  pr_changes: ["Changes requested on PR", "call"], merged: ["Merged", "good"], closed: ["PR closed", ""],
  budget_exhausted: ["Limit reached", "call"], stopped: ["Stopped", ""],
  interrupted: ["Interrupted", "call"], failed: ["Failed", "bad"], blocked: ["Blocked", "bad"],
  cancelled: ["Cancelled", ""],
};
const NEEDS_YOU = ["awaiting_approval", "ready", "budget_exhausted", "interrupted", "failed", "blocked", "pr_failing", "pr_changes"];
const ACTIVE = ["queued", "running", "stopping", "publishing"];
const MAX_USD = 200, MAX_CALLS = 5000, SOME_CALLS = 400;
const LIVE = ["running", "stopping", "publishing"];
const SHIPPED = ["published", "merged", "closed", "pr_failing", "pr_changes"];
const STAGE = { spec: "Spec", tests: "Tests", build: "Build", review: "Review", check: "PR check", pr: "Pull request", lead: "Coordination" };
const ICON = {
  spec: "M7 3h7l4 4v14H7zM14 3v4h4M10 12h5M10 16h5",
  tests: "M9 3h6M10.5 3v6L5.5 18a2 2 0 0 0 1.8 3h9.4a2 2 0 0 0 1.8-3l-5-9V3M8.5 15h7",
  build: "M14.7 6.3a4 4 0 0 0-5.2 5.2L3.8 17.2l3 3 5.7-5.7a4 4 0 0 0 5.2-5.2l-2.6 2.6-3-3z",
  review: "M2.5 12S6 6 12 6s9.500 6 9.500 6S18 18 12 18s-9.500-6-9.500-6zM12 9.500a2.500 2.500 0 1 0 0 5 2.500 2.500 0 0 0 0-5z",
  check: "M12 3l7.500 3v5c0 5-3.200 8.200-7.500 10-4.300-1.800-7.500-5-7.500-10V6zM8.800 12l2.300 2.300 4.300-4.500",
  pr: "M6 8.500v7M6 3.500a2.500 2.500 0 1 0 0 5 2.500 2.500 0 0 0 0-5zM6 15.500a2.500 2.500 0 1 0 0 5 2.500 2.500 0 0 0 0-5zM18 15.500a2.500 2.500 0 1 0 0 5 2.500 2.500 0 0 0 0-5zM18 15.500V10a4 4 0 0 0-4-4h-2.500M14 3.500 11.500 6 14 8.500",
  lead: "M12 3v4M12 17v4M3 12h4M17 12h4M12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6z",
  floor: "M3 20V10l6 4v-4l6 4V4h6v16z", history: "M3.500 12a8.500 8.500 0 1 0 2.700-6.200M3.500 4v4.500H8M12 7.500V12l3 2",
  plus: "M12 5v14M5 12h14",
  ai: "M8 8h8v8H8zM5 5h14v14H5zM9 2v3M15 2v3M9 19v3M15 19v3M2 9h3M2 15h3M19 9h3M19 15h3",
};
function icon(name) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", "0 0 24 24"); svg.setAttribute("class", "icon"); svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS(ns, "path");
  path.setAttribute("d", ICON[name]);
  svg.append(path);
  return svg;
}
const nameOf = (r) => r.issue?.title || r.title || r.prompt || r.id;
const usd = (n) => `$${Number(n || 0).toFixed(2)}`;
// Some AIs never say what they cost. Their runs are counted and limited in calls.
const count = (n) => `${Number(n || 0).toLocaleString()} AI ${n === 1 ? "call" : "calls"}`;
const spent = (r) => (r.ai.in_dollars || r.cost ? usd(r.cost) : count(r.calls));
const limitOf = (r) => (r.ai.in_dollars ? usd(r.max_usd) : count(r.max_calls));

// --- helpers ---------------------------------------------------------------
function el(tag, props = {}, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "class") n.className = v;
    else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else if (k in n && k !== "list" && k !== "type") n[k] = v;
    else n.setAttribute(k, v === true ? "" : v);
  }
  n.append(...kids.flat(9).filter((x) => x !== null && x !== undefined && x !== false && x !== ""));
  return n;
}

async function api(path, body) {
  let res;
  try {
    res = await fetch(`/api/${path}`, {
      method: body ? "POST" : "GET",
      headers: { "X-Factory-Token": TOKEN, "Content-Type": "application/json" },
      body: body && JSON.stringify(body),
    });
  } catch {
    $("offline").hidden = false;
    throw new Error("The factory window is closed.");
  }
  $("offline").hidden = true;
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || "Something went wrong.");
  return data;
}

let toastTimer;
function toast(text) {
  $("toast").textContent = text;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { $("toast").textContent = ""; }, 8000);
}

// Runs an action from a button: no double clicks, errors in words.
function doing(fn) {
  return async (e) => {
    const b = e.currentTarget;
    b.disabled = true;
    try { await fn(); } catch (err) { toast(err.message); } finally { b.disabled = false; }
  };
}

// Redraws a region only when its data changed, and gives focus back afterwards.
function draw(node, data, build) {
  const key = JSON.stringify(data);
  if (node.dataset.drawn === key) return;
  node.dataset.drawn = key;
  const at = node.contains(document.activeElement) ? document.activeElement : null;
  const focus = at?.dataset.key;
  const caret = at && ["TEXTAREA", "INPUT"].includes(at.tagName) && at.type !== "number" && at.type !== "checkbox" ? [at.selectionStart, at.selectionEnd] : null;
  const log = node.querySelector(".log");
  const scroll = log ? log.scrollTop : 0;
  node.replaceChildren(...[build()].flat(9).filter(Boolean));
  if (focus) {
    const back = node.querySelector(`[data-key="${CSS.escape(focus)}"]`);
    back?.focus();
    if (back && caret) back.setSelectionRange(...caret);
  }
  if (scroll) { const l = node.querySelector(".log"); if (l) l.scrollTop = scroll; }
}

function typed(key, props = {}, fallback = "") {
  const n = el(props.rows ? "textarea" : "input", props);
  n.dataset.key = key;
  n.id = key;
  n.value = drafts[key] ?? fallback;
  n.addEventListener("input", () => { drafts[key] = n.value; });
  return n;
}
const field = (label, input) => el("div", { class: "field" }, el("label", { htmlFor: input.id }, label), input);

function ticked(key, label, fallback, onchange) {
  const box = el("input", { type: "checkbox", id: key });
  box.checked = drafts[key] ?? fallback;
  box.dataset.key = key;
  box.addEventListener("change", () => { drafts[key] = box.checked; onchange?.(); });
  return el("label", { class: "check" }, box, el("span", {}, label));
}

function fold(key, title, ...kids) {
  const d = el("details", {}, el("summary", {}, title), kids);
  d.open = opened.has(key);
  d.addEventListener("toggle", () => (d.open ? opened.add(key) : opened.delete(key)));
  return d;
}

function badge(status, demo) {
  const [text, tone] = demo && status === "ready" ? ["Finished", "good"] : STATUS[status] || [status, ""];
  return el("span", { class: `status ${tone}` }, text);
}

// Each page owns a set of regions; changing page replaces them all.
function page(name, regions) {
  const main = $("main");
  if (main.dataset.page === name) return;
  main.dataset.page = name;
  delete main.dataset.run;
  main.replaceChildren(...regions);
}
const region = (id, cls) => el("div", { id, class: cls });

function ago(seconds) {
  const m = Math.round((Date.now() / 1000 - seconds) / 60);
  if (m < 1) return "just now";
  if (m < 60) return `${m} min ago`;
  if (m < 1440) return `${Math.round(m / 60)} h ago`;
  return new Date(seconds * 1000).toLocaleDateString(undefined, { day: "numeric", month: "short" });
}

// --- account and repository -------------------------------------------------
function remember() {
  localStorage.setItem("account", state.account);
  localStorage.setItem(`repo:${state.account}`, JSON.stringify(state.repo));
}

function setAccount(login) {
  if (drafts.issue) { delete drafts.issue; delete drafts.prompt; }
  state.account = login;
  state.view = null;
  try { state.repo = JSON.parse(localStorage.getItem(`repo:${login}`)); } catch { state.repo = null; }
  remember();
  refreshAll();
}

function setRepo(repo) {
  if (drafts.issue) { delete drafts.issue; delete drafts.prompt; }
  state.repo = repo;
  state.view = null;
  delete drafts.trust;
  remember();
  $("dialog").close();
  location.hash = "#/new";
  refreshAll();
}

const missingAccount = () => state.only.find((o) => !state.accounts.some((a) => a.login.toLowerCase() === o.toLowerCase())) || "";

function drawBar() {
  const select = $("account");
  draw(select, [state.accounts, state.account, state.only], () => [
    state.accounts.length ? null : el("option", { value: "" }, "No account signed in"),
    ...state.accounts.map((a) => el("option", { value: a.login, selected: a.login === state.account }, a.login)),
    missingAccount() || !state.only.length ? el("option", { value: "+" }, missingAccount() ? `Sign in as ${missingAccount()}…` : "Add an account…") : null,
  ]);
  $("repo").textContent = state.repo ? state.repo.slug + (state.repo.isNew ? " (new)" : "") : "Choose a repository";
  $("repo").disabled = !state.account;
}

function openDialog(title, ...kids) {
  const d = $("dialog");
  d.replaceChildren(el("div", { class: "body" }, el("h2", { id: "dialog-title" }, title), kids));
  if (!d.open) d.showModal();
}
const closeButton = (text = "Cancel") => el("button", { type: "button", onclick: () => $("dialog").close() }, text);

function signIn(login) {
  openDialog(login ? `Sign in as ${login}` : "Add a GitHub account",
    el("p", {}, "Run this in a terminal. It opens GitHub in your browser, and the sign-in stays with GitHub's own tool."),
    el("pre", {}, "gh auth login -h github.com -p https -w -s workflow"),
    login ? el("p", {}, `GitHub approves whichever account the browser is signed in to. If that is not ${login}, open github.com/login/device in a private window, sign in as ${login}, and enter the code from the terminal.`) : null,
    el("div", { class: "row" },
      el("button", { class: "primary", type: "button", onclick: doing(async () => {
        const before = state.accounts.map((a) => a.login);
        const setup = await api("setup");
        state.accounts = setup.accounts;
        const added = setup.accounts.find((a) => !before.includes(a.login));
        if (!added && !(login && before.includes(login))) throw new Error("No new account yet. Finish the sign-in, wait a few seconds and check again.");
        $("dialog").close();
        if (added) setAccount(added.login);
      }) }, "Check again"), closeButton()));
}

async function pickRepo() {
  const list = el("ul", { class: "repos" }, el("li", { class: "meta" }, "Loading repositories…"));
  const search = el("input", { type: "search", id: "repo-search", placeholder: "Search by name", oninput: () => show() });
  openDialog("Choose a repository", field(`Repositories ${state.account} can push to`, search), list,
    el("div", { class: "row" }, el("button", { type: "button", onclick: newRepo }, "New repository"), closeButton()));
  const show = () => {
    const q = search.value.trim().toLowerCase();
    const hits = (state.repos[state.account] || []).filter((r) => r.slug.toLowerCase().includes(q));
    list.replaceChildren(...(hits.length ? hits.slice(0, 100).map((r) => el("li", {},
      el("button", { type: "button", onclick: () => setRepo({ slug: r.slug, private: r.private }) },
        el("span", {}, r.slug), el("span", { class: "meta" }, r.private ? "Private" : "Public"))))
      : [el("li", { class: "meta" }, q ? "Nothing matches that name." : "No repositories yet. Create a new one.")]));
  };
  try { state.repos[state.account] = await api(`repos?account=${encodeURIComponent(state.account)}`); show(); }
  catch (e) { list.replaceChildren(el("li", { class: "meta" }, e.message)); }
}

function newRepo() {
  const name = el("input", { type: "text", id: "new-name", placeholder: "expense-trackers", maxLength: 100 });
  const pub = el("input", { type: "checkbox" });
  openDialog("New repository",
    field(`Name, under ${state.account}`, name),
    el("label", { class: "check" }, pub, el("span", {}, "Make it public. Anyone will be able to see it.")),
    el("p", { class: "meta" }, "Nothing is created on GitHub until you publish a finished run."),
    el("div", { class: "row" }, el("button", { class: "primary", type: "button", onclick: () => {
      const n = name.value.trim().replace(/\s+/g, "-");
      if (!/^[A-Za-z0-9._-]+$/.test(n)) return toast("Use letters, numbers, hyphens, dots or underscores.");
      setRepo({ slug: `${state.account}/${n}`, private: !pub.checked, isNew: true });
    } }, "Use this name"), closeButton()));
  name.focus();
}

// --- the rail ---------------------------------------------------------------
const visible = () => state.runs.filter((r) => !r.demo || state.showDemo);

function drawRail() {
  const needs = state.runs.filter((r) => !r.demo && NEEDS_YOU.includes(r.status));
  document.title = (needs.length ? `(${needs.length}) ` : "") + "Software Factory";
  const at = location.hash || "#/";
  draw($("links"), [at], () => {
    const link = (href, name, text) => {
      const a = el("a", { href }, icon(name), text);
      a.dataset.key = `nav-${href}`;
      if (at === href) a.setAttribute("aria-current", "page");
      return a;
    };
    return [el("a", { class: "button primary", href: "#/new" }, icon("plus"), "New work"), link("#/", "floor", "Factory floor"), link("#/history", "history", "History"), link("#/ai", "ai", "AI")];
  });
  draw($("needs"), [needs.map((r) => [r.id, r.status, nameOf(r)]), at], () => needs.length ? [el("h2", {}, "Needs you"),
    el("ul", {}, needs.slice(0, 8).map((r) => {
      const a = el("a", { href: `#/run/${r.id}` }, el("b", {}, nameOf(r)), el("span", { class: "meta" }, badge(r.status, r.demo)));
      a.dataset.key = `need-${r.id}`;
      if (at === `#/run/${r.id}`) a.setAttribute("aria-current", "page");
      return el("li", {}, a);
    }))] : null);
  const light = document.documentElement.dataset.theme === "light";
  draw($("foot"), [state.showDemo, light], () => {
    const theme = el("button", { type: "button", onclick: () => {
      document.documentElement.dataset.theme = light ? "dark" : "light";
      localStorage.setItem("theme", light ? "dark" : "light");
      drawRail();
    } }, light ? "Dark theme" : "Light theme");
    theme.dataset.key = "theme";
    return [ticked("demo-toggle", "Show demo runs", false, () => { state.showDemo = drafts["demo-toggle"]; refreshAll(); }), theme];
  });
}

// --- the factory floor ------------------------------------------------------
function crate(r) {
  const live = LIVE.includes(r.status);
  const a = el("a", { class: `crate ${live ? "live" : ""}`, href: `#/run/${r.id}` }, el("b", {}, nameOf(r)),
    badge(r.status, r.demo),
    live && r.doing ? el("span", { class: "doing" }, r.doing) : null,
    el("span", { class: "meta" }, r.demo ? "Demo" : r.repo.split("/")[1] || r.repo, r.pr ? ` #${r.pr.number}` : "", " · ", el("span", { class: "num" }, spent(r))));
  a.dataset.key = `crate-${r.id}`;
  return el("li", {}, a);
}

function drawFloor() {
  page("floor", [region("f-head", "head"), region("f-floor")]);
  const all = visible();
  const real = state.runs.filter((r) => !r.demo);
  const month = new Date(); month.setDate(1); month.setHours(0, 0, 0, 0);
  const n = {
    live: all.filter((r) => LIVE.includes(r.status)).length,
    needs: real.filter((r) => NEEDS_YOU.includes(r.status)).length,
    open: real.filter((r) => ["published", "pr_failing", "pr_changes"].includes(r.status)).length,
    spent: real.filter((r) => r.created * 1000 >= month).reduce((a, r) => a + r.cost, 0),
  };
  draw($("f-head"), n, () => [el("h1", {}, n.live ? `${n.live} ${n.live === 1 ? "run" : "runs"} on the line` : n.needs ? `${n.needs} ${n.needs === 1 ? "run needs" : "runs need"} you` : "The line is clear"),
    el("ul", { class: "figures" },
      el("li", {}, el("b", {}, n.live), "working"),
      el("li", { class: n.needs ? "hot" : "" }, el("b", {}, n.needs), n.needs === 1 ? "needs you" : "need you"),
      el("li", {}, el("b", {}, n.open), n.open === 1 ? "pull request open" : "pull requests open"),
      el("li", {}, el("b", {}, usd(n.spent)), "on runs started this month"))]);
  const board = all.filter((r) => !["cancelled", "closed"].includes(r.status));
  draw($("f-floor"), [board.map((r) => [r.id, r.status, r.stage, r.cost, r.calls, r.doing, r.pr?.number, nameOf(r)])], () => {
    const moving = board.some((r) => LIVE.includes(r.status));
    return el("section", { class: `floor ${moving ? "moving" : ""}`, "aria-label": "Runs by stage" },
      el("div", { class: "stations" }, ["spec", "tests", "build", "review", "check", "pr"].map((key) => {
        const here = board.filter((r) => (SHIPPED.includes(r.status) ? "pr" : r.stage) === key);
        return el("section", { class: `station s-${key}` },
          el("div", { class: "post" }, el("span", { class: "disc" }, icon(key)), el("b", {}, STAGE[key])),
          here.length ? el("ul", { class: "crates" }, here.slice(0, 5).map(crate),
            here.length > 5 ? el("li", {}, el("a", { href: "#/history" }, `${here.length - 5} more in History`)) : null)
            : el("p", { class: "crates quiet" }, "Empty"));
      })),
      board.length ? null : el("div", { class: "row" }, el("a", { class: "button primary", href: "#/new" }, "Start your first run"),
        el("button", { type: "button", onclick: startDemo }, "Try a free demo")));
  });
}

// --- history ----------------------------------------------------------------
function drawHistory() {
  if ($("main").dataset.page !== "history") {
    const search = typed("history-search", { type: "search", class: "search", placeholder: "Search by name, repository, AI or status", "aria-label": "Search history" });
    search.addEventListener("input", drawHistory);
    page("history", [el("div", { class: "head" }, el("h1", {}, "History"), search), region("h-table")]);
  }
  const q = (drafts["history-search"] || "").trim().toLowerCase();
  const rows = visible().filter((r) => [nameOf(r), r.repo, r.prompt, r.ai.name, STATUS[r.status]?.[0]].join(" ").toLowerCase().includes(q));
  draw($("h-table"), rows.map((r) => [r.id, r.status, r.cost, r.calls, r.ai, r.pr, r.issue]), () => el("section", { class: "panel" }, rows.length
    ? el("div", { class: "scroll" }, el("table", {}, el("thead", {}, el("tr", {}, ["Work", "Status", "Pull request", "Started", "AI", "Cost"].map((h) => el("th", { scope: "col" }, h)))),
      el("tbody", {}, rows.map((r) => el("tr", {},
        el("td", {}, el("a", { href: `#/run/${r.id}` }, nameOf(r)), el("p", { class: "meta" }, r.demo ? "Demo" : r.repo, r.issue ? ` · issue #${r.issue.number}` : "")),
        el("td", {}, badge(r.status, r.demo)),
        el("td", {}, r.pr ? github(r.pr.url, `#${r.pr.number}`) : ""),
        el("td", {}, new Date(r.created * 1000).toLocaleDateString(undefined, { day: "numeric", month: "short" })),
        el("td", {}, r.demo ? "" : r.ai.name),
        el("td", { class: "num" }, spent(r)))))))
    : el("p", { class: "meta" }, q ? "Nothing matches that search." : "No runs yet.")));
}

async function startDemo() {
  try {
    const made = await api("runs", { demo: true, prompt: "make me a calculator with a history feature", max_usd: 5, approve_spec: true });
    state.showDemo = drafts["demo-toggle"] = true;
    location.hash = `#/run/${made.id}`;
  } catch (e) { toast(e.message); }
}

// --- choosing an AI ---------------------------------------------------------
const AI_STATE = { ready: ["Ready", "good"], unsure: ["Installed, not tested", ""], sign_in: ["Sign in needed", "call"], install: ["Not installed", ""],
  key: ["Needs a key", ""], offline: ["Not running", ""], empty: ["No models yet", "call"] };
const tests = {};             // AI id -> what the last test said
const usable = (a) => ["ready", "unsure"].includes(a.state) && (a.id !== "custom" || !!saved("custom").url);
const byId = (id) => state.ais.find((a) => a.id === id);
const needsModel = (a, c) => !a.strong && !c.strong;

// What the person picked for each AI. Names and an address only: a key is never kept here.
function saved(id) {
  try { return JSON.parse(localStorage.getItem(`ai:${id}`)) || {}; } catch { return {}; }
}
const save = (id, part) => localStorage.setItem(`ai:${id}`, JSON.stringify({ ...saved(id), ...part }));
function favourite() {
  const pick = byId(localStorage.getItem("ai"));
  return pick && usable(pick) ? pick : state.ais.find((a) => a.usual && usable(a)) || state.ais.find(usable) || null;
}
function choiceFor(a) {
  const c = saved(a.id);
  return { id: a.id, strong: c.strong || a.strong || a.models[0] || "", fast: c.fast || a.fast || c.strong || a.models[0] || "", url: a.id === "custom" ? c.url || "" : "" };
}

async function loadAis(fresh) {
  state.ais = await api(`ais${fresh ? "?fresh=1" : ""}`);
  if (location.hash === "#/ai") drawAis();
  if ($("c-ai")) { drawPicker($("c-ai"), "c"); $("c-ai").dispatchEvent(new Event("picked")); }
}

// Where a typed model name is kept: with the AI, or only with the run being continued.
const withAi = { get: (a, tier) => saved(a.id)[tier] || a[tier] || "", set: (a, tier, v) => save(a.id, { [tier]: v }) };
const withRun = (prefix, own) => ({
  get: (a, tier) => drafts[`${prefix}-${a.id}-${tier}`] ?? (own.id === a.id ? own[tier] : withAi.get(a, tier)),
  set: (a, tier, v) => { drafts[`${prefix}-${a.id}-${tier}`] = v; },
});

function modelBox(a, tier, label, key, keep = withAi) {
  const list = el("datalist", { id: `${key}-list` }, a.models.map((m) => el("option", { value: m })));
  const box = el("input", { type: "text", id: key, maxLength: 120, autocomplete: "off", placeholder: a[tier] || a.models[0] || "Model name" });
  box.setAttribute("list", list.id);
  box.spellcheck = false;
  box.dataset.key = key;
  box.value = keep.get(a, tier);
  box.addEventListener("input", () => { keep.set(a, tier, box.value.trim()); box.dispatchEvent(new Event("picked", { bubbles: true })); });
  return [field(label, box), list];
}

// A short picker, for a new run and for continuing one with another AI. `own` keeps a
// run's current AI selected until the person changes it.
function drawPicker(node, prefix, own) {
  const key = `${prefix}-choice`;
  const current = byId(drafts[key]) || byId(own?.id) || favourite();
  const keep = own ? withRun(prefix, own) : withAi;
  draw(node, [state.ais, current?.id, own], () => {
    if (!state.ais.length) return el("p", { class: "meta" }, "Checking which AIs are ready…");
    if (!current) return el("p", { class: "note" }, "No AI is ready yet. ", el("a", { href: "#/ai" }, "Set one up"), " to start.");
    const select = el("select", { id: key }, state.ais.filter((a) => usable(a) || a.id === own?.id).map((a) => el("option", { value: a.id }, a.name)),
      el("option", { value: "+" }, "Set up another…"));
    select.value = current.id;
    select.dataset.key = key;
    select.addEventListener("change", () => {
      if (select.value === "+") { location.hash = "#/ai"; return; }
      drafts[key] = select.value;
      if (!own) localStorage.setItem("ai", select.value);
      drawPicker(node, prefix, own);
      node.dispatchEvent(new Event("picked"));
    });
    return [el("div", { class: "row" }, field("AI", select), modelBox(current, "strong", "Lead model", `${prefix}-strong`, keep), modelBox(current, "fast", "Worker model", `${prefix}-fast`, keep)),
      el("p", { class: "meta" }, "The lead reads your request, writes the spec and decides. The worker writes and reviews the code. ",
        current.pays ? `Paid by: ${current.pays[0].toLowerCase()}${current.pays.slice(1)}.` : "")];
  });
  return current;
}
// A dollar limit only works when the cost of every call is known.
const inDollars = (a, c) => !a || a.counts === "told" || (a.counts === "prices" && [c.strong, c.fast].every((m) => a.priced.includes(m)));
function limitBox(dollarsWork, key, dollars, calls) {
  return dollarsWork ? field("Spending limit (USD)", typed(`${key}-usd`, { type: "number", min: 0.5, max: MAX_USD, step: 0.5, class: "money" }, dollars))
    : field("Limit (AI calls)", typed(`${key}-calls`, { type: "number", min: 20, max: MAX_CALLS, step: 10, class: "money" }, calls));
}
const limits = (key) => ({ max_usd: $(`${key}-usd`)?.value, max_calls: $(`${key}-calls`)?.value ?? SOME_CALLS });
const WHY_CALLS = "The cost of each call is not known here, so the limit is a number of calls. A typical build uses 100 to 300.";

// --- the AI page ------------------------------------------------------------
const GROUPS = [["app", "Apps you sign in to", "Your existing plan pays. Nothing to paste."], ["key", "With an API key", "You pay the provider for what each run uses."], ["own", "Your own", "On this computer, or any service with an OpenAI-compatible address."]];

function drawAis() {
  page("ai", [region("a-head", "head"), region("a-list", "stack")]);
  draw($("a-head"), "ai", () => [el("h1", {}, "Which AI does the work?"),
    el("p", { class: "ask" }, "Use the one you already have. The factory works the same way with all of them: the AI proposes each step, and the factory checks it and carries it out."),
    el("div", {}, el("button", { type: "button", onclick: doing(() => loadAis(true)) }, "Check again"))]);
  const best = favourite();
  draw($("a-list"), [state.ais, best?.id, tests], () => state.ais.length ? GROUPS.map(([kind, title, about]) =>
    el("section", {}, el("h2", {}, title), el("p", { class: "meta" }, about),
      el("ul", { class: "ais" }, state.ais.filter((a) => a.kind === kind).map((a) => aiCard(a, a.id === best?.id)))))
    : el("p", { class: "meta" }, "Checking which AIs are ready…"));
}

function aiCard(a, chosen) {
  const [word, tone] = a.id === "custom" ? (saved("custom").url ? ["Address saved, not tested", ""] : ["Needs an address", ""]) : AI_STATE[a.state];
  const result = tests[a.id];
  const steps = {
    install: a.id === "copilot" ? ["Install it, then check again:", a.install] : ["Install it, sign in, then check again:", `${a.install}\n${a.signin}`],
    sign_in: ["Sign in, then check again:", a.signin],
    empty: ["It is running. Download a model, for example:", "ollama pull qwen3-coder"],
  }[a.state];
  const ready = usable(a);
  return el("li", { class: `panel ${chosen ? "chosen" : ""}` },
    el("div", { class: "row between" }, el("h3", {}, a.name), el("span", { class: `status ${tone}` }, chosen ? "Used for new work" : word)),
    a.note ? el("p", { class: "meta" }, a.note) : null,
    steps ? [el("p", {}, steps[0]), el("pre", {}, steps[1])] : null,
    a.state === "offline" ? el("p", {}, "Start Ollama, or ", el("a", { href: a.install, target: "_blank", rel: "noopener noreferrer" }, "download it"), ".") : null,
    a.id === "custom" ? addressForm(a) : null,
    a.key && a.id !== "custom" ? keyForm(a) : null,
    ready ? el("div", { class: "row" }, modelBox(a, "strong", "Lead model", `a-${a.id}-strong`), modelBox(a, "fast", "Worker model", `a-${a.id}-fast`)) : null,
    ready ? el("div", { class: "row" },
      chosen ? null : keyed(el("button", { type: "button", onclick: () => { localStorage.setItem("ai", a.id); delete drafts["c-choice"]; drawAis(); } }, "Use for new work"), `use-${a.id}`),
      keyed(el("button", { type: "button", onclick: doing(async () => {
        const c = choiceFor(a);
        if (!c.strong) throw new Error(`Type the model ${a.name} should use.`);
        tests[a.id] = { busy: true };
        drawAis();
        try { tests[a.id] = { rows: await api("ais/test", { ...c, account: state.account }) }; }
        catch (e) { tests[a.id] = { rows: [{ model: "", ok: false, text: e.message }] }; }
        drawAis();
      }), disabled: !!result?.busy }, result?.busy ? "Testing…" : "Test it"), `test-${a.id}`)) : null,
    result?.rows ? el("ul", { role: "status" }, result.rows.map((r) => el("li", { class: r.ok ? "good" : "bad" }, r.ok ? `${r.model} works` : [r.model, r.model && ": ", r.text]))) : null);
}
const keyed = (n, key) => { n.dataset.key = key; return n; };

function keyBox(a) {
  const box = el("input", { type: "password", id: `key-${a.id}`, autocomplete: "off", placeholder: a.has_key ? "A key is set. Paste another to replace it" : "Paste the key" });
  box.dataset.key = box.id;
  return box;
}
const KEY_NOTE = (a) => `The key is kept in memory until the factory closes, and never saved. To keep it, set ${a.key} on this computer instead.`;

function keyForm(a) {
  const box = keyBox(a);
  const form = [el("div", { class: "row" }, el("div", { class: "field grow" }, el("label", { htmlFor: box.id }, "API key"), box),
    keyed(el("button", { type: "button", onclick: doing(async () => {
      if (!box.value.trim()) throw new Error("Paste the key first.");
      await api("ais/key", { id: a.id, key: box.value });
      delete tests[a.id];
      await loadAis(true);
    }) }, "Use this key"), `usekey-${a.id}`)),
    el("p", { class: "meta" }, el("a", { href: a.keys_page, target: "_blank", rel: "noopener noreferrer" }, `Get a key from ${a.name}`), `. ${KEY_NOTE(a)}`)];
  return a.has_key ? fold(`key-${a.id}`, "Change the key", form) : form;
}

function addressForm(a) {
  const url = el("input", { type: "text", id: "custom-url", placeholder: "https://api.groq.com/openai/v1" });
  url.dataset.key = url.id;
  url.value = saved("custom").url || "";
  const box = keyBox(a);
  box.placeholder = a.has_key ? box.placeholder : "Leave empty if it needs none";
  return [field("Address", url), field("API key", box), el("p", { class: "meta" }, KEY_NOTE(a)),
    el("div", {}, keyed(el("button", { type: "button", onclick: doing(async () => {
      if (!/^https?:\/\/\S+$/.test(url.value.trim())) throw new Error("Give the service's address, starting with https://.");
      if (box.value.trim()) await api("ais/key", { id: a.id, key: box.value });
      save("custom", { url: url.value.trim() });
      delete tests[a.id];
      await loadAis(true);
    }) }, "Save address"), "save-custom"))];
}

// --- new work --------------------------------------------------------------
function drawComposer() {
  const repo = state.repo;
  const other = repo && !repo.isNew && repo.slug.split("/")[0].toLowerCase() !== state.account.toLowerCase();
  page("new", [region("c-form", "stack"), region("c-repo")]);
  drawRepo();
  draw($("c-form"), [repo, state.account, state.only, state.stacks, drafts.issue, state.ais.length], () => {
    const prompt = typed("prompt", { rows: 7, maxLength: 8000, placeholder: "Say what you want in your own words. Anything you leave out gets a sensible default, and you see those defaults before building starts." });
    const stack = el("select", { id: "stack" }, el("option", { value: "" }, "Let the factory decide"),
      state.stacks.map((s) => el("option", { value: s.name }, s.name[0].toUpperCase() + s.name.slice(1))));
    stack.value = drafts.stack ?? "";
    stack.addEventListener("change", () => { drafts.stack = stack.value; });
    const who = el("div", { id: "c-ai", class: "stack tight" });
    const limit = el("div"), why = el("p", { class: "meta" });
    const showLimit = () => {
      const a = byId(drafts["c-choice"]) || favourite();
      const dollars = !a || inDollars(a, choiceFor(a));
      limit.replaceChildren(limitBox(dollars, "limit", "10", String(SOME_CALLS)));
      why.textContent = dollars ? "" : WHY_CALLS;
    };
    who.addEventListener("picked", showLimit);
    drawPicker(who, "c");
    showLimit();
    const start = doing(async () => {
      if (!repo) { toast("Choose a repository first."); return pickRepo(); }
      const a = byId(drafts["c-choice"]) || favourite();
      if (!a) throw new Error("Set up an AI first.");
      const ai = choiceFor(a);
      if (needsModel(a, ai)) throw new Error(`Type the model ${a.name} should use.`);
      const made = await api("runs", { ai, account: state.account, repo: repo.slug, new_repo: !!repo.isNew, public: !!repo.isNew && !repo.private,
        issue: drafts.issue, prompt: prompt.value, stack: stack.value, ...limits("limit"),
        approve_spec: drafts.approve ?? true, trusted: !!drafts.trust });
      delete drafts.prompt; delete drafts.issue;
      location.hash = `#/run/${made.id}`;
    });
    return [
      el("section", { class: "head" }, el("h1", {}, !repo ? "What should the factory build?" : repo.isNew ? `Build ${repo.slug.split("/")[1]}` : `Change ${repo.slug}`),
        el("p", { class: "meta" }, !state.account ? el("span", {}, "First ", el("button", { class: "link", type: "button", onclick: () => signIn(missingAccount()) }, missingAccount() ? `sign in to GitHub as ${missingAccount()}` : "sign in to GitHub"), ".")
          : !repo ? "Choose a repository at the top, or create a new one."
          : repo.isNew ? `A new ${repo.private ? "private" : "public"} repository under ${state.account}, created when you publish.`
          : `Work happens in a separate copy. ${repo.slug} only changes when you publish a pull request.`)),
      el("section", { class: "panel" },
        drafts.issue ? el("div", { class: "row between" },
          el("p", {}, el("span", { class: "tag" }, `Issue #${drafts.issue.number}`), " closes when you merge the pull request."),
          el("button", { type: "button", onclick: () => { delete drafts.issue; delete drafts.prompt; drawComposer(); } }, "Remove")) : null,
        field("What do you want?", prompt),
        drafts.issue && drafts.issue.author !== state.account
          ? el("p", { class: "note" }, `${drafts.issue.author || "Someone else"} wrote this text. Read it, and change anything you do not want built.`) : null,
        el("section", {}, el("h2", {}, "Who does the work"), who),
        el("div", { class: "row" }, field("Built with", stack), limit), why,
        ticked("approve", "Show me the spec before building. Most of the cost comes after it.", true),
        other ? ticked("trust", `I trust ${repo.slug}. Its code and tests will run on this computer.`, false) : null,
        el("div", { class: "row" }, el("button", { class: "primary", type: "button", onclick: start }, "Start the line"))),
      el("p", { class: "meta" }, "New here? ", el("button", { class: "link", type: "button", onclick: startDemo }, "Try a demo run"),
        ". It is free and shows each step with scripted answers instead of a real AI."),
    ];
  });
}

// --- issues and pull requests of the chosen repository ---------------------
function takeIssue(issue) {
  const text = `${issue.title}\n\n${issue.body}`.trim();
  const own = drafts.issue ? "" : (drafts.prompt || "").trim();     // keep what the person typed
  drafts.prompt = (own ? `${own}\n\n${text}` : text).slice(0, 8000);
  drafts.issue = { number: issue.number, title: issue.title, author: issue.author };
  drawComposer();
  window.scrollTo(0, 0);
  $("prompt").focus();
  $("prompt").setSelectionRange(0, 0);
}

const github = (url, text) => /^https:\/\/github\.com\//.test(url)
  ? el("a", { href: url, target: "_blank", rel: "noopener noreferrer" }, text) : text;

function pullState(p) {
  const base = p.state === "MERGED" ? ["Merged", "good"] : p.state === "CLOSED" ? ["Closed", ""] : p.draft ? ["Draft", ""] : ["Open", "good"];
  const checks = { failing: ["Checks failing", "bad"], running: ["Checks running", ""], passing: ["Checks passing", "good"] }[p.checks];
  const review = { APPROVED: ["Approved", "good"], CHANGES_REQUESTED: ["Changes requested", "call"] }[p.review];
  const open = p.state === "OPEN";
  return [base, open && checks, open && review].filter(Boolean).flatMap(([t, tone], i) => [i ? " · " : "", el("span", { class: `status ${tone}` }, t)]);
}

function drawRepo() {
  const v = state.view;
  const usable = state.repo && !state.repo.isNew;
  const working = Object.fromEntries(state.runs.filter((r) => r.issue && r.status !== "cancelled" && r.repo.toLowerCase() === state.repo?.slug.toLowerCase())
    .reverse().map((r) => [r.issue.number, { id: r.id, status: r.status }]));
  draw($("c-repo"), [usable, state.repo, v, working], () => {
    if (!usable) return null;
    if (!v) return el("p", { class: "meta" }, "Loading issues and pull requests…");
    if (v.error) return el("p", { class: "tag call" }, `Issues and pull requests could not be loaded. ${v.error}`);
    return el("div", { class: "panel" },
      el("section", {}, el("h2", {}, "Open issues"), v.issues.length ? el("ul", { class: "items" }, v.issues.map((i) => {
        const run = working[i.number];
        const button = el("button", { type: "button", onclick: () => takeIssue(i) }, "Work on this");
        button.dataset.key = `issue-${i.number}`;
        return el("li", { class: "row between" }, el("div", { class: "grow" }, el("p", {}, el("span", { class: "tag" }, `#${i.number} `), i.title),
          el("p", { class: "meta" }, `by ${i.author || "unknown"}`, i.labels.length ? ` · ${i.labels.join(", ")}` : "")),
          run ? el("a", { href: `#/run/${run.id}` }, badge(run.status)) : button);
      })) : el("p", { class: "meta" }, "No open issues.")),
      el("section", {}, el("h2", {}, "Pull requests"), v.pulls.length ? el("ul", { class: "items" }, v.pulls.map((p) =>
        el("li", {}, el("p", {}, github(p.url, `#${p.number} ${p.title}`)),
          el("p", { class: "meta" }, pullState(p), p.ours ? " · by the factory" : ` · by ${p.author || "unknown"}`))))
        : el("p", { class: "meta" }, "No open pull requests, and none from the factory yet.")));
  });
}

let viewLoading = "";
async function loadRepo() {
  const { account, repo } = state;
  if (!repo || repo.isNew || !account) return;
  const key = `${account} ${repo.slug}`;
  if (viewLoading === key) return;
  viewLoading = key;
  let view;
  try { view = await api(`repo?account=${encodeURIComponent(account)}&repo=${encodeURIComponent(repo.slug)}`); }
  catch (e) { view = { error: e.message }; }
  if (viewLoading === key) viewLoading = "";
  if (state.account !== account || state.repo?.slug !== repo.slug) return;
  state.view = view;
  if ($("c-repo")) drawRepo();
}

// --- one run ---------------------------------------------------------------
function requirementList(d) {
  const kind = { stated: "You asked for this", convention: "Usual for this kind of app", assumption: "Assumed" };
  const extra = d.criteria.filter((c) => c.provenance !== "stated");
  return [
    el("section", {}, el("h2", {}, "What you asked for"), el("ul", { class: "items" }, d.requirements.map((r) =>
      el("li", {}, el("span", { class: "tag" }, `“${r.quote}”`), el("p", {}, r.reading),
        r.criteria.length ? el("ul", {}, r.criteria.map((c) => el("li", {}, c.text))) : el("p", { class: "tag bad" }, "Not covered"))))),
    extra.length ? fold("extra", `Added by the factory (${extra.length})`, el("ul", { class: "items" }, extra.map((c) =>
      el("li", {}, c.text, el("p", { class: "meta" }, kind[c.provenance] || c.provenance))))) : null,
  ];
}

function questionList(d) {
  if (!d.questions.length) return null;
  return el("section", {}, el("h2", {}, "Questions it answered for itself"), el("ul", { class: "items" }, d.questions.map((q) =>
    el("li", {}, el("span", { class: "tag" }, q.question), el("p", {}, q.answer ? `Your answer: ${q.answer}` : `It chose: ${q.default_taken}`)))));
}

function assumptionList(d) {
  if (!d.assumptions.length) return null;
  return fold("assumptions", `Assumptions (${d.assumptions.length})`, el("ul", { class: "items" }, d.assumptions.map((a) =>
    el("li", {}, a.claim, el("p", { class: "meta" }, a.because)))));
}

function act(d, action, body = {}) {
  return api(`runs/${d.id}/${action}`, body).then(refreshAll);
}

function continuePanel(d, title, text, button = "Continue") {
  const who = el("div", { class: "stack tight" }), limit = el("div");
  const key = `go-${d.id}`;
  // The AI and models to continue with, or nothing if the person left them as they were.
  const other = () => {
    if (d.demo || !opened.has(`${key}-ai`)) return undefined;
    const a = byId(drafts[`${key}-choice`]) || byId(d.ai.id), keep = withRun(key, d.ai);
    const c = a && { ...choiceFor(a), strong: keep.get(a, "strong"), fast: keep.get(a, "fast") };
    return !c || (c.id === d.ai.id && c.strong === d.ai.strong && c.fast === d.ai.fast) ? undefined : c.id === d.ai.id ? { ...c, url: d.ai.url } : c;
  };
  const showLimit = () => {
    const c = other();
    const calls = d.max_calls && d.calls < d.max_calls * 0.8 ? d.max_calls : d.calls + SOME_CALLS;
    limit.replaceChildren(limitBox(c ? inDollars(byId(c.id), c) : d.ai.in_dollars, key,
      String(d.max_usd && d.cost < d.max_usd * 0.8 ? d.max_usd : Math.min(MAX_USD, Math.ceil(d.cost + 3))), String(Math.min(MAX_CALLS, calls))));
  };
  if (!d.demo) { who.addEventListener("picked", showLimit); drawPicker(who, key, d.ai); }
  showLimit();
  const note = typed(`note-${d.id}`, { rows: 2, placeholder: "Optional" });
  return el("section", { class: "panel attention" }, el("h2", {}, title), text ? el("p", { class: "ask" }, text) : null,
    field("Anything it should know?", note),
    d.demo ? null : fold(`${key}-ai`, `Working with ${d.ai.name}. Use another AI?`, who),
    el("p", { class: "meta" }, `${spent(d)} used so far. The limit below includes that.`),
    el("div", { class: "row" }, limit,
      el("button", { class: "primary", type: "button", onclick: doing(async () => {
        await act(d, "resume", { ...limits(key), note: note.value, ai: other() });
        delete drafts[note.id];
        delete drafts[`${key}-choice`];
      }) }, button), undoButton(d)));
}

// The version before the last round of fixes, in case the round made things worse.
function undoButton(d) {
  return d.can_undo ? el("button", { type: "button", onclick: () => openDialog("Go back to the version before these fixes?",
    el("p", {}, "The code, tests and PR check return to how they were. The fixes stay on their own branch in the local copy, and the money spent stays spent."),
    el("div", { class: "row" }, el("button", { class: "primary", type: "button", onclick: doing(async () => { await act(d, "undo"); $("dialog").close(); }) }, "Go back"), closeButton())) }, "Undo these fixes") : null;
}

function publishPanel(d) {
  const blocked = d.review?.verdict === "request_changes";
  const where = d.new_repo ? `${d.repo}, a new ${d.public ? "public" : "private"} repository` : d.repo;
  const publish = async (override) => {
    await act(d, "publish", { account: d.account, repo: d.repo, override });
    if ($("dialog").open) $("dialog").close();
  };
  const left = canFix(d) ? el("p", {}, "Something in the PR check you want changed? ", el("button", { class: "link", type: "button", onclick: () => { chosenTab[d.id] = "result"; drawRun(d); $("fixes")?.scrollIntoView({ block: "start" }); } }, "Choose what to fix"), ".") : null;
  if (d.demo) return el("section", { class: "panel" }, el("h2", {}, d.fix_round ? "The fixes are in" : "The demo is finished"),
    el("p", {}, "A real run would now offer to publish a pull request. Demo runs stay on this computer."), left, d.can_undo ? el("div", {}, undoButton(d)) : null);
  if (!d.review && !d.review_text) return continuePanel(d, "The PR check has not finished", d.reason, "Run the PR check");
  if (!d.signed_in) return el("section", { class: "panel attention" }, el("h2", {}, `Sign in as ${d.account} to publish`),
    el("p", {}, `This run belongs to ${d.account}, which is not signed in on this computer.`),
    el("div", {}, el("button", { class: "primary", type: "button", onclick: () => signIn(d.account) }, "Show me how")));
  return el("section", { class: "panel attention" }, el("h2", {}, blocked ? "The PR check found problems" : d.update ? "The fixes are ready to send" : "Ready to publish"),
    el("p", {}, d.update ? `Sending them adds the new commits to pull request #${d.pr.number} on ${d.repo} and replaces its description. You merge it on GitHub.`
      : `Publishing opens a pull request on ${where}, as ${d.account}. You merge it on GitHub.`), left,
    el("div", { class: "row" },
      el("button", { class: blocked ? "" : "primary", type: "button", onclick: blocked
        ? () => openDialog("Publish with open problems?", el("p", {}, `The PR check asked for changes. The pull request on ${d.repo} will list them.`),
            el("div", { class: "row" }, el("button", { class: "primary", type: "button", onclick: doing(() => publish(true)) }, `Publish as ${d.account}`), closeButton()))
        : doing(() => publish(false)) }, d.update ? `Update pull request #${d.pr.number} as ${d.account}`
          : `Publish to ${d.repo} as ${d.account}${d.new_repo ? (d.public ? " (public)" : " (private)") : ""}`), undoButton(d)));
}

function actionPanel(d) {
  switch (d.status) {
    case "awaiting_approval": {
      const text = typed(`revise-${d.id}`, { rows: 3, placeholder: "For example: let me approve each detected expense before it is saved" });
      return el("section", { class: "panel attention" }, el("h2", {}, "Check the spec before it builds"),
        el("p", {}, `${spent(d)} of ${limitOf(d)} used so far. Building can use the rest. The full spec is under the Spec tab, with the questions it answered for you.`),
        el("div", {}, el("button", { class: "primary", type: "button", onclick: doing(() => act(d, "approve")) }, "Approve and build")),
        field("Or say what to change", text),
        el("div", {}, el("button", { type: "button", onclick: doing(async () => { await act(d, "revise", { text: text.value }); delete drafts[text.id]; }) }, "Rewrite the spec")));
    }
    case "ready": return publishPanel(d);
    case "budget_exhausted": return continuePanel(d, "It reached the limit", "Finished work is saved. Raise the limit to continue from here.", "Raise and continue");
    case "stopped": return continuePanel(d, "You stopped this run", "Finished work is saved.");
    case "interrupted": return continuePanel(d, "This run was interrupted", "It ended without finishing, for example because the computer restarted. Finished work is saved.");
    case "failed": case "blocked": return continuePanel(d, "The factory could not finish", d.reason, "Try again");
    case "published": case "merged": case "closed": case "pr_failing": case "pr_changes":
      return el("section", { class: `panel ${["pr_failing", "pr_changes"].includes(d.status) ? "attention" : ""}` }, el("h2", {}, `Pull request #${d.pr.number}`),
        d.pr.state ? el("p", {}, pullState(d.pr)) : null,
        el("p", {}, github(d.pr.url, `Open it on GitHub (${d.repo})`)),
        canFix(d) ? el("p", {}, el("button", { class: "link", type: "button", onclick: () => { chosenTab[d.id] = "result"; drawRun(d); $("fixes")?.scrollIntoView({ block: "start" }); } }, "Choose what to fix"), " from the PR check, and update this pull request.") : null);
    case "queued": return el("section", { class: "panel" }, el("p", {}, "Waiting its turn. One run at a time works on a repository, and two at a time overall."),
      el("div", {}, el("button", { type: "button", onclick: doing(() => act(d, "stop")) }, "Cancel")));
    case "running": return el("div", {}, el("button", { type: "button", onclick: doing(() => act(d, "stop")) }, "Stop after this step"));
    default: return null;
  }
}

// --- fixing what the PR check found ----------------------------------------
const canFix = (d) => !!d.review && ["ready", "published", "pr_failing", "pr_changes"].includes(d.status);
const SEVERITY = { blocker: ["Blockers", "bad"], important: ["Should fix", "call"], nit: ["Minor", ""] };

function reviewFindings(d) {
  const fixable = canFix(d);
  const id = (f) => `fix-${d.id}-${d.fix_round}-${f.id}`;            // findings are renumbered every round
  // A scan result such as "dependency added" asks for a look, not for a change.
  const wanted = (f) => drafts[id(f)] ?? (f.severity !== "nit" && f.source !== "scan");
  const chosen = () => d.review.findings.filter(wanted);
  const button = el("button", { class: "primary", type: "button" });
  const all = el("button", { type: "button" });
  button.dataset.key = "fix-go"; all.dataset.key = "fix-all";
  const note = fixable && typed(`fixnote-${d.id}-${d.fix_round}`, { rows: 2, placeholder: "Optional. Anything else you want changed." });
  const count = () => {
    const n = chosen().length + (note.value.trim() ? 1 : 0);
    button.disabled = !n;
    button.textContent = n ? `Fix ${n === 1 ? "this" : `these ${n}`}` : "Nothing chosen";
    all.textContent = chosen().length === d.review.findings.length ? "Untick all" : "Tick all";
  };
  const row = (f) => {
    const about = el("div", { class: "grow" }, el("p", {}, f.claim), el("p", { class: "meta" }, f.location),
      fold(`why-${d.id}-${d.fix_round}-${f.id}`, "Why it matters", el("p", {}, f.failure_scenario), f.suggestion ? el("p", { class: "meta" }, `Suggested: ${f.suggestion}`) : null));
    if (!fixable) return el("li", {}, about);
    const box = el("input", { type: "checkbox", id: id(f), "aria-label": `Fix: ${f.claim}` });
    box.checked = wanted(f);
    box.dataset.key = box.id;
    box.addEventListener("change", () => { drafts[id(f)] = box.checked; count(); });
    return el("li", { class: "pick" }, box, about);
  };
  const groups = Object.entries(SEVERITY).map(([key, [title, tone]]) => {
    const some = d.review.findings.filter((f) => f.severity === key);
    return some.length ? [el("h3", { class: tone }, `${title} (${some.length})`), el("ul", { class: "items" }, some.map(row))] : null;
  });
  if (!fixable) return groups;
  const limit = `fix-${d.id}-${d.fix_round}`;
  const limitField = limitBox(d.ai.in_dollars, limit, String(Math.min(MAX_USD, Math.max(d.max_usd, Math.ceil(d.cost + 10)))),
    String(Math.min(MAX_CALLS, Math.max(d.max_calls, d.calls + SOME_CALLS))));
  note.addEventListener("input", count);
  all.addEventListener("click", () => {
    const on = chosen().length !== d.review.findings.length;
    for (const f of d.review.findings) { drafts[id(f)] = on; $(id(f)).checked = on; }
    count();
  });
  button.addEventListener("click", doing(async () => {
    const send = chosen().map((f) => f.id);
    if (!send.length && !note.value.trim()) throw new Error("Tick something to fix, or say what to change.");
    await api(`runs/${d.id}/fix`, { findings: send, note: note.value, ...limits(limit) });
    delete chosenTab[d.id];
    await refreshAll();
    window.scrollTo(0, 0);
  }));
  count();
  const form = [field("Anything else?", note), limitField, el("p", { class: "meta" }, `${spent(d)} used so far. The limit includes that.`),
    el("p", { class: "meta" }, "The builder makes the fixes, a separate reader confirms each one, and the PR check runs again. What you leave unticked counts as accepted and is not raised again, unless it is a blocker."),
    el("div", { class: "row fixbar" }, button, d.review.findings.length ? all : null)];
  return d.review.findings.length ? [groups, form] : fold(`more-${d.id}`, "Ask for another change", form);
}

function results(d) {
  const asked = (f) => f.lens === "owner" || f.lens?.startsWith("pr:");
  const mine = d.findings.filter(asked);
  const open = d.findings.filter((f) => f.verdict === "must_fix" && f.status !== "fixed");
  const fixed = d.findings.filter((f) => f.status === "fixed" && !asked(f));
  const minor = d.findings.filter((f) => f.verdict !== "must_fix" && f.status !== "fixed");
  const item = (f) => el("li", {}, f.claim, el("p", { class: "meta" }, f.location));
  const verdict = { approve: ["Approved", "good"], comment: ["No blocking problems, but read the notes", "call"], request_changes: ["Changes needed", "bad"] };
  const blocks = [];
  if (mine.length) {
    const done = mine.filter((f) => f.status === "fixed");
    blocks.push(el("section", {}, el("h2", {}, "Your fixes"), el("p", { class: `tag ${done.length === mine.length ? "good" : "call"}` },
      `${done.length} of ${mine.length} fixed and confirmed`), done.length ? fold(`mine-${d.id}`, "See what was fixed", el("ul", { class: "items" }, done.map(item))) : null));
  }
  if (d.review) {
    const [text, tone] = verdict[d.review.verdict] || [d.review.verdict, ""];
    blocks.push(el("section", { id: "fixes" }, el("h2", {}, d.fix_round ? "PR check after the fixes" : "PR check"), el("p", { class: `tag ${tone}` }, text),
      d.review.incomplete?.length ? el("p", { class: "tag call" }, `Not finished: ${d.review.incomplete.join(", ").replaceAll("_", " ")}`) : null,
      reviewFindings(d),
      d.review.accepted?.length ? fold(`left-${d.id}`, `Left as is by you (${d.review.accepted.length})`, el("ul", { class: "items" }, d.review.accepted.map(item))) : null));
  } else if (d.review_text) blocks.push(fold("review", "PR check report", el("pre", {}, d.review_text)));
  if (d.tests !== null) blocks.push(el("section", {}, el("h2", {}, "Tests"), el("p", { class: `tag ${d.tests ? "good" : "bad"}` }, d.tests ? "All pass" : "Some fail")));
  if (d.findings.length) blocks.push(el("section", {}, el("h2", {}, "Code review"),
    open.length ? el("ul", { class: "items" }, open.map((f) => { const li = item(f); li.prepend(el("p", { class: "tag bad" }, "Must fix")); return li; })) : el("p", { class: "tag good" }, "Nothing left to fix"),
    fixed.length ? fold("fixed", `Found and fixed (${fixed.length})`, el("ul", { class: "items" }, fixed.map(item))) : null,
    minor.length ? fold("minor", `Accepted as minor (${minor.length})`, el("ul", { class: "items" }, minor.map(item))) : null));
  return blocks;
}

const TABS = [["result", "Result"], ["spec", "Spec"], ["code", "Code changes"], ["activity", "Activity"]];
const chosenTab = {};         // per run, once the person picks one

function drawTabs(d, current) {
  draw($("r-tabs"), [d.id, current], () => el("div", { class: "tabs", role: "tablist", "aria-label": "Run details" }, TABS.map(([key, text], i) => {
    const b = el("button", { type: "button", role: "tab", id: `tab-${key}`, "aria-selected": String(key === current), "aria-controls": "r-tab", tabIndex: key === current ? 0 : -1,
      onclick: () => { chosenTab[d.id] = key; drawRun(d); },
      onkeydown: (e) => {
        const step = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
        if (!step) return;
        const next = TABS[(i + step + TABS.length) % TABS.length][0];
        chosenTab[d.id] = next;
        drawRun(d);
        $(`tab-${next}`).focus();
      } }, text);
    b.dataset.key = `tab-${key}`;
    return b;
  })));
}

const patches = {};           // run id -> { at, diff }
async function loadPatch(d) {
  const at = `${d.status} ${d.cost}`;
  if (patches[d.id]?.at === at) return;
  const old = patches[d.id];
  patches[d.id] = { at, diff: old?.diff, cut: old?.cut };
  try { patches[d.id] = { at, ...(await api(`runs/${d.id}/diff`)) }; }
  catch (e) { patches[d.id] = { at, diff: "", error: e.message }; }
  if (runId() === d.id && state.detail?.id === d.id) drawRun(state.detail);
}

function codeTab(d) {
  const p = patches[d.id];
  if (!p || p.diff === undefined) return el("p", { class: "meta" }, "Loading the changes…");
  if (p.error) return el("p", { class: "tag bad" }, p.error);
  if (!p.diff) return el("p", { class: "meta" }, "No code yet.");
  const files = p.diff.split(/^(?=diff --git )/m).filter((f) => f.startsWith("diff --git "));
  return [el("h2", {}, `${files.length} ${files.length === 1 ? "file" : "files"} changed`), files.map((f) => {
    const lines = f.split("\n");
    const name = (lines.find((l) => l.startsWith("+++ b/")) || "").slice(6) || (lines[0].match(/ b\/(.+)$/) || [])[1] || "file";
    const from = lines.findIndex((l) => l.startsWith("@@"));      // -1 for a rename or a binary file
    const code = from < 0 ? [] : lines.slice(from);
    const plus = code.filter((l) => l[0] === "+").length, minus = code.filter((l) => l[0] === "-").length;
    const body = el("pre", { class: "patch", tabIndex: 0 });
    const key = `code-${d.id}-${name}`;
    const box = fold(key, "", body);
    box.firstChild.append(name, " ", el("span", { class: "num good" }, `+${plus}`), " ", el("span", { class: "num bad" }, `-${minus}`));
    const fill = () => {
      if (!box.open || body.childNodes.length) return;
      const shown = from < 0 ? lines : code;
      body.append(...shown.slice(0, 1500).map((l) => el("span", { class: l[0] === "+" ? "add" : l[0] === "-" ? "del" : l[0] === "@" ? "at" : "" }, l || " ")));
      if (shown.length > 1500) body.append(el("span", { class: "at" }, "The rest of this file is not shown."));
    };
    box.addEventListener("toggle", fill);
    fill();
    return box;
  }), p.cut ? el("p", { class: "note" }, "This change is very large, so only the first part is shown.") : null];
}

function activityTab(d) {
  return d.activity.length ? el("ol", { class: "log" }, [...d.activity].reverse().map((a) => el("li", {},
    el("span", { class: "meta num" }, a.at ? new Date(a.at * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : ""),
    el("span", { class: a.tone }, a.text)))) : el("p", { class: "meta" }, "Nothing has happened yet.");
}

function drawCrew(d) {
  const dollars = d.ai.in_dollars, size = (c) => (dollars ? c.usd : c.calls), words = dollars ? usd : count;
  const share = dollars ? (d.max_usd ? d.cost / d.max_usd : 0) : d.max_calls ? d.calls / d.max_calls : 0;
  draw($("r-crew"), [d.crew, d.cost, d.calls, d.max_usd, d.max_calls, d.ai, d.status], () => {
    const by = ["spec", "tests", "build", "review", "check", "lead"].map((k) => [k, d.crew.filter((c) => c.stage === k).reduce((a, c) => a + size(c), 0)]).filter(([, v]) => v > 0);
    const total = by.reduce((a, [, v]) => a + v, 0);
    return [
      el("section", { class: "panel" }, el("h2", {}, "Crew"), d.demo ? null : el("p", { class: "meta" }, `${d.ai.name}. Lead: ${d.ai.strong}. Everyone else: ${d.ai.fast}.`), el("ul", { class: "crew" }, d.crew.map((c) =>
        el("li", { class: `s-${c.stage} ${c.working ? "working" : c.calls ? "" : "idle"}` }, el("span", { class: "face" }, icon(c.stage)), el("b", {}, c.name),
          c.working ? el("span", { class: "status good" }, "Working") : null, el("span", { class: "meta" }, c.does))))),
      el("section", { class: "panel" }, el("h2", {}, dollars ? "Spend" : "AI calls"),
        el("div", { class: `limit ${share >= 0.8 ? "high" : ""}` }, el("p", {}, el("b", { class: "num" }, dollars ? usd(d.cost) : d.calls), ` of ${limitOf(d)}`),
          el("progress", { max: 1, value: Math.min(1, share), "aria-label": "Share of the limit used" }),
          share >= 0.8 && ACTIVE.includes(d.status) ? el("p", { class: "call" }, "It stops at the limit and keeps its work.") : null),
        total ? el("div", {}, el("h3", {}, "Where it went"), el("div", { class: "spend", "aria-hidden": "true" }, by.map(([k, v]) => {
          const bar = el("i", { class: `s-${k}`, title: `${STAGE[k]}: ${words(v)} (${Math.round(100 * v / total)}%)` });
          bar.style.flexGrow = 100 * v / total;      // under 1 in all, flex would leave a gap
          return bar;
        })), el("ul", { class: "key" }, by.map(([k, v]) => el("li", { class: `s-${k}` }, el("i", { "aria-hidden": "true" }), STAGE[k], el("span", { class: "num" }, dollars ? usd(v) : v))))) : null)];
  });
}

function drawRun(d) {
  state.detail = d;
  if ($("main").dataset.run !== d.id) {
    delete $("main").dataset.page;
    page("run", [region("r-head"), region("r-line"),
      el("div", { class: "two" }, el("div", { class: "stack" }, region("r-action", "stack"), region("r-tabs"), el("div", { id: "r-tab", role: "tabpanel" })), region("r-crew", "stack"))]);
    $("main").dataset.run = d.id;
  }
  draw($("r-head"), [d.title, d.prompt, d.status, d.repo, d.demo, d.stack, d.changes, d.issue], () => el("section", { class: "head" },
    d.demo ? el("p", { class: "note" }, "Demo: scripted answers, not a real AI") : null,
    el("h1", {}, d.title || d.issue?.title || (ACTIVE.includes(d.status) ? "Reading your request" : "Untitled run")),
    el("p", { class: "meta" }, badge(d.status, d.demo), d.demo ? "" : ` · ${d.repo} as ${d.account}`, d.stack ? ` · ${d.stack}` : ""),
    d.prompt.length > 320 ? fold(`ask-${d.id}`, "Your request", el("p", { class: "ask" }, d.prompt)) : el("p", { class: "ask" }, d.prompt),
    d.issue ? el("p", { class: "meta" }, `For issue #${d.issue.number}: ${d.issue.title}`) : null,
    d.changes ? el("p", { class: "ask" }, el("span", { class: "tag" }, "Your changes: "), d.changes) : null));
  const word = { active: "Working", waiting: "Needs you", halted: "Stopped" };
  const stages = d.stages.map((s) => (d.demo && d.status === "ready" && s.state === "waiting" ? { ...s, state: "todo" } : s));   // a demo has no pull request to wait for
  draw($("r-line"), stages, () => el("ol", { class: "line", "aria-label": "Progress" }, stages.map((s) =>
    el("li", { class: `s-${s.key} ${s.state}` }, el("span", { class: "disc" }, icon(s.key)), el("span", {}, s.label), word[s.state] ? el("small", {}, word[s.state]) : null))));
  draw($("r-action"), [d.status, d.reason, d.max_usd, d.signed_in, d.review, d.pr, d.error, d.can_undo, d.update, canFix(d), state.ais, d.ai, d.max_calls, ACTIVE.includes(d.status) ? 0 : d.cost], () => [
    d.error ? el("section", { class: "panel attention" }, el("h2", {}, "The last step failed"), el("pre", {}, d.error)) : null, actionPanel(d)]);
  drawCrew(d);
  const tab = chosenTab[d.id] || (d.status === "awaiting_approval" ? "spec" : ACTIVE.includes(d.status) || !d.criteria.length ? "activity" : "result");
  drawTabs(d, tab);
  if (tab === "code") loadPatch(d);
  const data = { result: [d.findings, d.review, d.review_text, d.tests, d.pr_text, canFix(d), d.fix_round, d.cost, d.calls, d.max_usd], spec: [d.requirements, d.criteria, d.questions, d.assumptions],
    code: [patches[d.id]?.at, patches[d.id]?.diff?.length], activity: d.activity }[tab];
  $("r-tab").setAttribute("aria-labelledby", `tab-${tab}`);
  draw($("r-tab"), [d.id, tab, data], () => {
    if (tab === "activity") return el("div", { class: "panel" }, activityTab(d));
    if (tab === "code") return el("div", { class: "panel" }, codeTab(d));
    if (tab === "spec") return el("div", { class: "panel" }, d.criteria.length ? [requirementList(d), questionList(d), assumptionList(d)] : el("p", { class: "meta" }, "The spec is not written yet."));
    const blocks = results(d);
    if (d.pr_text) blocks.push(fold("prtext", "Pull request description", el("pre", {}, d.pr_text)));
    return el("div", { class: "panel" }, blocks.length ? blocks : el("p", { class: "meta" }, "Results appear here once the code has been tested."));
  });
}

// --- loop ------------------------------------------------------------------
const runId = () => (location.hash.match(/^#\/run\/([A-Za-z0-9-]+)$/) || [])[1];

async function refreshAll() {
  drawBar();
  const at = location.hash, id = runId();
  try {
    const [runs, detail] = await Promise.all([api("runs"), id ? api(`runs/${id}`) : null]);
    state.runs = runs;
    if (at !== location.hash) return;           // the person moved on while this loaded
    drawRail();
    if (detail) return drawRun(detail);
    if (at === "#/new") { drawComposer(); return void loadRepo(); }
    if (at === "#/history") return drawHistory();
    if (at === "#/ai") return drawAis();
    drawFloor();
  } catch (e) {
    if (id && $("main").dataset.run !== id && $("offline").hidden) {
      delete $("main").dataset.page;
      page("missing", [el("section", { class: "head" }, el("h1", {}, "That run could not be opened"), el("p", {}, e.message))]);
    }
  }
}

function tick() {
  const busy = state.runs.some((r) => ACTIVE.includes(r.status));
  setTimeout(async () => { if (!document.hidden) await refreshAll(); tick(); }, busy ? 1500 : 4000);
}

$("account").addEventListener("change", (e) => {
  if (e.target.value !== "+") return setAccount(e.target.value);
  e.target.value = state.account;
  signIn(missingAccount());
});
$("repo").addEventListener("click", pickRepo);
document.querySelector(".skip").addEventListener("click", (e) => { e.preventDefault(); $("main").focus(); });
window.addEventListener("hashchange", async () => { await refreshAll(); window.scrollTo(0, 0); $("main").focus({ preventScroll: true }); });
document.addEventListener("visibilitychange", () => { if (!document.hidden) refreshAll(); });

(async () => {
  try {
    const setup = await api("setup");
    state.accounts = setup.accounts;
    state.stacks = setup.stacks;
    state.only = setup.only;
    const saved = localStorage.getItem("account");
    const pick = setup.accounts.find((a) => a.login === saved) || setup.accounts.find((a) => a.active) || setup.accounts[0];
    if (pick) { state.account = pick.login; try { state.repo = JSON.parse(localStorage.getItem(`repo:${pick.login}`)); } catch { /* none saved */ } }
  } catch (e) { toast(e.message); }
  loadAis().catch((e) => toast(e.message));
  await refreshAll();
  tick();
})();
