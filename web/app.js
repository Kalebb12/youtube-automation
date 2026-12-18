// Pipeline Studio - the local control panel served by web.py. Plain JS, no build step.
"use strict";

// ---------- helpers ----------
const $ = (s, el = document) => el.querySelector(s);
function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "class") el.className = v;
    else if (k === "style" && typeof v === "object") Object.assign(el.style, v);
    else if (k in el && k !== "list") el[k] = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat(Infinity)) if (kid != null && kid !== false) el.append(kid.nodeType ? kid : String(kid));
  return el;
}
async function api(path, opts = {}) {
  const r = await fetch(path, { method: opts.method || "GET", headers: { "Content-Type": "application/json" },
    body: opts.body ? JSON.stringify(opts.body) : undefined });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || r.statusText);
  return data;
}
function toast(msg, bad) {
  const t = $("#toast"); t.textContent = msg; t.className = "show" + (bad ? " bad" : "");
  clearTimeout(toast.t); toast.t = setTimeout(() => (t.className = ""), bad ? 6000 : 2500);
}
const fail = e => toast(e.message || String(e), true);
const mount = (el, ...kids) => el.replaceChildren(...kids.flat(Infinity).filter(k => k != null && k !== false));
const badge = st => h("span", { class: "badge " + st }, st);
function lightbox(src) {
  const lb = h("div", { class: "lightbox", onclick: () => lb.remove() }, h("img", { src }));
  document.body.append(lb);
}
// Delete = move to .trash/ on the server (restorable by moving the files back).
async function del(sid, what, extra, question) {
  if (!confirm(question + "\n\nThe files go to the .trash/ folder for 7 days (move them back to restore), then they are erased.")) return false;
  try {
    const r = await api(`/api/story/${sid}/delete`, { method: "POST", body: { what, ...extra } });
    toast(r.moved ? `Deleted - moved to ${r.trash}` : "Nothing to delete");
    return true;
  } catch (e) { fail(e); return false; }
}
function field(label, input) { return h("div", {}, h("label", {}, label), input); }
const ago = t => { const s = Math.round(Date.now() / 1000 - t);
  return s < 60 ? `${s}s ago` : s < 3600 ? `${Math.round(s / 60)} min ago` : `${Math.round(s / 3600)} h ago`; };

let OVERVIEW = null;
async function overview(force) {
  if (!OVERVIEW || force) OVERVIEW = await api("/api/overview");
  return OVERVIEW;
}
function channelSelect(value, onchange) {
  return h("select", { onchange }, OVERVIEW.channels.map(c =>
    h("option", { value: c.name, selected: c.name === value }, c.display_name)));
}

// Style picker: a channel's presets with sample pictures; onpick(preset or null for the channel default)
function stylePicker(styles, currentId, onpick, { defaultLabel } = {}) {
  const presets = styles?.presets || [];
  if (!presets.length) return null;
  const byId = id => presets.find(p => p.id === id);
  const img = h("img", { class: "style-sample", onclick: e => e.target.src && lightbox(e.target.src) });
  const note = h("div", { class: "small muted" });
  const show = id => { const p = byId(id) || byId(styles.default);
    img.src = p?.sample || ""; img.hidden = !p?.sample; note.textContent = p?.note || ""; };
  const sel = h("select", { onchange: e => { show(e.target.value); onpick(e.target.value ? byId(e.target.value) : null); } },
    defaultLabel ? h("option", { value: "", selected: !currentId }, defaultLabel) : null,
    currentId === "custom" ? h("option", { value: "custom", selected: true, disabled: true }, "Custom (edited by hand)") : null,
    presets.map(p => h("option", { value: p.id, selected: p.id === currentId }, p.name)));
  show(currentId);
  return h("div", { class: "style-pick" }, img, h("div", {}, sel, note));
}

// ---------- jobs: run, dock, polling ----------
let dockJob = null, dockLen = 0, dockTimer = null;
const jobWaiters = {};
async function run(action, params = {}, { quiet, onDone } = {}) {
  try {
    const job = await api("/api/run", { method: "POST", body: { action, ...params } });
    if (onDone) jobWaiters[job.id] = onDone;
    if (!quiet) openDock(job.id);
    watchJobs();
    return job;
  } catch (e) { fail(e); }
}
function openDock(id) {
  dockJob = id; dockLen = 0; $("#dock-log").textContent = ""; $("#dock").hidden = false;
  clearTimeout(dockTimer); pollDock();
}
async function pollDock() {
  if (!dockJob) return;
  try {
    const j = await api(`/api/jobs/${dockJob}?since=${dockLen}`);
    const log = $("#dock-log"), atEnd = log.scrollTop + log.clientHeight >= log.scrollHeight - 20;
    log.textContent += j.out; dockLen = j.len;
    if (atEnd) log.scrollTop = log.scrollHeight;
    $("#dock-title").textContent = `${j.label} - ${j.running ? "running…" : j.code === 0 ? "done" : "failed (exit " + j.code + ")"}`;
    $("#dock-stop").hidden = !j.running;
    const a = ACTIVITY.find(x => x.source === "panel" && x.id === dockJob);
    mount($("#dock-progress"), a ? [progressBar(a.running ? a.frac : 1), h("div", { class: "small" }, a.phase || "")] : []);
    if (j.running) dockTimer = setTimeout(pollDock, 1000);
  } catch (e) { /* server restarted */ }
}
$("#dock-close").onclick = () => { $("#dock").hidden = true; dockJob = null; };
$("#dock-stop").onclick = () => dockJob && api(`/api/jobs/${dockJob}/stop`, { method: "POST" }).catch(fail);

// ---------- activity: everything running, with progress ----------
let watching = false, ACTIVITY = [];
const fmtTime = s => s == null ? "" : s < 60 ? `${Math.round(s)}s` : s < 3600 ? `${Math.floor(s / 60)}m ${String(Math.round(s % 60)).padStart(2, "0")}s`
  : `${Math.floor(s / 3600)}h ${Math.round((s % 3600) / 60)}m`;
function progressBar(frac) {
  return h("div", { class: "pbar" + (frac == null ? " indet" : "") },
    h("i", { style: frac == null ? {} : { width: `${Math.max(2, Math.round(frac * 100))}%` } }));
}
function activityItem(a, { compact } = {}) {
  const pct = a.frac == null ? "" : `${Math.round(a.frac * 100)}%`;
  const state = !a.running ? (a.code === 0 ? "done" : "failed") : a.source === "outside" ? "started outside the panel" : "";
  return h("div", { class: "act" + (a.running ? "" : a.code === 0 ? " ok" : " bad") },
    h("div", { class: "act-top" },
      h("span", { class: "act-label" }, a.label,
        a.story && !compact ? h("a", { href: `#/s/${a.story}`, class: "small", style: { marginLeft: "8px" } }, a.story) : null),
      h("span", { class: "act-pct" }, pct)),
    progressBar(a.running ? a.frac : a.code === 0 ? 1 : a.frac),
    h("div", { class: "act-bottom" },
      h("span", {}, a.phase || ""),
      h("span", { class: "act-time" }, [state, `${fmtTime(a.elapsed)} elapsed`, a.eta != null ? `~${fmtTime(a.eta)} left` : null]
        .filter(Boolean).join(" · "),
        a.source === "panel" ? h("button", { class: "ghost small", onclick: () => openDock(a.id) }, "Log") : null,
        a.source === "panel" && a.running ? h("button", { class: "ghost small", onclick: () =>
          confirm(`Stop "${a.label}"?`) && api(`/api/jobs/${a.id}/stop`, { method: "POST" }).catch(fail) }, "Stop") : null)));
}
function drawActivity() {
  const box = $("#activity");
  mount(box, ACTIVITY.map(a => activityItem(a)));
  box.hidden = !ACTIVITY.length;
  $("#jobcount").textContent = ACTIVITY.filter(a => a.running).length || "";
  for (const el of document.querySelectorAll("[data-story-activity]")) {
    const mine = ACTIVITY.filter(a => a.story === el.dataset.storyActivity);
    mount(el, mine.map(a => activityItem(a, { compact: true })));
  }
  for (const el of document.querySelectorAll("[data-busy]"))           // one heavy job per story at a time
    el.disabled = el.dataset.wasDisabled === "1" || ACTIVITY.some(a => a.running && a.story === el.dataset.busy);
}
async function watchJobs() {
  if (watching) return; watching = true;
  const seen = {};
  const tick = async () => {
    try { ACTIVITY = await api("/api/activity"); } catch (e) { ACTIVITY = []; }
    drawActivity();
    for (const a of ACTIVITY) {
      if (a.source === "panel" && !a.running && seen[a.id] === true) {          // just finished
        toast(`${a.label}: ${a.code === 0 ? "done" : "failed"}`, a.code !== 0);
        if (jobWaiters[a.id]) { const j = await api(`/api/jobs/${a.id}`).catch(() => null); jobWaiters[a.id](j || a); delete jobWaiters[a.id]; }
        else if (current.refresh) current.refresh();
      }
      seen[a.id] = a.running;
    }
    if (location.hash.startsWith("#/jobs") && current.refresh) current.refresh();
    setTimeout(tick, ACTIVITY.some(a => a.running) ? 1500 : 5000);
  };
  tick();
}

// ---------- router ----------
const current = { refresh: null };
const routes = [
  [/^#?\/?$/, viewStories], [/^#\/s\/([a-z0-9_-]+)$/, viewStory], [/^#\/new$/, viewNew],
  [/^#\/refs$/, viewRefs], [/^#\/ideas$/, viewIdeas], [/^#\/library$/, viewLibrary],
  [/^#\/channels$/, viewChannels], [/^#\/jobs$/, viewJobs],
];
async function route() {
  const hash = location.hash || "#/";
  if (current.leave && !current.leave()) return;
  current.refresh = null; current.leave = null;
  for (const a of document.querySelectorAll("nav a"))
    a.classList.toggle("on", hash === a.getAttribute("href") || (hash.startsWith("#/s/") && a.getAttribute("href") === "#/"));
  const view = $("#view");
  for (const [re, fn] of routes) {
    const m = hash.match(re);
    if (m) {
      try { await overview(); await fn(view, ...m.slice(1)); drawActivity(); }
      catch (e) { mount(view, h("div", { class: "problems" }, e.message)); }
      window.scrollTo(0, 0); return;
    }
  }
  mount(view, h("p", {}, "Not found."));
}
window.addEventListener("hashchange", route);

// ---------- Stories ----------
async function viewStories(view) {
  const ov = await overview(true);
  const state = JSON.parse(localStorage.getItem("ps.filters") || "{}");
  const ch = h("select", {}, h("option", { value: "" }, "All channels"),
    ov.channels.map(c => h("option", { value: c.name, selected: state.ch === c.name }, c.display_name)));
  const st = h("select", {}, ["", "draft", "approved"].map(s =>
    h("option", { value: s, selected: state.st === s }, s || "Any status")));
  const q = h("input", { placeholder: "Search title or id", value: state.q || "", style: { width: "220px" } });
  const sort = h("select", {}, [["mtime", "Recently edited"], ["title", "Title"]].map(([v, t]) =>
    h("option", { value: v, selected: state.sort === v }, t)));
  const grid = h("div", { class: "cards" });
  const draw = () => {
    try { localStorage.setItem("ps.filters", JSON.stringify({ ch: ch.value, st: st.value, q: q.value, sort: sort.value })); } catch (e) { }
    const term = q.value.toLowerCase();
    let list = ov.stories.filter(s => (!ch.value || s.channel === ch.value) && (!st.value || s.status === st.value)
      && (!term || (s.title + " " + s.story).toLowerCase().includes(term)));
    list.sort((a, b) => sort.value === "title" ? a.title.localeCompare(b.title) : b.mtime - a.mtime);
    grid.replaceChildren(...list.map(s => h("a", { class: "card", href: `#/s/${s.story}` },
      h("div", { class: "thumb", style: s.thumb ? { backgroundImage: `url("${s.thumb}")` } : {} }, s.thumb ? "" : "no images yet"),
      h("div", { class: "body" },
        h("div", { class: "t" }, s.title || s.story),
        h("div", { class: "row small muted" }, badge(s.status || "?"), s.video && h("span", {}, "🎬 video"), s.engine && h("span", {}, "engine")),
        h("div", { class: "small muted" }, `${s.scenes} scenes · ${s.words} words · ${s.rendered}/${s.scenes} images`),
        h("div", { class: "bar" }, h("i", { style: { width: `${s.scenes ? 100 * s.rendered / s.scenes : 0}%` } }))),
      h("button", { class: "small danger card-del", title: "Delete this story, its images, narration and video",
        onclick: async e => { e.preventDefault(); e.stopPropagation();
          if (await del(s.story, "story", {}, `Delete "${s.title || s.story}" with all its images, narration and video?`)) viewStories(view); } }, "Delete"))));
    if (!list.length) grid.append(h("p", { class: "muted" }, "No stories match."));
  };
  [ch, st, sort].forEach(e => (e.onchange = draw)); q.oninput = draw;
  mount(view, 
    h("div", { class: "spread" }, h("h1", {}, "Stories"), h("a", { href: "#/new" }, h("button", { class: "primary" }, "+ New story"))),
    h("div", { class: "filters" }, ch, st, q, sort), grid);
  draw();
  current.refresh = () => viewStories(view);
}

// ---------- One story ----------
async function viewStory(view, sid) {
  let d = await api(`/api/story/${sid}`);
  let story = d.story, dirty = false;
  const ov = OVERVIEW;
  const channel = ov.channels.find(c => c.name === story.channel) || { playlists: [] };
  const wide = story.format === "long";
  const savebar = h("div", { class: "savebar" }, h("span", {}, "Unsaved changes"),
    h("span", { class: "row" }, h("button", { onclick: () => viewStory(view, sid) }, "Discard"),
      h("button", { class: "primary", onclick: save }, "Save")));
  const markDirty = el => { dirty = true; savebar.classList.add("show"); if (el) el.classList.add("dirty"); };
  current.leave = () => !dirty || confirm("You have unsaved changes. Leave anyway?");

  async function save() {
    try {
      const r = await api(`/api/story/${sid}`, { method: "PUT", body: { story, mtime: d.mtime } });
      dirty = false; toast(r.problems.length ? `Saved - ${r.problems.length} problem(s)` : "Saved", r.problems.length > 0);
      viewStory(view, sid);
    } catch (e) { fail(e); }
  }
  const guard = fn => () => (dirty ? toast("Save your edits first", true) : fn());
  const act = (action, extra = {}) => run(action, { story: sid, ...extra }, { quiet: true });
  const busy = btn => { btn.dataset.busy = sid; btn.dataset.wasDisabled = btn.disabled ? "1" : "0"; return btn; };
  const audioDone = story.scenes.filter(s => d.assets[s.id].audio).length;
  const imgsDone = story.scenes.length - story.scenes.filter(s => !d.assets[s.id].image).length;
  const opt = label => { const c = h("input", { type: "checkbox" }); return [c, h("label", { class: "inline" }, c, label)]; };
  const [namesOk, namesOkL] = opt("names ok (speak unlisted names)");
  const [noMusic, noMusicL] = opt("no music"), [flat, flatL] = opt("flat (no parallax)"), [noFx, noFxL] = opt("no effects");
  const [noSfx, noSfxL] = opt("no sound effects"), [fresh, freshL] = opt("redo all clips (ignore cache)");
  const studio = h("div", { class: "panel studio" },
    h("h3", {}, "Narration & video"),
    h("div", { "data-story-activity": sid, class: "acts" }),
    h("div", { class: "studio-row" },
      h("div", {}, h("b", {}, "1. Voice"), h("div", { class: "small muted" }, `${audioDone}/${story.scenes.length} scenes narrated`),
        progressBar(audioDone / story.scenes.length)),
      h("div", { class: "row" }, namesOkL,
        busy(h("button", { class: "primary", onclick: guard(() => act("voice", { names_ok: namesOk.checked })) }, "Run voice")))),
    h("div", { class: "studio-row" },
      h("div", {}, h("b", {}, "2. Video"), h("div", { class: "small muted" },
        d.video ? "video exists - assemble again after any change" : imgsDone < story.scenes.length ? `${story.scenes.length - imgsDone} image(s) missing` : "not assembled yet"),
        progressBar(d.video ? 1 : 0)),
      h("div", { class: "row" }, noMusicL, flatL, noFxL, noSfxL, freshL,
        busy(h("button", { class: "primary", disabled: imgsDone < story.scenes.length,
          onclick: guard(() => act("assemble", { no_music: noMusic.checked, flat: flat.checked, no_effects: noFx.checked,
            no_sfx: noSfx.checked, fresh: fresh.checked })) }, "Assemble video")))));

  // header
  const approved = story.status === "approved";
  const playlist = h("select", { onchange: e => run("playlist", { story: sid, playlist: e.target.value }) },
    h("option", { value: "" }, "No playlist"),
    channel.playlists.map(p => h("option", { value: p.id, selected: story.playlist === p.id }, p.title)));
  const missingImgs = story.scenes.filter(s => !d.assets[s.id].image).length;
  const actions = h("div", { class: "actions" },
    approved
      ? h("button", { onclick: guard(async () => { if (!confirm("Move back to draft? It won't render until approved again.")) return;
          await api(`/api/story/${sid}/status`, { method: "POST", body: { status: "draft" } }).catch(fail); viewStory(view, sid); }) }, "Back to draft")
      : h("button", { class: "ok", onclick: guard(async () => {
          if (!confirm("Approve only after YOU have read every scene against the source.\n\nApprove this story?")) return;
          try { const r = await api(`/api/story/${sid}/status`, { method: "POST", body: { status: "approved" } });
            if (r.job) { openDock(r.job.id); watchJobs(); } else { toast("Approved"); viewStory(view, sid); } } catch (e) { fail(e); }
        }) }, "Approve…"),
    busy(h("button", { class: "primary", disabled: !approved, title: approved ? "" : "approve first",
      onclick: guard(() => act("make_episode")) }, "▶ Make episode")),
    busy(h("button", { disabled: !approved, onclick: guard(() => act("render")) }, missingImgs ? `Render ${missingImgs} missing` : "Render stale")),
    busy(h("button", { onclick: guard(() => act("refs_make")) }, "Make portraits")),
    story.scenes.some(s => s.segments) ? h("button", { onclick: guard(() => act("checks")) }, "Run checks") : null,
    h("details", { class: "del-menu" }, h("summary", { class: "btn danger" }, "Delete…"),
      h("div", { class: "del-pop" },
        h("button", { class: "small danger", disabled: !imgsDone && !Object.values(d.assets).some(a => a.takes.length),
          onclick: async () => { if (await del(sid, "images", {}, `Delete ALL images of "${story.title}" (scene images, takes, depth maps)? Narration and the story stay.`)) viewStory(view, sid); } },
          "All images & takes"),
        h("button", { class: "small danger", disabled: !d.video,
          onclick: async () => { if (await del(sid, "video", {}, `Delete the video of "${story.title}"?`)) viewStory(view, sid); } }, "Video"),
        h("button", { class: "small danger", onclick: async () => {
          const notes = d.engine_dir && confirm(`Also delete the engine notes in ${d.engine_dir} (research, beats, sources)?\n\nOK = delete them too, Cancel = keep them`);
          if (await del(sid, "story", { engine_notes: !!notes }, `Delete the story "${story.title}" with all its images, narration and video?`)) {
            dirty = false; location.hash = "#/"; } } }, "Whole story"))));

  const head = h("div", { class: "story-head" },
    h("div", { class: "info" },
      h("div", { class: "row" }, badge(story.status), h("span", { class: "muted small" }, `${story.story} · ${story.channel}`),
        d.jobs.length ? h("span", { class: "badge running" }, "job running") : null),
      h("h1", {}, h("input", { value: story.title, style: { font: "inherit", border: 0, background: "none", padding: 0, width: "100%", textOverflow: "ellipsis" },
        oninput: e => { story.title = e.target.value; markDirty(); } })),
      h("div", { class: "muted small" }, [story.source?.passage, story.source?.brief].filter(Boolean).join(" — ")),
      h("div", { class: "row", style: { marginTop: "8px" } }, h("span", { class: "small muted" }, "Playlist"),
        h("span", { style: { width: "220px" } }, playlist)),
      (() => {
        const st = d.styles, dflt = st?.presets.find(p => p.id === st.default);
        const cur = story.style_preset || (story.style ? "custom" : "");
        const pick = stylePicker(st, cur, p => {
          if (p) { story.style = p.style; story.style_preset = p.id; } else { delete story.style; delete story.style_preset; }
          markDirty();
        }, { defaultLabel: `Channel default${dflt ? " (" + dflt.name + ")" : ""}` });
        return pick && h("div", { style: { marginTop: "8px" } }, h("span", { class: "small muted" }, "Image style"), pick,
          imgsDone ? h("div", { class: "small muted" }, "Images already rendered keep their old look: delete them (Delete… → All images) and render again to apply a new style.") : null);
      })(),
      actions),
    d.video ? h("div", {}, h("video", { src: d.video, controls: true, preload: "metadata" }),
      h("div", { class: "small row" }, h("a", { href: d.video, download: `${sid}.mp4` }, "Download mp4"),
        h("button", { class: "small danger", onclick: async () => { if (await del(sid, "video", {}, "Delete this video?")) viewStory(view, sid); } }, "Delete video"))) : null);

  const probs = h("div", {},
    d.problems.length ? h("div", { class: "problems" }, h("b", {}, "Problems (must fix)"), h("ul", {}, d.problems.map(p => h("li", {}, p)))) : null,
    d.warnings.length ? h("div", { class: "problems warn" }, h("b", {}, "Image warnings"), h("ul", {}, d.warnings.map(p => h("li", {}, p)))) : null);

  // characters & places
  const kv = (obj, kind) => h("div", { class: "kv" }, Object.entries(obj || {}).map(([k, v]) => {
    const text = typeof v === "string" ? v : v.desc;
    return [h("code", {}, `{${k}}`), h("textarea", { value: text, rows: 2, oninput: e => {
      if (typeof obj[k] === "string") obj[k] = e.target.value; else obj[k].desc = e.target.value; markDirty(); } })];
  }));
  const cast = h("details", {}, h("summary", {}, `Characters & places (${Object.keys(story.characters).length + Object.keys(story.places || {}).length})`),
    h("p", { class: "small muted" }, "Changing a description makes every scene using it stale - it re-renders on the next run."),
    kv(story.characters), story.places ? [h("h3", { style: { marginTop: "12px" } }, "Places"), kv(story.places)] : null);

  // atmosphere + sound effects (atmos.py): a look over the whole frame, its background sound, one-off sounds
  const atmosList = s => !s.atmos ? [] : Array.isArray(s.atmos) ? s.atmos : [s.atmos];
  const sfxText = s => (s.sfx || []).map(e => e.sound + (e.word ? "@" + e.word : e.at ? "@" + e.at : "")).join(", ");
  const parseSfx = text => text.split(",").map(x => x.trim()).filter(Boolean).map(x => {
    const [sound, where] = x.split("@").map(y => y.trim());
    const e = { sound: sound.toLowerCase() };
    if (where) { if (/^\d+(\.\d+)?$/.test(where)) e.at = parseFloat(where); else e.word = where; }
    return e;
  });
  function atmosControls(s, card, a) {
    const looks = d.atmos?.looks || {}, sounds = d.atmos?.sounds || [];
    const sel = h("select", { title: "A look over the whole picture, with its own background sound", onchange: e => {
      if (e.target.value) s.atmos = e.target.value; else delete s.atmos; markDirty(card); } },
      h("option", { value: "" }, "— none —"),
      Object.entries(looks).map(([k, v]) => h("option", { value: k, title: v, selected: atmosList(s)[0] === k }, k)));
    const sfx = h("input", { value: sfxText(s), placeholder: `e.g. whale@swallowed, thunder@1.5  (${sounds.join(", ")})`,
      title: "One-off sounds: name@word (on that spoken word) or name@seconds, comma-separated. Files in sfx/ add more names.",
      oninput: e => { const v = parseSfx(e.target.value); if (v.length) s.sfx = v; else delete s.sfx; markDirty(card); } });
    const prevBtn = busy(h("button", { class: "small", disabled: !a.image, title: "Render just this scene, with its effects, narration and sounds (seconds)",
      onclick: guard(() => act("preview", { scene: s.id })) }, "Preview scene"));
    return h("div", { class: "atmos" },
      h("div", { class: "grid2" }, field("Atmosphere", sel), field("Sound effects", sfx)),
      h("div", { class: "row", style: { marginTop: "6px", gap: "6px" } }, prevBtn,
        h("span", { class: "small muted" }, atmosList(s).length || s.sfx?.length ? "Save, then preview to check it" : "")),
      a.preview ? h("video", { src: a.preview, controls: true, preload: "metadata", class: "preview" }) : null);
  }

  // scenes
  const scenes = h("div", { class: "scenes" }, story.scenes.map(s => {
    const a = d.assets[s.id];
    const card = h("div", { class: "scene" });
    const img = h("div", { class: "img" + (wide ? " wide" : ""), style: a.image ? { backgroundImage: `url("${a.image}")` } : {},
      onclick: () => a.image && lightbox(a.image) }, a.image ? "" : "not rendered");
    const takes = a.takes.length ? h("div", {},
      h("div", { class: "small muted", style: { marginTop: "8px" } }, `${a.takes.length} takes - click to use`),
      h("div", { class: "takes" }, a.takes.map(t => h("span", { class: "take" }, h("img", { src: t.url, class: s.seed === t.seed ? "chosen" : "",
        title: `seed ${t.seed}${s.seed === t.seed ? " (chosen)" : ""} - click to use, right-click to enlarge`,
        oncontextmenu: e => { e.preventDefault(); lightbox(t.url); },
        onclick: guard(async () => { try { await api(`/api/story/${sid}/pick`, { method: "POST", body: { scene: s.id, seed: t.seed } });
          toast(`Scene ${s.id}: take ${t.seed} chosen`); viewStory(view, sid); } catch (e) { fail(e); } }) }),
        h("button", { class: "x", title: "Delete this take", onclick: guard(async () => {
          if (await del(sid, "take", { scene: s.id, seed: t.seed }, `Delete take ${t.seed} of scene ${s.id}?`)) viewStory(view, sid); }) }, "×"))))) : null;
    const narr = h("textarea", { class: "narr", value: s.narration, rows: 2, oninput: e => {
      s.narration = e.target.value; markDirty(card);
      if (s.segments) toast("This scene has segments - edit them in the raw JSON too (narration must equal them joined)", true);
    } });
    const prompt = h("textarea", { class: "prompt", value: s.image_prompt, rows: 3, oninput: e => { s.image_prompt = e.target.value; markDirty(card); } });
    const words = s.narration.split(/\s+/).filter(Boolean).length;
    card.append(
      h("div", {}, img, takes,
        h("div", { class: "row", style: { marginTop: "8px", gap: "4px" } },
          busy(h("button", { class: "small", disabled: !approved, onclick: guard(() => act("render", { only: String(s.id) })) }, "Re-render")),
          busy(h("button", { class: "small", disabled: !approved, onclick: guard(() => act("render", { only: String(s.id), takes: 3 })) }, "3 takes")),
          a.image ? busy(h("button", { class: "small danger", title: "Delete this scene's image (takes stay)", onclick: guard(async () => {
            if (await del(sid, "scene", { scene: s.id }, `Delete the image of scene ${s.id}? It renders again on the next run.`)) viewStory(view, sid); }) }, "Delete image")) : null)),
      h("div", {},
        h("div", { class: "spread" }, h("span", { class: "num" }, `SCENE ${s.id}`),
          h("span", { class: "meta" }, [`${words} words`, s.refs?.join(", "), s.takes && `takes ${s.takes}`,
            s.seed && `seed ${s.seed}`, s.move, (s.effects || []).map(e => `${e.type}: ${e.target}`).join(", "),
            atmosList(s).join(" + ")]
            .filter(Boolean).map(t => h("span", {}, t)))),
        narr,
        s.quote ? h("div", { class: "meta" }, `Quote (${s.quote.ref}, ${s.quote.translation}): “${s.quote.text}”`) : null,
        s.segments ? h("div", { class: "meta" }, s.segments.map(g => `[${g.tier}${g.ref ? " " + g.ref : ""}${g.cite ? " " + g.cite : ""}]`).join(" ")) : null,
        h("label", {}, "Image prompt"), prompt,
        atmosControls(s, card, a),
        a.audio ? h("audio", { src: a.audio, controls: true, preload: "none" }) : null));
    return card;
  }));

  // raw JSON
  const raw = h("textarea", { class: "code", rows: 24, value: JSON.stringify(story, null, 2) });
  const rawBox = h("details", {}, h("summary", {}, "Raw JSON (every field)"),
    raw, h("div", { class: "row", style: { marginTop: "8px" } },
      h("button", { onclick: () => { try { story = JSON.parse(raw.value); markDirty(); save(); } catch (e) { fail(new Error("Not valid JSON: " + e.message)); } } }, "Save raw JSON")));

  mount(view, h("div", { class: "small" }, h("a", { href: "#/" }, "← Stories")), head, probs,
    studio,
    d.description ? h("details", {}, h("summary", {}, "YouTube description"), h("pre", { class: "log" }, d.description)) : null,
    cast, h("h2", {}, `Scenes (${story.scenes.length})`), scenes, rawBox, savebar);
  current.refresh = () => { if (!dirty) viewStory(view, sid); };
}

// ---------- New story ----------
async function viewNew(view) {
  const ov = OVERVIEW;
  const tabsEl = h("div", { class: "tabs" }), body = h("div", {});
  const tabs = [["chat", "Copy-paste chat (any LLM)"], ["api", "Draft with API"], ["engine", "Story engine"]];
  let tab = localStorage.getItem("ps.newtab") || "chat";
  const show = t => { tab = t; try { localStorage.setItem("ps.newtab", t); } catch (e) { }
    tabsEl.replaceChildren(...tabs.map(([k, l]) => h("button", { class: k === t ? "on" : "", onclick: () => show(k) }, l)));
    body.replaceChildren(t === "chat" ? chatTab() : t === "api" ? apiTab() : engineTab()); };

  const storyIds = ov.stories.map(s => s.story);
  const common = () => {
    const f = { channel: channelSelect(ov.channels[0]?.name), brief: h("textarea", { rows: 3, placeholder: "What the video is about, the angle, part number" }),
      passage: h("input", { placeholder: "e.g. Matthew 25:14-30 (optional)" }), id: h("input", { placeholder: "e.g. parable_talents (optional)" }),
      cont: h("select", {}, h("option", { value: "" }, "— none —"), storyIds.map(s => h("option", { value: s }, s))),
      scenes: h("input", { type: "number", min: 3, placeholder: "auto" }) };
    f.box = h("div", { class: "grid2" }, field("Channel", f.channel), field("Story id", f.id), field("Passage", f.passage),
      field("Continue from (series)", f.cont), field("Scenes", f.scenes));
    f.values = () => ({ channel: f.channel.value, brief: f.brief.value.trim(), passage: f.passage.value.trim(), id: f.id.value.trim(),
      continue_from: f.cont.value, scenes: f.scenes.value });
    return f;
  };

  function chatTab() {
    const f = common();
    const out = h("div", {});
    const box = h("div", { class: "panel" },
      h("ol", { class: "steps" },
        h("li", {}, h("b", {}, "Describe the story"), f.box, field("Brief", f.brief),
          h("div", { style: { marginTop: "10px" } }, h("button", { class: "primary", onclick: async () => {
            const v = f.values(); if (!v.brief) return toast("Write a brief", true);
            const name = v.id || v.brief.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_|_$/g, "").slice(0, 60);
            run("chat_prompt", v, { onDone: j => j.code === 0 ? loadPrompt(name) : toast("Prompt failed - see Jobs", true) });
          } }, "Write prompt"))),
        h("li", {}, h("b", {}, "Give it to the LLM"), out)));
    const prompts = ov.prompts.length ? h("div", { style: { marginTop: "20px" } }, h("h3", {}, "Earlier prompts"),
      h("div", { class: "row" }, ov.prompts.map(p => h("button", { class: "small", onclick: () => loadPrompt(p.name) },
        p.name + (p.saved ? " ✓" : p.fix ? " (needs fix)" : ""))))) : null;
    async function loadPrompt(name) {
      const p = await api(`/api/prompt/${name}`).catch(fail); if (!p) return;
      const text = p.fix || p.prompt;
      const reply = h("textarea", { class: "code", rows: 10, placeholder: "Paste the LLM's whole JSON reply here" });
      out.replaceChildren(
        h("p", { class: "small" }, p.fix ? h("b", {}, "The last reply had problems - send this fix message in the SAME chat:")
          : "Copy this prompt into ChatGPT / Claude.ai / Gemini (or download it and upload the file)."),
        h("textarea", { class: "code", rows: 8, readOnly: true, value: text }),
        h("div", { class: "row", style: { margin: "8px 0 16px" } },
          h("button", { onclick: () => navigator.clipboard.writeText(text).then(() => toast("Copied")) }, "Copy"),
          h("a", { href: URL.createObjectURL(new Blob([text], { type: "text/markdown" })), download: `${name}${p.fix ? ".fix" : ".prompt"}.md` },
            h("button", {}, "Download"))),
        h("b", {}, "Paste the reply"), reply,
        h("div", { style: { marginTop: "8px" } }, h("button", { class: "primary", onclick: () => {
          if (!reply.value.trim()) return toast("Paste the reply first", true);
          run("chat_import", { name, reply: reply.value }, { onDone: async j => {
            if (j.code === 0) { await overview(true); toast("Saved as draft"); location.hash = `#/s/${name}`; }
            else loadPrompt(name);
          } });
        } }, "Import reply")));
      out.scrollIntoView({ behavior: "smooth" });
    }
    return h("div", {}, box, prompts);
  }

  function apiTab() {
    const f = common();
    const prov = h("select", {}, ["", "gemini", "agnes", "groq", "claude"].map(p =>
      h("option", { value: p }, p ? p + (p === "claude" ? " (paid)" : "") : `default (${ov.provider})`)));
    const noCritic = h("input", { type: "checkbox" });
    return h("div", { class: "panel" }, f.box, field("Provider", prov), field("Brief", f.brief),
      h("label", { class: "inline", style: { marginTop: "10px" } }, noCritic, "skip the picture critic"),
      h("div", { style: { marginTop: "12px" } }, h("button", { class: "primary", onclick: () => {
        const v = f.values(); if (!v.brief) return toast("Write a brief", true);
        run("draft", { ...v, provider: prov.value, no_critic: noCritic.checked }, { onDone: async j => {
          if (j.code === 0) { await overview(true); const m = j.out.match(/Wrote .*scenes\/([a-z0-9_-]+)\.json/);
            if (m) location.hash = `#/s/${m[1]}`; } } });
      } }, "Draft story")));
  }

  function engineTab() {
    const target = h("input", { placeholder: "series/episode, e.g. joseph/part3" });
    const ch = channelSelect(ov.channels[0]?.name);
    const passage = h("input", { placeholder: "e.g. Genesis 37:25-36" }), title = h("input", {}), idea = h("input", { type: "number", min: 1 });
    const fmt = h("select", {}, h("option", { value: "" }, "short"), h("option", { value: "long" }, "long"));
    const prov = h("select", {}, ["", "gemini", "agnes", "groq", "claude"].map(p => h("option", { value: p }, p || "default")));
    const force = h("input", { type: "checkbox" }), redo = h("input", { type: "checkbox" }), noCritic = h("input", { type: "checkbox" });
    const step = (s, label, extra = {}) => h("button", { class: s === "write" ? "primary" : "", onclick: () => {
      if (!/^[a-z0-9_-]+\/[a-z0-9_-]+$/.test(target.value)) return toast("Target must look like series/episode", true);
      run("engine", { step: s, target: target.value, provider: prov.value, force: force.checked, ...extra });
    } }, label);
    return h("div", { class: "panel" },
      h("p", { class: "small muted" }, "Research file → beat sheet → script with source tiers. Read research.md and beats.json in ",
        h("code", {}, "stories/<series>/<ep>/"), " between steps."),
      h("div", { class: "grid2" }, field("Target (series/episode)", target), field("Channel", ch), field("Passage", passage),
        field("Title", title), field("From idea # (ideas/<channel>.md)", idea), field("Format", fmt), field("Provider", prov)),
      h("div", { class: "row", style: { margin: "12px 0" } }, h("label", { class: "inline" }, force, "--force"),
        h("label", { class: "inline" }, redo, "--redo-beats"), h("label", { class: "inline" }, noCritic, "--no-critic")),
      h("div", { class: "row" },
        step("init", "1. init", { get channel() { return ch.value; }, get passage() { return passage.value; },
          get title() { return title.value; }, get idea() { return idea.value; }, get format() { return fmt.value; } }),
        step("research", "2. research"), step("beats", "3. beats"),
        h("button", { class: "primary", onclick: () => run("engine", { step: "write", target: target.value, provider: prov.value,
          redo_beats: redo.checked, no_critic: noCritic.checked, force: force.checked }) }, "4. write")));
  }
  mount(view, h("h1", {}, "New story"), tabsEl, body);
  show(tab);
}

// ---------- Portraits ----------
async function viewRefs(view) {
  const ov = OVERVIEW;
  const ch = localStorage.getItem("ps.refch") || ov.channels[0]?.name;
  const r = await api(`/api/refs/${ch}`);
  const stories = ov.stories.filter(s => s.channel === ch).sort((a, b) => b.mtime - a.mtime);
  const storySel = h("select", {}, stories.map(s => h("option", { value: s.story }, `${s.story} - ${s.title}`)));
  const sel = channelSelect(ch, e => { try { localStorage.setItem("ps.refch", e.target.value); } catch (x) { } viewRefs(view); });
  const approvedNames = new Set(r.approved.map(p => p.name));
  const names = Object.keys(r.takes).sort();
  const pending = names.filter(n => !approvedNames.has(n)), older = names.filter(n => approvedNames.has(n));
  const group = n => {
    const story = (r.users[n] || [])[0];
    return h("div", {}, h("h3", { style: { marginTop: "14px" } }, n, " ",
        h("span", { class: "small muted" }, story ? `used in ${r.users[n].join(", ")}` : "no story uses this name")),
      h("div", { class: "portraits" }, r.takes[n].map(t => h("div", { class: "portrait" },
        h("img", { src: t.url, onclick: () => lightbox(t.url) }),
        h("div", {}, h("span", { class: "muted" }, `seed ${t.seed}`),
          h("button", { class: "small primary", disabled: !story,
            onclick: () => run("refs_pick", { story, name: n, seed: t.seed }, { onDone: () => viewRefs(view) }) },
            approvedNames.has(n) ? "Use instead" : "Approve"))))));
  };
  mount(view,
    h("div", { class: "spread" }, h("h1", {}, "Portraits"), h("div", { class: "row" }, h("span", { style: { width: "200px" } }, sel))),
    h("p", { class: "muted small" }, "One approved portrait per character keeps faces and clothes the same across scenes and episodes. Portraits are channel-wide: the same character name in another story reuses the face."),
    h("div", { class: "panel row" }, h("span", {}, "Story"), h("span", { style: { width: "340px" } }, storySel),
      h("button", { class: "primary", onclick: () => run("refs_make", { story: storySel.value }, { onDone: () => viewRefs(view) }) },
        "Make missing portraits (3 takes each)")),
    h("h2", {}, `Waiting for your choice (${pending.length})`),
    pending.length ? pending.map(group) : h("p", { class: "muted small" }, "Nothing waiting."),
    h("h2", {}, `Approved (${r.approved.length})`),
    h("div", { class: "portraits" }, r.approved.map(p => h("div", { class: "portrait", title: p.desc || "" },
      h("img", { src: p.url, onclick: () => lightbox(p.url) }),
      h("div", {}, h("b", { class: "small" }, p.name),
        h("button", { class: "small", disabled: !(r.users[p.name] || []).length, title: "make 3 new takes for this character",
          onclick: () => run("refs_make", { story: r.users[p.name][0], redo: p.name }, { onDone: () => viewRefs(view) }) }, "Redo"))))),
    older.length ? h("details", {}, h("summary", {}, `Earlier takes of approved characters (${older.length})`), older.map(group)) : null);
  current.refresh = () => viewRefs(view);
}

// ---------- Ideas ----------
function mdTable(text) {
  const rows = text.split("\n").filter(l => l.trim().startsWith("|") && !/^\|\s*-/.test(l.trim()));
  if (!rows.length) return h("pre", { class: "log" }, text || "No ideas yet.");
  const cells = l => l.trim().replace(/^\||\|$/g, "").split(/(?<!\\)\|/).map(c => c.trim().replace(/\\\|/g, "|"));
  const [head, ...body] = rows.map(cells);
  return h("div", { class: "table-wrap" }, h("table", {}, h("thead", {}, h("tr", {}, head.map(c => h("th", {}, c)), h("th", {}))),
    h("tbody", {}, body.map(r => h("tr", {}, r.map(c => h("td", {}, c)),
      h("td", {}, h("button", { class: "small", onclick: () => {
        const t = prompt(`Start idea #${r[0]} with the story engine.\nTarget (series/episode):`, "hidden/" + r[1].toLowerCase().replace(/[^a-z0-9]+/g, "_").slice(0, 30));
        if (t) run("engine", { step: "init", target: t, channel: localStorage.getItem("ps.ideach") || OVERVIEW.channels[0].name, idea: r[0] });
      } }, "Start")))))));
}
async function viewIdeas(view) {
  const ch = localStorage.getItem("ps.ideach") || OVERVIEW.channels[0]?.name;
  const r = await api(`/api/ideas/${ch}`);
  const n = h("input", { type: "number", value: 20, style: { width: "80px" } }), type = h("input", { placeholder: "angle type (optional)", style: { width: "200px" } });
  mount(view, 
    h("div", { class: "spread" }, h("h1", {}, "Ideas"), h("span", { style: { width: "200px" } },
      channelSelect(ch, e => { try { localStorage.setItem("ps.ideach", e.target.value); } catch (x) { } viewIdeas(view); }))),
    h("div", { class: "panel row" }, "Generate", n, "new ideas", type,
      h("button", { class: "primary", onclick: () => run("ideas", { channel: ch, n: n.value, type: type.value }, { onDone: () => viewIdeas(view) }) }, "Generate")),
    h("div", { style: { marginTop: "16px" } }, mdTable(r.text)));
}

// ---------- Library ----------
async function viewLibrary(view) {
  const q = h("input", { placeholder: "e.g. Melchisedec", style: { width: "320px" } });
  const out = h("pre", { class: "log", hidden: true });
  const search = () => q.value.trim() && run("library_search", { q: q.value.trim() }, { quiet: true, onDone: async j => {
    const full = await api(`/api/jobs/${j.id}`); out.hidden = false; out.textContent = full.out; } });
  q.onkeydown = e => e.key === "Enter" && search();
  mount(view, h("h1", {}, "Source library"),
    h("p", { class: "muted small" }, "Public-domain texts plus your fact cards in library/notes/. Rebuild after editing notes."),
    h("div", { class: "panel row" }, q, h("button", { class: "primary", onclick: search }, "Search"),
      h("button", { onclick: () => run("library_build") }, "Rebuild index"),
      h("button", { onclick: () => run("music_list") }, "List music tracks"),
      h("button", { onclick: () => run("playlists") }, "List playlists")), out);
}

// ---------- Channels ----------
async function viewChannels(view) {
  const ch = localStorage.getItem("ps.chch") || OVERVIEW.channels[0]?.name;
  const r = await api(`/api/channel/${ch}`);
  const ta = h("textarea", { class: "code", rows: 34, value: r.text });
  mount(view, 
    h("div", { class: "spread" }, h("h1", {}, "Channel profile"), h("span", { style: { width: "200px" } },
      channelSelect(ch, e => { try { localStorage.setItem("ps.chch", e.target.value); } catch (x) { } viewChannels(view); }))),
    h("div", { class: "problems warn" }, h("b", {}, "Careful: "), "`style` and `negative` are the channel's visual brand - changing them breaks consistency with earlier episodes."),
    r.styles?.presets.length ? h("div", { class: "panel" }, h("h3", {}, "Default image style"),
      h("p", { class: "small muted" }, "New episodes render in this look unless a story picks its own. Stories already rendered keep theirs."),
      stylePicker(r.styles, r.styles.default, async p => {
        if (!confirm(`Make "${p.name}" the channel's default image style?\n\nThe old profile is backed up first.`)) return viewChannels(view);
        try { const x = await api(`/api/channel/${ch}/style`, { method: "POST", body: { preset: p.id } });
          toast(`Default style set - backup: ${x.backup}`); viewChannels(view); } catch (e) { fail(e); }
      })) : null,
    ta, h("div", { class: "row", style: { marginTop: "8px" } }, h("button", { class: "primary", onclick: async () => {
      try { JSON.parse(ta.value); } catch (e) { return fail(new Error("Not valid JSON: " + e.message)); }
      const old = JSON.parse(r.text), neu = JSON.parse(ta.value);
      if ((JSON.stringify(old.style) !== JSON.stringify(neu.style) || JSON.stringify(old.negative) !== JSON.stringify(neu.negative))
        && !confirm("You changed the channel's style/negative (its visual brand). Save anyway?")) return;
      try { const s = await api(`/api/channel/${ch}`, { method: "PUT", body: { text: ta.value, mtime: r.mtime } }); r.mtime = s.mtime; r.text = ta.value; toast("Saved"); }
      catch (e) { fail(e); }
    } }, "Save profile")));
}

// ---------- Jobs ----------
async function viewJobs(view) {
  const jobs = await api("/api/jobs");
  const outside = ACTIVITY.filter(a => a.source === "outside");
  mount(view, h("h1", {}, "Jobs"),
    outside.length ? [h("h2", {}, "Running outside the panel"), h("div", { class: "panel acts" }, outside.map(a => activityItem(a))),
      h("h2", {}, "Started here")] : null,
    h("p", { class: "muted small" }, "Everything started from this page since web.py started. Click one to follow its output."),
    jobs.length ? h("div", { class: "panel" }, jobs.map(j => h("div", { class: "job", onclick: () => openDock(j.id) },
      h("div", {}, j.running ? h("span", { class: "badge running" }, "running") : h("span", { class: "badge " + (j.code === 0 ? "approved" : "fail") }, j.code === 0 ? "done" : "failed")),
      h("div", {}, h("b", {}, j.label), h("div", { class: "small muted" }, j.cmd),
        j.running ? (a => a ? [progressBar(a.frac), h("div", { class: "small" }, a.phase)] : null)(ACTIVITY.find(x => x.id === j.id)) : null,
        h("pre", {}, j.out.trim().split("\n").slice(-2).join("\n"))),
      h("div", { class: "small muted" }, ago(j.started))))) : h("p", { class: "muted" }, "No jobs yet."));
  current.refresh = () => viewJobs(view);
}

// ---------- theme + start ----------
try { const t = localStorage.getItem("ps.theme"); if (t) document.documentElement.dataset.theme = t; } catch (e) { }
$("#theme").onclick = () => {
  const dark = document.documentElement.dataset.theme ? document.documentElement.dataset.theme === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
  document.documentElement.dataset.theme = dark ? "light" : "dark";
  try { localStorage.setItem("ps.theme", document.documentElement.dataset.theme); } catch (e) { }
};
route(); watchJobs();
