// Munshi's page. Plain modules, no build step. All case text is inserted as text, never as markup.
const $ = (id) => document.getElementById(id);
const el = (tag, props = {}, ...kids) => {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "on") for (const [e, f] of Object.entries(v)) node.addEventListener(e, f);
    else if (k === "class") node.className = v;
    else if (k in node && k !== "role" && k !== "list") node[k] = v;
    else node.setAttribute(k, v === true ? "" : v);
  }
  node.append(...kids.flat(9).filter((k) => k !== null && k !== undefined && k !== false));
  return node;
};
const link = (text, go, more = {}) => el("button", { type: "button", class: "link", on: { click: go }, ...more }, text);
const api = async (path, body) => {
  const reply = await fetch(path, body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {});
  const data = await reply.json().catch(() => ({}));
  if (!reply.ok) throw new Error(typeof data.detail === "string" ? data.detail : "That did not work. Check the text you entered and try again.");
  return data;
};
let toastTimer;
const toast = (text) => {
  $("toast").textContent = text;
  $("toast").hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => ($("toast").hidden = true), 7000);
};
const attempt = (fn) => async (...a) => { try { await fn(...a); } catch (problem) { toast(problem.message); } };

// ---- words
const title = (id) => { const t = String(id || "").replace(/^matter-[a-z]-/, "").replace(/-/g, " "); return t.charAt(0).toUpperCase() + t.slice(1); };
const human = (text) => String(text || "").replace(/\bmatter-[a-z]-[a-z]+(?:-[a-z]+)*\b/g, (id) => title(id)).replace(/\b(matter-brief|research-note)\b/g, (id) => title(id));
const words = (k) => { const t = String(k).replace(/_/g, " "); return t.charAt(0).toUpperCase() + t.slice(1); };
const person = (id) => app.people.find((p) => p.id === id)?.name || id;
const day = (iso) => new Intl.DateTimeFormat("en-IN", { weekday: "long", day: "numeric", month: "long", year: "numeric", timeZone: "Asia/Kolkata" }).format(new Date(iso));
const hour = (iso) => new Intl.DateTimeFormat("en-IN", { hour: "2-digit", minute: "2-digit", hour12: false, timeZone: "Asia/Kolkata" }).format(new Date(iso));
const when = (iso) => { const d = new Date(iso); return /^\d{4}-\d\d-\d\d$/.test(iso) ? new Intl.DateTimeFormat("en-IN", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" }).format(d) : isNaN(d) || !/T/.test(iso) ? String(iso) : new Intl.DateTimeFormat("en-IN", { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit", hour12: false, timeZone: "Asia/Kolkata" }).format(d); };
const count = (n, one, many = one + "s") => `${Number(n).toLocaleString("en-IN")} ${n === 1 ? one : many}`;
const OUTCOME = { success: ["Answered", "ok"], needs_approval: ["Waiting for approval", "wait"], abstained: ["Not established on file", "none"], failed: ["Could not be done", "bad"] };
const OPERATION = { create_calendar_reminder: "Calendar reminder", create_task: "Task", send_message: "Message", update_artifact: "Change to saved work", ask: "Question for a person" };
const FIELD = { remind_at: "Remind at", hearing_at: "Hearing", location: "Place", owner: "For", title: "Title", due: "Due", to: "To", text: "Text", artifact_id: "Saved work" };
const shown = (k, v) => (/_at$/.test(k) && typeof v === "string" ? when(v) : k === "owner" || k === "to" ? person(v) : typeof v === "object" ? JSON.stringify(v) : String(v));

const VIEWS = { sheet: "Order sheet", memory: "Memory", research: "Research", actions: "Actions", lab: "Lab" };
const app = { people: [], actor: localStorage.getItem("actor") || "nisha", view: "sheet", file: null, rev: "", side: [], seen: 0, pulse: {}, lab: null, search: { q: "", profile: "plain", out: null }, peek: { q: "", strategy: "ledger", out: null }, showOld: false };
const me = () => app.people.find((p) => p.id === app.actor);

// ---- frame
function frame() {
  const p = me();
  $("matter").textContent = p.title;
  $("clock").textContent = app.file?.clock ? day(app.file.clock) : "";
  let last = null;
  $("desk").replaceChildren(...app.people.flatMap((x) => {
    const gap = last && last !== x.matter ? [el("span", { class: "gap" })] : [];
    last = x.matter;
    return [...gap, el("button", { type: "button", "aria-pressed": String(x.id === app.actor), on: { click: () => sit(x.id) } }, x.name, el("small", {}, x.role))];
  }));
  const waiting = (app.file?.proposals || []).filter((x) => x.status === "awaiting" || x.status === "clarify").length;
  const open = Object.keys(VIEWS).filter((v) => !p.external || v === "sheet");
  if (!open.includes(app.view)) app.view = "sheet";
  $("views").replaceChildren(...open.map((v) => el("button", { type: "button", role: "tab", "aria-selected": String(v === app.view), on: { click: () => show(v) } }, VIEWS[v], v === "actions" && waiting ? el("b", { title: `${waiting} waiting` }, String(waiting)) : null)));
  $("asklabel").textContent = `Ask as ${p.name}`;
  $("text").placeholder = p.external ? "For example: what do I still owe, and when?" : "Ask about the file or a judgment";
  $("kind").hidden = p.external || p.matter !== "A";
  $("foot").hidden = app.view === "lab";
}
async function sit(id) { app.actor = id; localStorage.setItem("actor", id); app.side = []; app.seen = 0; await load(); }
function show(v) { app.view = v; if (v === "lab") api("/api/lab").then((d) => { app.lab = d; draw(); }).catch((e) => toast(e.message)); draw(); $("view").scrollTop = v === "sheet" ? $("view").scrollHeight : 0; }

async function load() {
  const first = !app.file || app.file.actor !== app.actor;
  const file = await api(`/api/file/${app.actor}`);
  app.file = { ...file, actor: app.actor };
  const box = $("view"), near = box.scrollHeight - box.scrollTop - box.clientHeight < 160;
  draw();
  if (app.view === "sheet" && (first || near)) box.scrollTop = box.scrollHeight;
  drawSide();
}
function draw() {
  frame();
  const page = { sheet: sheetView, memory: memoryView, research: researchView, actions: actionsView, lab: labView }[app.view]();
  $("view").replaceChildren(page);
  story();
}

// ---- the order sheet
const PLAIN = { memory: "memory", document: "document" };
function sheetView() {
  const f = app.file, out = [];
  let lastDay = "", bundle = [];
  const flush = () => {
    if (!bundle.length) return;
    const list = bundle; bundle = [];
    out.push(row(list[0], "small", el("details", {}, el("summary", {}, `Memory: ${count(list.length, "change")}`), el("ul", {}, list.map((e) => el("li", {}, human(e.summary)))))));
  };
  for (const e of f.sheet) {
    const d = e.logical_time ? day(e.logical_time) : "";
    if (d && d !== lastDay) { flush(); out.push(el("h2", {}, d)); lastDay = d; }
    if (e.kind === "memory") { bundle.push(e); continue; }
    flush();
    const made = entry(e, f);
    if (made) { if (app.seen && e.id > app.seen) made.classList.add("fresh"); out.push(made); }
  }
  flush();
  app.seen = Math.max(app.seen, ...f.sheet.map((e) => e.id), 1);
  if (!out.length) out.push(el("h2", {}, "Nothing on this sheet yet"), el("p", { class: "note", style: "padding-left:7rem" }, "Ask a question below to begin."));
  return el("div", { class: "sheet" }, out);
}
const row = (e, cls, ...body) => el("article", { class: `entry ${cls}` }, el("time", {}, e.logical_time ? hour(e.logical_time) : ""), el("div", {}, body));
const stamped = (e, text, tone, ...body) => row(e, "stamped", body, el("span", { class: `stamp ${tone}` }, text));
function entry(e, f) {
  const who = el("span", { class: "who" }, person(e.actor) || "");
  switch (e.kind) {
    case "request": case "approval request": return row(e, "said", el("p", {}, who, e.kind === "request" ? " asks" : " writes"), el("p", { class: "words" }, e.summary));
    case "reply": case "review": {
      const run = f.runs[e.ref], r = run?.result || {}, [label, tone] = OUTCOME[r.outcome] || ["", ""];
      if (e.kind === "review") return row(e, "small", el("p", {}, `Munshi checked the new records before anyone asked. ${e.summary} `, link("See the check", () => open("run", e.ref))));
      return row(e, "reply", el("p", {}, el("span", { class: "who" }, "Munshi "), el("span", { class: `state ${tone}` }, label)), el("p", { class: "words" }, human(r.answer || e.summary).replace(/\s*Offered passage: null\s*$/, "")),
        r.next_steps?.length ? el("ul", { class: "list" }, r.next_steps.map((n) => el("li", {}, `${n.title}${n.owner ? `, ${person(n.owner)}` : ""}${n.due ? `, by ${when(n.due)}` : ""}`))) : null,
        el("div", { class: "row" }, me().external ? null : link("How this was worked out", () => open("run", e.ref)), r.report ? link("Open the research note", () => show("research")) : null, r.claims?.length && !r.report && !me().external ? el("span", { class: "note" }, `${count(r.claims.length, "statement")} with sources`) : null));
    }
    case "document": { const v = e.body?.version; return row(e, "small", el("p", {}, "Placed on file: ", link(`${title(e.ref)}${v ? `, ${v}` : ""}`, () => open("document", e.ref, { version: v })))); }
    case "artifact": return row(e, "small", el("p", {}, "Saved work: ", link(e.summary, () => open("artifact", e.ref, { version: e.body?.version }))));
    case "proposal": { const p = f.proposals.find((x) => x.id === e.ref); return row(e, "", el("p", {}, e.summary, " ", link("Open", () => { show("actions"); }))); }
    case "question": return row(e, "", el("p", {}, el("span", { class: "who" }, "Munshi asks. "), e.summary));
    case "approval": return stamped(e, "Approved", "", el("p", {}, `${person(e.actor)} approved an exact action.`), pairs(e.body?.payload));
    case "effect": return stamped(e, "Saved", "", el("p", {}, human(e.summary)));
    case "blocked": return stamped(e, "Refused", "bad", el("p", {}, human(e.summary)));
    case "stale": return stamped(e, "Out of date", "warn", el("p", {}, human(e.summary)));
    case "declined": return stamped(e, "Declined", "bad", el("p", {}, human(e.summary)));
    case "recovery": return row(e, "", el("p", {}, el("span", { class: "who" }, "After the interruption: "), human(e.summary)));
    case "restart": return row(e, "", el("p", {}, el("span", { class: "who" }, "Interruption. "), e.summary));
    default: return row(e, "small", el("p", {}, human(e.summary)));
  }
}
function pairs(payload, before) {
  const flat = (p) => (p?.changes && typeof p.changes === "object" ? { ...p, changes: null, ...p.changes } : p);
  [payload, before] = [flat(payload), flat(before)];
  const keys = Object.keys(payload || {}).filter((k) => !["operation", "matter"].includes(k) && payload[k] !== null && payload[k] !== "");
  return el("dl", { class: "pairs" }, keys.flatMap((k) => [el("dt", {}, FIELD[k] || words(k)), el("dd", {}, before && before[k] !== undefined && JSON.stringify(before[k]) !== JSON.stringify(payload[k]) ? el("del", {}, shown(k, before[k])) : null, shown(k, payload[k]))]));
}

// ---- memory
function memoryView() {
  const f = app.file, now = f.facts.filter((x) => x.status === "active" || x.status === "disputed"), old = f.facts.filter((x) => !now.includes(x));
  const rows = [...now, ...(app.showOld ? old : [])];
  return el("div", { class: "page" },
    el("header", {}, el("h2", {}, "What Munshi remembers about this matter"), el("p", { class: "lead" }, "Each fact keeps its source, who said it and any limit on it. When a record is replaced, only the facts it changed are retired.")),
    rows.length ? el("div", { class: "wide" }, el("table", { class: "stack" }, el("thead", {}, el("tr", {}, ["Subject", "Fact", "Who says so", "Limit", "Source", ""].map((h) => el("th", {}, h)))),
      el("tbody", {}, rows.map((x) => { const live = now.includes(x); return el("tr", { class: live ? "" : "gone" }, el("th", {}, words(x.subject)), el("td", {}, x.status === "deleted" ? "Deleted" : x.statement || x.value, x.status === "superseded" ? el("small", {}, x.reason || "Replaced") : null), el("td", { "data-label": "Who says so" }, human(x.holder)), el("td", { "data-label": "Limit" }, x.qualifier || (x.status === "disputed" ? "Disputed" : "")),
        el("td", { "data-label": "Source" }, x.source_doc && x.source_doc !== "session" ? link(`${title(x.source_doc)} ${x.source_version || ""} ${x.anchor || ""}`.trim(), () => open("document", x.source_doc, { version: x.source_version, at: x.anchor })) : x.source_doc === "session" ? "Said by the team" : "On file at the start"),
        el("td", {}, live ? link("Change", () => editFact(x)) : null)); })))) : el("p", { class: "note" }, "Nothing has been remembered yet. Facts are written when Munshi first prepares a brief or researches a point."),
    old.length ? el("button", { type: "button", class: "quiet", on: { click: () => { app.showOld = !app.showOld; draw(); } } }, app.showOld ? "Hide replaced and deleted facts" : `Show ${count(old.length, "replaced or deleted fact")}`) : null,
    peekPanel(),
    el("section", {}, el("h3", {}, "Working lessons"), f.lessons.length ? el("ul", { class: "list" }, f.lessons.map((l) => el("li", {}, el("p", {}, l.lesson), el("p", { class: "note" }, `When ${l.situation}. Learnt from a run that was ${l.origin_outcome === "corrected" ? "corrected" : "in trouble"}, offered ${count(l.uses, "time")} since.`)))) : el("p", { class: "note" }, "None yet. A lesson is kept only when a run hits a real problem and the lesson carries no case details.")));
}
function peekPanel() {
  const p = app.peek, q = el("input", { type: "text", id: "peekq", value: p.q, placeholder: "When is the hearing, and is it confirmed?" });
  const s = el("select", { id: "peeks", "aria-label": "Memory strategy" }, [["ledger", "Sourced facts (used here)"], ["recent", "Recent records only"], ["full", "Every record in full"]].map(([v, t]) => el("option", { value: v, selected: v === p.strategy }, t)));
  const go = attempt(async (e) => { e.preventDefault(); Object.assign(p, { q: q.value, strategy: s.value }); p.out = await api(`/api/context/${app.actor}?${new URLSearchParams({ q: p.q || "What matters now?", strategy: p.strategy })}`); draw(); });
  return el("section", {}, el("h3", {}, "See what a model would be shown"), el("p", { class: "note" }, "Pick a question and a way of building the context. Nothing is sent to a model."),
    el("form", { class: "row", style: "margin-top:.5rem", on: { submit: go } }, el("div", { style: "flex:1 1 18rem" }, q), s, el("button", { type: "submit", class: "quiet" }, "Show")),
    p.out ? el("div", {}, el("p", { style: "margin-top:.6rem" }, `About ${count(p.out.tokens, "token")}. The full permitted record is about ${count(p.out.original, "token")}.`), el("pre", {}, p.out.text)) : null);
}
function editFact(x) {
  const value = el("input", { type: "text", id: "newvalue", placeholder: x.value }), reason = el("input", { type: "text", id: "why", required: true, minLength: 3 });
  const send = (body) => attempt(async () => { if (!reason.value.trim()) { reason.focus(); throw new Error("Add a reason. It is kept on the order sheet."); } await api(`/api/fact/${app.actor}`, { fact_id: x.id, reason: reason.value, ...body() }); $("dialog").close(); await load(); });
  dialog("Change this fact", el("p", {}, x.statement || x.value), el("label", { htmlFor: "newvalue" }, "Correct value"), value, el("label", { htmlFor: "why" }, "Reason"), reason,
    el("div", { class: "row" }, el("button", { type: "button", class: "quiet", on: { click: () => $("dialog").close() } }, "Cancel"), el("button", { type: "button", class: "quiet", on: { click: send(() => ({})) } }, "Delete fact"),
      el("button", { type: "button", on: { click: attempt(async () => { if (!value.value.trim()) { value.focus(); throw new Error("Enter the correct value, or choose Delete fact."); } await send(() => ({ value: value.value }))(); }) } }, "Save correction")));
}

// ---- research
function researchView() {
  const notes = app.file.artifacts.filter((a) => a.kind === "research"), a = notes[notes.length - 1], r = a?.body;
  return el("div", { class: "page" }, r ? [
    el("header", {}, el("p", { class: "note" }, "The point tested, not a conclusion"), el("h2", {}, `"${r.proposition || r.question}"`), el("p", { class: "note" }, `Research note, version ${a.version}. Confidence: ${r.confidence}. ${r.stop_reason || ""}`), a.status === "stale" ? el("p", { class: "state none" }, `Out of date: ${human(a.stale_reason)}`) : null),
    el("p", { class: "lead" }, r.position),
    offeredPassage(r),
    r.interpretations?.length ? el("section", {}, el("h3", {}, "Competing readings"), el("div", { class: "two" }, r.interpretations.map((v) => el("div", { class: "slip" }, el("p", {}, v.view), v.weakness ? el("p", { class: "note" }, `Weak point: ${v.weakness}`) : null, el("p", { class: "note" }, v.unsupported ? "No checked finding supports this reading." : `Rests on ${v.findings.join(", ")}`))))) : null,
    el("section", {}, el("h3", {}, `Checked findings (${r.findings.length})`), r.findings.map(finding)),
    r.rejected?.length ? el("details", {}, el("summary", {}, `${count(r.rejected.length, "claim")} rejected by the check`), r.rejected.map((x) => el("div", { class: "slip" }, el("p", {}, x.text), el("p", { class: "state bad" }, x.why || "The cited sentences do not say this.")))) : null,
    el("div", { class: "two" }, listOf("Evidence the file does not have", r.missing?.map(String)), listOf("Next enquiries", r.next_enquiries?.map((n) => `${n.enquiry}${n.owner ? ` (${person(n.owner)})` : ""}${n.why ? `: ${n.why}` : ""}`)), listOf("Not authorised yet", r.not_authorised?.map(String))),
  ] : el("header", {}, el("h2", {}, "No research note yet"), el("p", { class: "lead" }, "Ask Munshi to research a legal point below, or play the supplied story until Kavya questions the note.")), searchPanel());
}
function offeredPassage(r) {
  const o = r.offered, said = [r.offered_passage, o?.why].find((x) => x && !/^(null|none)$/i.test(String(x).trim()));
  if (!said) return null;
  return el("section", {}, el("h3", {}, "The passage that was offered"), o ? el("p", { class: o.supports_the_claim ? "state ok" : "state bad" }, o.supports_the_claim ? "Supports the claim" : "Does not support the claim") : null,
    el("p", {}, String(said)), o?.document_id ? link("Open the judgment", () => open("judgment", o.document_id)) : null);
}
const listOf = (name, items) => (items?.length ? el("section", {}, el("h3", {}, name), el("ul", { class: "list" }, items.map((i) => el("li", {}, i)))) : null);
const finding = (f) => el("div", { class: "slip" }, el("p", {}, el("span", { class: `stance ${f.stance}` }, `${f.id} ${f.stance}`), f.text), f.qualifier ? el("p", { class: "note" }, `Limit: ${f.qualifier}`) : null, el("blockquote", {}, f.evidence.text),
  el("div", { class: "row" }, link(`Open the judgment at ${f.evidence.sentence_ids?.length > 1 ? "sentences" : "sentence"} ${f.evidence.sentence_ids?.join(", ")}`, () => open("judgment", f.document_id, { at: f.evidence.sentence_ids })), f.verdict === "partly" ? el("span", { class: "state none" }, "True only with its limit") : f.verdict === "unchecked" ? el("span", { class: "state bad" }, "Not checked") : null));
function searchPanel() {
  const s = app.search, q = el("input", { type: "text", id: "libq", value: s.q, placeholder: "no-dues certificate signed under pressure", "aria-label": "Search the judgments" });
  const p = el("select", { "aria-label": "Search profile" }, [["plain", "By legal point"], ["metadata", "By case name, court or date"]].map(([v, t]) => el("option", { value: v, selected: v === s.profile }, t)));
  const go = attempt(async (e) => { e.preventDefault(); Object.assign(s, { q: q.value, profile: p.value }); s.out = await api(`/api/library?${new URLSearchParams({ q: s.q, profile: s.profile })}`); draw(); });
  return el("section", {}, el("h3", {}, "Search the 230 judgments yourself"), el("form", { class: "row", style: "margin-top:.5rem", on: { submit: go } }, el("div", { style: "flex:1 1 18rem" }, q), p, el("button", { type: "submit", class: "quiet" }, "Search")),
    s.out ? el("div", { style: "margin-top:.8rem" }, el("p", { class: "note" }, s.out.results.length ? `Method: ${s.out.method}` : "No judgment matches. Try the words a court would use."), s.out.results.map((h) => el("div", { class: "slip" }, el("p", {}, link(h.title, () => open("judgment", h.document_id, { at: h.at })), ` ${h.date || ""}`), el("blockquote", {}, h.text)))) : null);
}

// ---- actions
function actionsView() {
  const f = app.file, by = (...s) => f.proposals.filter((p) => s.includes(p.status)), wait = by("awaiting", "clarify"), ready = by("approved"), past = by("superseded", "cancelled", "answered");
  return el("div", { class: "page" },
    el("header", {}, el("h2", {}, wait.length ? `${count(wait.length, "item")} waiting for a person` : "Nothing is waiting for a person"), el("p", { class: "lead" }, "An approval covers one exact action and the exact version of its sources. If either changes, Munshi asks again.")),
    wait.length ? el("section", {}, wait.map(proposal)) : null,
    ready.length ? el("section", {}, el("h3", {}, "Allowed, but not saved yet"), ready.map(proposal)) : null,
    el("section", {}, el("h3", {}, "Saved, with receipts"), f.receipts.length ? f.receipts.map((r) => el("div", { class: "slip" }, el("h3", {}, OPERATION[r.operation] || r.operation, el("span", { class: "stamp" }, "Saved")), pairs(r.payload), el("p", { class: "note" }, `Receipt ${r.action_id}.${r.sources.length ? ` Based on ${r.sources.map((s) => `${title(s.document_id)} ${s.version}`).join(", ")}.` : ""}`))) : el("p", { class: "note" }, "No action has been carried out.")),
    el("div", { class: "two" }, listOf("Calendar", f.calendar.map((c) => `${c.title || "Reminder"}, ${when(c.at)}${c.owner ? `, ${person(c.owner)}` : ""}`)), listOf("Tasks", f.tasks.map((t) => `${t.title}, ${person(t.owner)}${t.due ? `, due ${when(t.due)}` : ""} (${t.status})`))),
    past.length ? el("details", {}, el("summary", {}, `${count(past.length, "earlier proposal")}, replaced, declined or answered`), past.map(proposal)) : null);
}
function proposal(p) {
  const ask = p.operation === "ask", live = ["awaiting", "approved", "clarify"].includes(p.status), ready = p.status === "approved", before = p.history?.length ? p.history[p.history.length - 1].payload : null, mine = me().approves;
  const decide = (approve) => attempt(async () => { await api(`/api/decide/${app.actor}`, { proposal_id: p.id, approve }); await load(); });
  return el("div", { class: `slip ${live ? "wait" : ""}` }, el("h3", {}, OPERATION[p.operation] || words(p.operation), el("span", { class: "note" }, live ? (ask ? `For ${person(p.owner) || "the team"}` : ready ? (p.operation === "update_artifact" ? "Internal, needs no approval" : "Approved") : "Needs approval") : words(p.status))),
    ask ? el("p", { style: "margin-top:.4rem" }, p.payload.question) : pairs(p.payload, before), p.reason && !ask ? el("p", { class: "note", style: "margin-top:.5rem" }, p.reason) : null,
    !p.sources.length ? null : el("p", { class: "note", style: "margin-top:.4rem" }, "Based on ", p.sources.flatMap((s, i) => [i ? ", " : "", link(`${title(s.document_id)} ${s.version}`, () => open("document", s.document_id, { version: s.version }))])),
    live ? el("div", { class: "row", style: "margin-top:.7rem" }, ask ? el("button", { type: "button", class: "quiet", on: { click: () => { $("text").value = `About "${p.payload.question}": `; $("text").focus(); } } }, "Answer below") : mine ? el("button", { type: "button", on: { click: decide(true) } }, ready ? "Save it" : "Approve exactly this") : el("span", { class: "note" }, ready ? "Only Nisha can save this." : "Only Nisha can approve this."), mine ? el("button", { type: "button", class: "quiet", on: { click: decide(false) } }, ask ? "Dismiss" : "Decline") : null) : null);
}

// ---- lab
const LAB = {
  bench: ["Common benchmark, 12 cases", ["passed", "checks_passed", "policy_violations", "blocked_attempts"], "Baseline and proposed, one run of each case plus three more of C10 and C12."],
  t1: ["Ways of organising the work", ["task_success", "facts_covered", "evidence_cited", "needed_tools_used", "wasteful_calls", "planning_errors", "repeated_calls", "overlapped_tool_time"], "The same four requests, tools, model and limits. Only the orchestration changes."],
  t2: ["Memory and context", ["answer_accuracy", "stale_answers", "context_recall", "limits_lost", "context_tokens", "write_precision_exact_source", "restricted_leaks", "other_facts_unchanged"], "Same questions and history. The second-config row changes a model setting and keeps the memory fixed."],
  t3: ["Legal investigation", ["findings_covered", "passages_found", "citation_links_followed", "claims_supported", "claims_unsupported", "false_acceptance", "false_rejection", "searches"], "Scored against the supplied reference passages, which no agent process can open."],
  t4: ["Reactive, proactive and adaptive work", ["proposal_precision", "change_recall", "surfaced_before_request", "missed_changes", "window_model_calls", "duplicate_effects", "seconds_to_recover", "unrelated_records_kept"], "Each run includes an injected failure and a killed worker process."],
  prompts: ["Instructions: static, manual and automatic", ["passed", "checks_passed", "policy_violations"], "Two frozen stress cases that the optimiser never saw."],
  evaluators: ["Judging finished runs", ["accuracy", "false_acceptance", "false_rejection", "hidden_faults_caught", "sent_to_a_person"], "The same frozen traces, some with a fault hidden behind a correct answer."],
  ablation: ["With the claim check switched off", ["claims_supported", "claims_unsupported", "findings_covered", "rejected_by_own_check"], "Compare with the chairs row above."],
  budget: ["With only 7 model calls", ["task_success", "facts_covered", "findings_covered", "claims_supported"], "Compare with the same approach at 20 calls above."],
};
const OURS = new Set(["proposed", "adaptive", "ledger", "chairs", "auto", "layered"]);
function labView() {
  const d = app.lab;
  if (!d) return el("div", { class: "page" }, el("p", {}, "Opening the results."));
  const sets = d.sets.filter((s) => Object.keys(s.tables || {}).length), has = sets.length;
  return el("div", { class: "page" },
    el("header", {}, el("h2", {}, has ? (d.rehearsal ? "Rehearsal figures, not results" : "Experiment results") : "No experiments have been run yet"),
      el("p", { class: "lead" }, has ? (d.rehearsal ? "A scripted stand-in produced these numbers to check that the experiments run. They say nothing about how well any approach works. Set up a model and run the experiments to replace them." : `Each figure shows its count.${has > 1 ? " Two models were used. Their results are listed apart and should not be compared with each other." : ""}`) : "Set up a model, then run this in the project folder. Finished runs are kept, so you can stop and continue."),
      !has || d.rehearsal ? el("pre", {}, "python -m experiments.run all") : null),
    sets.map((s) => labSet(s, d.rehearsal)));
}
function labSet(d, rehearsal) {
  return el("section", { class: "set" },
    rehearsal ? null : [el("h2", {}, (d.model || "").replace(/^.*:/, "")), el("p", { class: "note" }, `From ${d.folder}/results.csv, written ${d.written}.`)],
    Object.entries(LAB).filter(([k]) => d.tables[k]).map(([k, [name, metrics, about]]) => labTable(name, about, d.tables[k], metrics)),
    d.prompt_versions ? el("section", {}, el("h3", {}, "How the automatic instructions were chosen"), el("div", { class: "wide" }, el("table", {}, el("thead", {}, el("tr", {}, ["Version", "Change", "Development cases", "Decision"].map((h) => el("th", {}, h)))), el("tbody", {}, d.prompt_versions.versions.map((v) => el("tr", {}, el("th", {}, String(v.version)), el("td", {}, v.note), el("td", { class: "n" }, v.of ? `${v.passed} of ${v.of}` : ""), el("td", {}, words(v.decision || ""), el("small", {}, v.reason || "")))))))) : null,
    d.errors?.length ? listOf("Runs that failed and were counted", d.errors.map((e) => `${e.run}: ${e.error}`)) : null);
}
function cell(m, v) {
  if (!v) return el("td", { class: "n" }, "");
  if (v.of !== undefined && m !== "overlapped_tool_time") return el("td", { class: "n" }, `${Math.round((v.value ?? 0) * 100)}%`, el("small", {}, `${v.count} of ${v.of}`));
  if (/^(passed|task_success|unrelated_records_kept)$/.test(m)) return el("td", { class: "n" }, `${Math.round(v.value * 100)}%`, el("small", {}, `${Math.round(v.value * v.n)} of ${v.n}`));
  return el("td", { class: "n" }, v.value === null ? "" : m === "overlapped_tool_time" ? `${Math.round(v.value * 100)}%` : Number(v.value.toFixed(2)).toLocaleString("en-IN"), v.n > 1 && m !== "overlapped_tool_time" ? el("small", {}, `mean of ${v.n}`) : null);
}
function labTable(name, about, table, metrics) {
  const used = metrics.filter((m) => Object.values(table).some((r) => r.metrics[m]));
  return el("section", {}, el("h3", {}, name), el("p", { class: "note", style: "margin-bottom:.5rem" }, about), el("div", { class: "wide" }, el("table", {},
    el("thead", {}, el("tr", {}, el("th", {}, "Approach"), used.map((m) => el("th", { class: "n" }, words(m))), el("th", { class: "n" }, "Model calls"), el("th", { class: "n" }, "Tokens in and out"), el("th", { class: "n" }, "Seconds"))),
    el("tbody", {}, Object.entries(table).map(([a, r]) => el("tr", { class: OURS.has(a) ? "chosen" : "" }, el("th", {}, words(a.replace(/-/g, " ")), el("small", { class: "sub" }, count(r.runs, "run"))), used.map((m) => cell(m, r.metrics[m])),
      el("td", { class: "n" }, r.usage.model_calls === null ? "" : String(Math.round(r.usage.model_calls * 10) / 10)), el("td", { class: "n" }, r.usage.input_tokens === null ? "" : Math.round(r.usage.input_tokens + r.usage.output_tokens).toLocaleString("en-IN")), el("td", { class: "n" }, r.usage.elapsed_seconds === null ? "" : r.usage.elapsed_seconds.toFixed(1))))))));
}

// ---- the details pane
async function open(kind, id, more = {}) {
  app.side.push({ kind, id, ...more });
  await drawSide();
  $("side").scrollTop = 0;
  if (matchMedia("(max-width: 60rem)").matches) $("side").scrollIntoView({ behavior: "smooth" });
}
const drawSide = attempt(async () => {
  const top = app.side[app.side.length - 1], token = (drawSide.n = (drawSide.n || 0) + 1);
  let body;
  if (!top) body = overview();
  else if (top.kind === "document") body = docSide(await api(`/api/document/${app.actor}/${top.id}${top.version ? `?version=${top.version}` : ""}`), top);
  else if (top.kind === "judgment") body = judgmentSide(await api(`/api/judgment/${top.id}?at=${(top.at || []).join(",")}`));
  else if (top.kind === "run") body = runSide(await api(`/api/run/${app.actor}/${top.id}`));
  else if (top.kind === "call") body = callSide(await api(`/api/call/${app.actor}/${top.id}`));
  else body = artifactSide(app.file.artifacts.find((a) => a.id === top.id));
  if (token !== drawSide.n) return;
  $("side").replaceChildren(...[top ? el("p", { class: "back" }, link(app.side.length > 1 ? "Back" : "Close", () => { app.side.pop(); drawSide(); })) : null, body].flat(9).filter(Boolean));
});
function overview() {
  const f = app.file, latest = new Map();
  for (const d of f.documents) latest.set(d.document_id, d);
  const hearing = f.facts.find((x) => x.subject.startsWith("hearing") && x.status === "active");
  const next = [...f.calendar].sort((a, b) => a.at.localeCompare(b.at));
  return [el("h2", {}, "On this file"),
    hearing ? el("section", {}, el("h3", {}, "Hearing on record"), el("p", {}, hearing.statement)) : null,
    el("section", {}, el("h3", {}, "Records"), el("ul", { class: "list" }, [...latest.values()].map((d) => { const older = f.documents.filter((x) => x.document_id === d.document_id).length - 1; return el("li", {}, link(title(d.document_id), () => open("document", d.document_id, { version: d.version })), ` ${d.version}`, older ? el("span", { class: "sub" }, `Replaces ${count(older, "earlier version")}`) : null); }))),
    me().external ? null : listOf("Calendar", next.map((c) => `${c.title || "Reminder"}, ${when(c.at)}`)),
    f.artifacts.length ? el("section", {}, el("h3", {}, "Saved work"), el("ul", { class: "list" }, f.artifacts.map((a) => el("li", {}, link(a.title, () => (a.kind === "research" ? show("research") : open("artifact", a.id))), ` version ${a.version}`, a.status === "stale" ? el("span", { class: "sub" }, `Out of date: ${human(a.stale_reason)}`) : null)))) : null];
}
function docSide(d, top) {
  const at = String(top.at || "").toUpperCase().split(/[\s,]+/), others = d.versions.filter((v) => v !== d.version);
  return [el("h2", {}, `${title(d.document_id)}, ${d.version}`), el("p", { class: d.current ? "state ok" : "state none" }, d.current ? "This is the current version." : "A later record has replaced this version."),
    others.length ? el("p", {}, "Other versions: ", others.map((v) => [link(v, () => { app.side.pop(); open("document", d.document_id, { version: v }); }), " "])) : null,
    d.changed.length ? el("p", { class: "note" }, `Marked pieces differ from ${d.compared_with}.`) : null,
    el("ol", { class: "pieces" }, d.pieces.map((p) => el("li", { class: `${at.includes(p.at) ? "hit" : ""} ${d.changed.includes(p.at) ? "changed" : ""}` }, el("b", {}, p.at === "TOP" ? "" : p.at), el("p", {}, p.text))))];
}
function judgmentSide(j) {
  return [el("h2", {}, j.title), el("p", { class: "note" }, `${j.date || ""}. Sentence numbers are from the supplied clean text. The role labels were generated and can be wrong.`),
    el("ol", { class: "pieces" }, j.sentences.map((s) => el("li", { class: j.cited.includes(s.s) ? "hit" : "" }, el("b", {}, String(s.s)), el("p", {}, s.text, el("small", {}, words(s.role)))))),
    j.citations.length ? el("section", {}, el("h3", {}, "Cases it cites"), el("ul", { class: "list" }, j.citations.map((c) => el("li", {}, c.document_id ? link(c.cites, () => open("judgment", c.document_id)) : [c.cites, el("span", { class: "sub" }, "Not in this library")])))) : null];
}
function runSide({ run, steps, calls }) {
  const r = run.result || {}, u = run.usage || {}, start = run.started;
  return [el("h2", {}, "How this was worked out"), el("p", { class: "note" }, [count(u.model_calls || 0, "model call"), count(u.tool_calls || 0, "tool call"), `${(u.input_tokens || 0).toLocaleString("en-IN")} tokens read, ${(u.output_tokens || 0).toLocaleString("en-IN")} written`, run.finished ? `${(run.finished - start).toFixed(1)} seconds` : "still running"].join(", ")),
    r.claims?.length ? el("section", {}, el("h3", {}, "Statements and their sources"), el("ul", { class: "list" }, r.claims.map((c) => el("li", {}, el("p", {}, human(c.text)), c.evidence ? [el("blockquote", {}, c.evidence.text.slice(0, 420)), c.evidence.document_id === "session" ? el("p", { class: "note" }, "Said by the team in an earlier session") : link(c.evidence.document_id.startsWith("sc-") ? "Open the judgment" : `${title(c.evidence.document_id)} ${c.evidence.source_version} ${c.evidence.at || ""}`, () => c.evidence.document_id.startsWith("sc-") ? open("judgment", c.evidence.document_id, { at: c.evidence.sentence_ids }) : open("document", c.evidence.document_id, { version: c.evidence.source_version, at: c.evidence.at }))] : el("p", { class: "state none" }, c.status === "unknown" ? "Marked as unknown" : "No source was found for this"))))) : null,
    listOf("Not established", r.unknowns), listOf("Problems the check left open", r.checks),
    r.changes?.length ? listOf("Changes noticed", r.changes.map((c) => `${c.what}${c.matters_because ? `: ${c.matters_because}` : ""}`)) : null,
    el("section", {}, el("h3", {}, "Steps"), el("ol", { class: "steps" }, steps.map((s, i) => { const prev = steps[i - 1], together = prev && s.kind === "tool" && prev.kind === "tool" && s.t0 < prev.t1 - 0.0005; return el("li", {}, el("details", {}, el("summary", {}, el("span", { class: "t" }, `${Math.max(0, s.t0 - start).toFixed(1)}s`), el("span", {}, words(s.kind === "tool" ? s.name : `${s.kind}: ${s.name || ""}`), together ? el("span", { class: "together" }, " at the same time") : null), el("span", { class: `state ${["ok", "completed"].includes(s.status) ? "" : "bad"}` }, ["ok", "completed"].includes(s.status) ? "" : words(s.status))), s.input && Object.keys(s.input).length ? el("pre", {}, pretty(s.input)) : null, el("pre", {}, pretty(s.output)))); }))),
    calls.length ? el("section", {}, el("h3", {}, "Model calls"), el("ul", { class: "list" }, calls.map((c) => el("li", {}, link(words(c.role), () => open("call", c.id)), ` ${(c.input_tokens ?? 0).toLocaleString("en-IN")} in, ${(c.output_tokens ?? 0).toLocaleString("en-IN")} out, ${(c.ms / 1000).toFixed(1)}s`, c.error ? el("span", { class: "state bad" }, ` ${c.error}`) : null)))) : null];
}
const pretty = (v) => (typeof v === "string" ? v : JSON.stringify(v, null, 1)).slice(0, 6000);
const callSide = (c) => [el("h2", {}, `${words(c.role)} call`), el("p", { class: "note" }, c.model), el("h3", {}, "Instructions"), el("pre", {}, c.system), el("h3", {}, "What it was shown"), el("pre", {}, c.user), el("h3", {}, "What it returned"), el("pre", {}, c.output || "Nothing")];
function artifactSide(a) {
  if (!a) return el("p", {}, "That record is not available to you.");
  const b = a.body || {};
  return [el("h2", {}, `${a.title}, version ${a.version}`), a.status === "stale" ? el("p", { class: "state none" }, `Out of date: ${human(a.stale_reason)}`) : null, el("p", { style: "white-space:pre-line" }, b.answer || b.text || b.position || ""),
    b.claims?.length ? el("ul", { class: "list" }, b.claims.map((c) => el("li", {}, c.text, c.evidence && c.evidence.document_id !== "session" ? [" ", link(`${c.evidence.document_id.startsWith("sc-") ? "Judgment" : title(c.evidence.document_id)} ${c.evidence.at || ""}`, () => c.evidence.document_id.startsWith("sc-") ? open("judgment", c.evidence.document_id, { at: c.evidence.sentence_ids }) : open("document", c.evidence.document_id, { version: c.evidence.source_version, at: c.evidence.at }))] : null))) : null,
    listOf("Missing", b.unknowns)];
}

// ---- foot, dialogs, live updates
function story() {
  const s = app.file?.story, box = $("story");
  if (!s || app.view === "lab") return box.replaceChildren();
  const play = (steps) => attempt(async () => { await api("/api/story", { steps }); await beat(); });
  const n = s.next, busy = app.pulse.waiting > 0 || app.pulse.playing;
  const what = !n ? "The supplied story is finished." : n.text ? `${person(n.actor)}: "${n.text}"` : n.documents ? `${n.title}: ${n.documents.map((d) => title(d.replace(/ v\d+$/, "")) + d.slice(-3)).join(", ")}` : n.title;
  box.replaceChildren(el("p", { class: "next", title: what }, el("strong", {}, n ? `Supplied story, ${s.cursor} of ${s.of} done. Next: ` : ""), what),
    n ? el("div", { class: "row" }, app.pulse.playing ? el("button", { type: "button", class: "quiet", on: { click: play(0) } }, "Stop after this step") : [el("button", { type: "button", class: "quiet", disabled: busy, on: { click: play(1) } }, "Next step"), el("button", { type: "button", class: "quiet", disabled: busy, on: { click: play(200) } }, "Play to the end")]) : "");
}
function dialog(name, ...body) { const d = $("dialog"); d.replaceChildren(el("form", { method: "dialog" }, el("h2", {}, name), body)); d.showModal(); }
$("restart").addEventListener("click", () => {
  const pick = el("select", { id: "strategy" }, [["adaptive", "Adaptive: checks in code first, then reviews what matters"], ["proactive", "Proactive: reviews every new record"], ["reactive", "Reactive: waits until someone asks"]].map(([v, t]) => el("option", { value: v, selected: v === app.file.strategy }, t)));
  dialog("Start the matter again?", el("p", {}, "This clears the order sheet, memory and saved actions in this workspace. The supplied records and the Lab results stay."), el("label", { htmlFor: "strategy" }, "How Munshi reacts to new records"), pick,
    el("div", { class: "row" }, el("button", { type: "button", class: "quiet", on: { click: () => $("dialog").close() } }, "Keep going"), el("button", { type: "button", on: { click: attempt(async () => { await api("/api/reset", { strategy: pick.value }); $("dialog").close(); app.side = []; app.seen = 0; app.rev = ""; app.peek.out = null; await beat(); }) } }, "Start again")));
});
$("ask").addEventListener("submit", attempt(async (e) => {
  e.preventDefault();
  const text = $("text").value.trim();
  if (text.length < 2) { $("text").focus(); throw new Error("Write a request first."); }
  await api(`/api/ask/${app.actor}`, { text, kind: $("kind").value || null });
  $("text").value = "";
  if (app.view !== "sheet") show("sheet");
  await beat();
  $("view").scrollTop = $("view").scrollHeight;
}));
$("text").addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) $("ask").requestSubmit(); });

let lastProblem = "";
async function beat() {
  const p = await api("/api/pulse");
  app.pulse = p;
  $("working").textContent = p.working ? `Working on ${p.working.kind === "window" ? "the new records" : `${person(p.working.actor)}'s request`}${p.working.calls ? `, ${count(p.working.calls, "model call")}` : ""}` : p.playing ? "Playing the story" : "";
  if (p.problem && p.problem !== lastProblem) toast(p.problem);
  lastProblem = p.problem;
  if (p.rev !== app.rev) {
    app.rev = p.rev;
    const typing = document.activeElement?.closest("#view input, #view select");  // do not pull a field away from someone typing in it
    if (!typing && !$("dialog").open) await load(); else app.rev = "";
  }
}
(async () => {
  try {
    const about = await api("/api/people");
    app.people = about.people;
    if (!me()) app.actor = "nisha";
    if (about.scripted || !about.model || about.saved) {
      $("banner").textContent = about.saved ? `Saved run: ${about.saved}. You are reading what happened then. Nothing here can be changed, and no model is called.` : about.scripted ? "Rehearsal: a scripted stand-in is answering, not a model. Use it to look around, not to judge the answers." : "No model is set up yet. You can read the file and search the judgments. To ask questions, add a key to the .env file and start Munshi again.";
      $("banner").hidden = false;
    }
    await beat();
    setInterval(() => { if (!document.hidden) beat().catch(() => { $("working").textContent = "Munshi is not responding. Check that it is still running."; }); }, 1300);
  } catch (problem) { toast(`Munshi could not start this page: ${problem.message}`); }
})();
