"use strict";
/* global STRINGS */

/* ------------------------------------------------------------------ small helpers */

const $ = (selector, root = document) => root.querySelector(selector);

function h(tag, attrs, ...kids) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value == null || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "style") node.style.cssText = value;
    else if (key === "icon") node.innerHTML = ICON[value]; // our own constant markup
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? "" : value);
  }
  for (const kid of kids.flat()) {
    if (kid != null && kid !== false) node.append(kid instanceof Node ? kid : String(kid));
  }
  return node;
}

const ICON = {
  files: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9 6h11M9 12h11M9 18h11M4.5 6h.01M4.5 12h.01M4.5 18h.01"/></svg>',
  download: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 4v11m0 0-4.5-4.5M12 15l4.5-4.5M5 19h14"/></svg>',
  restore: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4.5 12a7.5 7.5 0 1 0 2.2-5.3M4.5 4.5v3.7h3.7"/></svg>',
  copy: '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="9" y="9" width="11" height="11" rx="2"/><path d="M15 9V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v7a2 2 0 0 0 2 2h3"/></svg>',
  pin: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9 4h6l-1 6 3 3H7l3-3-1-6ZM12 13v7"/></svg>',
  note: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 19h4l10-10-4-4L5 15v4ZM13 7l4 4"/></svg>',
};

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function hash(text) {
  let x = 2166136261;
  for (const ch of text) { x ^= ch.charCodeAt(0); x = Math.imul(x, 16777619); }
  return x >>> 0;
}

/* ------------------------------------------------------------------ language */

let LANG = "en";
let FMT = {};

// The text for a key in the chosen language (English where a key is missing); a value that is a
// function is called with the arguments.
function t(key, ...args) {
  const value = (STRINGS[LANG] && STRINGS[LANG][key]) ?? STRINGS.en[key];
  if (value == null) return key;
  return typeof value === "function" ? value(...args) : value;
}

const locale = () => (LANG === "de" ? "de-DE" : "en-GB");

function setLanguage(lang) {
  LANG = STRINGS[lang] ? lang : "en";
  FMT = {
    short: new Intl.DateTimeFormat(locale(), { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }),
    long: new Intl.DateTimeFormat(locale(), { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" }),
    relative: new Intl.RelativeTimeFormat(LANG, { numeric: "auto" }),
  };
  document.documentElement.lang = LANG;
  document.dispatchEvent(new Event("savekeeper-language"));
  for (const node of document.querySelectorAll("[data-t]")) node.textContent = t(node.dataset.t);
  for (const node of document.querySelectorAll("[data-t-title]")) node.title = t(node.dataset.tTitle);
  for (const node of document.querySelectorAll("[data-t-placeholder]")) node.placeholder = t(node.dataset.tPlaceholder);
  for (const node of document.querySelectorAll("[data-t-label]")) node.setAttribute("aria-label", t(node.dataset.tLabel));
  try { localStorage.setItem("savekeeper.language", LANG); } catch { /* private mode */ }
}

function when(iso) {
  const date = new Date(iso);
  return (date.getFullYear() === new Date().getFullYear() ? FMT.short : FMT.long).format(date);
}

function ago(iso) {
  if (!iso) return "";
  const seconds = (new Date(iso) - Date.now()) / 1000;
  if (Math.abs(seconds) < 60) return t("justNow");
  const units = [["minute", 60], ["hour", 3600], ["day", 86400], ["week", 604800], ["month", 2629800], ["year", 31557600]];
  let unit = units[0];
  for (const candidate of units) if (Math.abs(seconds) >= candidate[1]) unit = candidate;
  return FMT.relative.format(Math.round(seconds / unit[1]), unit[0]);
}

function size(bytes) {
  if (bytes == null) return "";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let n = bytes;
  let i = 0;
  while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
  const digits = i === 0 || n >= 10 ? 0 : 1;
  return `${n.toLocaleString(locale(), { maximumFractionDigits: digits, minimumFractionDigits: digits })} ${units[i]}`;
}

function kindLabel(kind) {
  const k = (kind || "").toLowerCase();
  if (k === "save") return t("kindSave");
  if (k === "saves") return t("kindSaves");
  if (k === "lfs-save") return t("kindLfs");
  if (k.startsWith("lfs-saves")) return t("kindLfsSlots");
  if (k.startsWith("lfs-save") || k.startsWith("save-lfs")) return t("kindLfsOther", kind);
  if (k === "donor-saves") return t("kindHost");
  return kind;
}

/* ------------------------------------------------------------------ talking to the service */

async function api(path, options = {}) {
  const response = await fetch(path, { cache: "no-store", ...options });
  const type = response.headers.get("Content-Type") || "";
  const data = type.includes("application/json") ? await response.json() : null;
  if (!response.ok) throw new Error((data && data.error) || `${response.status} ${response.statusText}`);
  return data;
}

const post = (path, body) =>
  api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });

async function finish(job) {
  while (job.state === "running") {
    await sleep(700);
    job = await api(`/api/jobs/${job.id}`);
  }
  if (job.state === "failed") throw new Error(job.error);
  return job.result;
}

function friendly(message) {
  if (/reach|refused|timed? ?out|unreachable|no route|connect/i.test(message)) return t("unreachable", message);
  if (/busy|another|running/i.test(message)) return t("busy", message);
  return message;
}

/* ------------------------------------------------------------------ state */

const S = {
  // /api/prefs: chosen in the settings and kept by the service, so every browser shows the same
  prefs: { art_style: "covers", show_hosts: false, sort: "recent", language: "en", title_lookup: false },
  games: [],
  extras: [],
  events: [],
  status: null,
  query: "",
  filter: "all", // the toolbar's filter, for this visit only
  drawer: null, // the game (or other folder) shown in the drawer
  tab: null, // the save folder shown in it
  versions: null, // /api/versions for that folder
  runStamp: undefined,
  writing: false,
  lookingUp: false,
  returnFocus: null,
};

const displayName = (game) => game.name || t("unknownGame", game.title_id || "").trim();
const squares = () => S.prefs.art_style === "icons";
const stamp = (iso) => (iso ? new Date(iso).getTime() : 0);

/* ------------------------------------------------------------------ covers */

function initials(game) {
  if (!game.name) return "?";
  const small = /^(the|of|and|a|an|der|die|das|und)$/i;
  const words = game.name.split(/[\s:+&/-]+/).filter((w) => /^[\p{L}\p{N}]/u.test(w) && !small.test(w));
  return (words.slice(0, 2).map((w) => w[0]).join("") || game.name[0]).toUpperCase();
}

function tint(seed) {
  const hue = hash(seed || "?") % 360;
  return `linear-gradient(160deg, hsl(${hue} 62% 52%), hsl(${(hue + 38) % 360} 58% 30%))`;
}

// The picture to show: one set by hand, then the cover or the icon, whichever the chosen style
// prefers. Games that have neither get a coloured card with their initials.
function chosenArt(game) {
  const art = game.art || {};
  for (const kind of squares() ? ["custom", "icon", "cover"] : ["custom", "cover", "icon"]) {
    if (art[kind]) return { kind, url: art[kind] };
  }
  return null;
}

const CASE_RATIO = 0.64; // a game case's width to its height (--case in app.css)
const ratios = new Map(); // picture URL -> its width / height, once seen

function cover(game) {
  const box = h("div", { class: "case" });
  const pick = chosenArt(game);
  if (!pick) {
    box.classList.add("blank");
    box.style.background = tint(game.title_id || game.name);
    box.append(h("span", {}, initials(game)));
    return box;
  }
  const img = h("img", { src: pick.url, alt: "", loading: "lazy", decoding: "async" });
  const blur = () => h("div", { class: "blur", style: `background-image:url("${pick.url}")` });
  if (pick.kind === "icon" && !squares()) {
    box.classList.add("icon"); // an icon on a case: whole, on a blurred copy of itself
    box.append(blur(), img);
    return box;
  }
  box.append(img);
  // A picture much wider or narrower than its place is shown whole, on a blurred copy of itself,
  // instead of filling the place and losing its edges.
  const target = squares() ? 1 : CASE_RATIO;
  const fit = (ratio) => {
    if (Math.abs(ratio / target - 1) > 0.15 && !box.classList.contains("fit")) {
      box.classList.add("fit");
      box.prepend(blur());
    }
  };
  if (ratios.has(pick.url)) fit(ratios.get(pick.url));
  else {
    img.addEventListener("load", () => {
      if (!img.naturalHeight) return;
      ratios.set(pick.url, img.naturalWidth / img.naturalHeight);
      fit(ratios.get(pick.url));
    }, { once: true });
  }
  return box;
}

/* ------------------------------------------------------------------ the shelf */

function days(activity) {
  const counts = activity && activity.length ? activity : new Array(30).fill(0);
  const active = counts.filter(Boolean).length;
  const label = active ? t("daysActive", active) : t("noChanges30");
  const strip = h("div", { class: "days", title: label, role: "img", "aria-label": label });
  for (const n of counts) strip.append(h("i", { class: n ? (n > 1 ? "on many" : "on") : null }));
  return strip;
}

// The consoles that have a backup of this game, as short labels.
function consoles(game) {
  const where = [];
  if (game.sets.some((s) => s.latest)) where.push("Switch 2");
  if ((game.oled || []).length) where.push("OLED");
  return where;
}

function card(game, small) {
  const art = cover(game);
  if (game.warnings) art.append(h("span", { class: "badge", title: t("warnings", game.warnings) }, game.warnings));
  if (game.pinned) art.append(h("span", { class: "pin-mark", title: t("pinned"), icon: "pin" }));
  const where = consoles(game);
  return h(
    "a",
    { class: "game", href: `#/${game.title_id}`, "data-tid": game.title_id },
    art,
    h("h3", {}, displayName(game)),
    game.last_change && h("p", { class: "when" }, t("changedAgo", ago(game.last_change))),
    where.length ? h("p", { class: "where" }, ...where.map((w) => h("span", { class: "console-tag" }, w))) : null,
    !small && days(game.activity),
  );
}

function matches(game) {
  const q = S.query;
  return (
    !q ||
    displayName(game).toLowerCase().includes(q) ||
    (game.found_name || "").toLowerCase().includes(q) ||
    (game.title_id || "").toLowerCase().includes(q)
  );
}

// What the shelf shows at all: not hidden, and host games only when the settings say so.
// Host games (nx2-flow's copies of the saves of the installed games it borrows) and hidden games
// are backed up like the others.
const onShelf = (game) => !game.hidden && (S.prefs.show_hosts || !game.host_only);

const FILTERS = {
  all: () => true,
  loader: (g) => g.sets.some((s) => s.latest && /^saves?$/i.test(s.kind)),
  lfs: (g) => g.sets.some((s) => s.latest && /^(lfs-save|save-lfs)/i.test(s.kind)),
  pinned: (g) => g.pinned > 0,
  warnings: (g) => g.warnings > 0,
};
const FILTER_LABELS = { all: "filterAll", loader: "filterLoader", lfs: "filterLfs", pinned: "filterPinned", warnings: "filterWarnings" };

const byName = (a, b) => displayName(a).localeCompare(displayName(b), LANG, { sensitivity: "base", numeric: true });
const SORTS = {
  recent: (a, b) => stamp(b.last_change) - stamp(a.last_change) || byName(a, b),
  name: byName,
  versions: (a, b) => b.versions - a.versions || byName(a, b),
  size: (a, b) => b.bytes - a.bytes || byName(a, b),
};
const SORT_LABELS = { recent: "sortRecent", name: "sortName", versions: "sortVersions", size: "sortSize" };

function renderToolbar(shown) {
  const bar = $("#toolbar");
  const withSaves = shown.filter((g) => !g.empty);
  bar.hidden = withSaves.length < 2 && S.filter === "all";
  if (bar.hidden) return;
  // A filter is offered when it would narrow the shelf, or when it is the one chosen.
  const chips = Object.keys(FILTERS)
    .filter((key) => {
      if (key === "all" || key === S.filter) return true;
      const n = withSaves.filter(FILTERS[key]).length;
      return n > 0 && n < withSaves.length;
    })
    .map((key) =>
      h(
        "button",
        {
          class: "filter", type: "button", "aria-pressed": String(S.filter === key),
          onclick: () => { S.filter = S.filter === key ? "all" : key; renderShelf(); },
        },
        t(FILTER_LABELS[key]),
        key === "all" ? null : h("small", {}, withSaves.filter(FILTERS[key]).length),
      ),
    );
  const order = h(
    "select",
    { onchange: (e) => savePrefs({ sort: e.target.value }) },
    ...Object.keys(SORTS).map((key) => h("option", { value: key, selected: S.prefs.sort === key }, t(SORT_LABELS[key]))),
  );
  bar.replaceChildren(
    h("div", { class: "filters", role: "group", "aria-label": t("filterAll") }, ...(chips.length > 1 ? chips : [])),
    h("label", { class: "order" }, h("span", {}, t("sortLabel")), order),
  );
}

function renderShelf() {
  const shown = S.games.filter((g) => onShelf(g) && matches(g));
  renderToolbar(shown);
  const filter = FILTERS[S.filter] || FILTERS.all;
  const sort = SORTS[S.prefs.sort] || SORTS.recent;
  const main = shown.filter((g) => !g.empty && !g.host_only && filter(g)).sort(sort);
  const hosts = shown.filter((g) => !g.empty && g.host_only && filter(g)).sort(sort);
  const filtering = S.filter !== "all";
  const empty = filtering ? [] : shown.filter((g) => g.empty).sort(byName);
  const extras = filtering ? [] : S.extras.filter((x) => !S.query || x.remote_path.toLowerCase().includes(S.query));
  const hiddenHosts = !S.prefs.show_hosts && S.games.some((g) => g.host_only && !g.hidden);

  const shelf = $("#shelf");
  if (main.length) shelf.replaceChildren(...main.map((g) => card(g)));
  else if (S.query) shelf.replaceChildren(h("p", { class: "first-run" }, t("noMatch", S.query)));
  else if (filtering && !hosts.length) shelf.replaceChildren(h("p", { class: "first-run" }, t("noMatchFilter")));
  else if (hiddenHosts && !hosts.length && !empty.length && !extras.length) {
    shelf.replaceChildren(h("p", { class: "first-run" }, t("onlyHosts")));
  } else shelf.replaceChildren();

  $("#hosts").replaceChildren(...hosts.map((g) => card(g, true)));
  $("#hosts-wrap").hidden = !hosts.length;
  $("#empty").replaceChildren(...empty.map((g) => h("a", { class: "chip", href: `#/${g.title_id}` }, displayName(g))));
  $("#empty-wrap").hidden = !empty.length;
  $("#extras").replaceChildren(
    ...extras.map((x) => h("a", { class: "chip", href: `#/x/${encodeURIComponent(x.key)}` }, x.remote_path)),
  );
  $("#extras-wrap").hidden = !extras.length;
  $("#first-run").hidden = S.games.length + S.extras.length > 0;
}

/* ------------------------------------------------------------------ warnings */

function renderAlerts() {
  const open = S.events.filter((e) => e.warning && !e.dismissed).slice(0, 6);
  $("#alerts").replaceChildren(...open.map(alertCard));
}

function alertCard(event) {
  const game = S.games.find((g) => g.title_id === event.title_id);
  const thumbUrl = game && game.art && (game.art.custom || game.art.icon || game.art.cover);
  const thumb = game
    ? thumbUrl
      ? h("img", { src: thumbUrl, alt: "" })
      : h("div", { class: "thumb", style: `background:${tint(game.title_id)}` })
    : h("div", { class: "thumb" });
  const actions = h("div", { class: "actions" });
  if (event.kind === "new-folder" && event.data.from_version_id) {
    actions.append(h("button", { class: "btn small", type: "button", onclick: () => copyFromAlert(event) }, t("copyProgress")));
  } else if (event.kind === "shrunk" && game) {
    actions.append(
      h("a", { class: "btn small", href: `#/${game.title_id}/${encodeURIComponent(event.set_key)}` }, t("showVersions")),
    );
  }
  actions.append(h("button", { class: "btn small ghost", type: "button", onclick: () => dismiss(event) }, t("dismiss")));
  return h(
    "div",
    { class: `alert${event.kind === "error" ? " error" : ""}` },
    thumb,
    h("div", {}, h("p", {}, event.message), h("span", { class: "when" }, ago(event.at))),
    actions,
  );
}

async function dismiss(event) {
  try {
    await post(`/api/events/${event.id}/dismiss`);
    await Promise.all([loadEvents(), loadGames()]);
  } catch (e) {
    toast(e.message, "bad");
  }
}

async function copyFromAlert(event) {
  try {
    const data = await api(`/api/versions?set=${encodeURIComponent(event.data.from_key)}`);
    const version = data.versions.find((v) => v.id === event.data.from_version_id) || data.versions[0];
    if (!version) throw new Error(t("noKeptVersions"));
    const game = S.games.find((g) => g.title_id === event.title_id) || { name: null, title_id: event.title_id };
    openCopy(version, { data, game, toKind: event.data.to_kind });
  } catch (e) {
    toast(e.message, "bad");
  }
}

/* ------------------------------------------------------------------ the console pill */

function renderConsole() {
  const st = S.status;
  const pill = $("#console");
  const text = $("#console-text");
  if (!st) {
    pill.dataset.state = "error";
    text.textContent = t("cantReach");
    return;
  }
  const backingUp = st.state === "syncing" || st.jobs.some((j) => j.kind === "backup");
  const writing = st.jobs.some((j) => (j.kind === "restore" || j.kind === "copy") && j.apply);
  let state = st.state;
  let label;
  if (writing) { state = "syncing"; label = t("writing"); }
  else if (backingUp) { state = "syncing"; label = t("backingUp"); }
  else if (st.state === "online" && st.last_error) { state = "error"; label = t("backupFailedRetry"); }
  else if (st.state === "online") label = st.protocol === "ttx" ? t("connectedTtx") : t("connectedFtp");
  else if (st.state === "stopped") label = t("stopped");
  else label = t("offline");
  pill.dataset.state = state;
  text.textContent = label;
  const last = st.last_backup ? t("lastBackupAt", when(st.last_backup.finished), ago(st.last_backup.finished)) : t("noBackupYet");
  const error = st.last_error ? t("lastError", st.last_error.message) : "";
  pill.title = `${last}${error}${t("clickToLook")}`;
}

/* ------------------------------------------------------------------ the drawer */

const drawer = $("#drawer");

function extraSubject(key) {
  const row = S.extras.find((x) => x.key === key);
  return row ? { title_id: null, name: row.remote_path, sets: [row], art: {}, artwork_kind: null } : null;
}

function route() {
  const match = location.hash.match(/^#\/(x\/)?([^/]+)(?:\/(.+))?$/);
  if (!match) return closeDrawer(false);
  const subject = match[1] ? extraSubject(decodeURIComponent(match[2])) : S.games.find((g) => g.title_id === match[2]);
  if (!subject) return closeDrawer(false);
  openDrawer(subject, match[3] ? decodeURIComponent(match[3]) : null);
}

const oledKey = (copy) => "oled:" + copy.player;
const isOled = (key) => typeof key === "string" && key.startsWith("oled:");

function openDrawer(game, setKey) {
  const first = !drawer.classList.contains("open");
  S.drawer = game;
  const copies = game.oled || [];
  // The tab asked for, else the newest Switch 2 backup, else the OLED's copies, else the empty folder.
  const keys = [...game.sets.map((s) => s.key), ...copies.map(oledKey)];
  const key = keys.includes(setKey) ? setKey
    : game.sets.find((s) => s.latest)?.key ?? (copies.length ? oledKey(copies[0]) : game.sets[0].key);
  S.tab = key;
  renderDrawerHead(game);
  selectTab(key, false);
  if (first) {
    S.returnFocus = document.activeElement;
    drawer.classList.add("open");
    drawer.setAttribute("aria-hidden", "false");
    drawer.inert = false;
    $("#scrim").hidden = false;
    document.body.style.overflow = "hidden";
    $("#d-close").focus({ preventScroll: true });
  }
}

function closeDrawer(updateUrl = true) {
  if (!drawer.classList.contains("open")) return;
  drawer.classList.remove("open");
  drawer.setAttribute("aria-hidden", "true");
  drawer.inert = true;
  $("#scrim").hidden = true;
  document.body.style.overflow = "";
  S.drawer = S.tab = S.versions = null;
  if (updateUrl && location.hash) history.pushState(null, "", location.pathname + location.search);
  if (S.returnFocus && document.contains(S.returnFocus)) S.returnFocus.focus({ preventScroll: true });
}

function renderDrawerHead(game) {
  $("#d-cover").replaceChildren(cover(game));
  const backdrop = $("#d-backdrop");
  const art = chosenArt(game);
  backdrop.style.background = art ? `center / cover url("${art.url}")` : tint(game.title_id || game.name);
  $("#d-title").textContent = displayName(game);
  const kept = game.sets.reduce((n, s) => n + s.versions, 0) + (game.oled || []).reduce((n, c) => n + c.versions, 0);
  const facts = [game.title_id ? t("titleIdKept", game.title_id, kept) : t("versionsKept", kept)];
  if (game.custom_name && game.found_name && game.found_name !== game.name) facts.push(t("foundName", game.found_name));
  $("#d-id").textContent = facts.join(" · ");
  const isGame = Boolean(game.title_id);
  $("#d-rename").hidden = !isGame;
  $("#d-hide").hidden = !isGame;
  $("#d-hide").textContent = game.hidden ? t("unhide") : t("hide");
  $("#d-cover-change").hidden = !isGame;
  $("#d-cover-reset").hidden = game.artwork_kind !== "custom";

  renderConsoles(game);
  const copies = game.oled || [];
  const tab = (key, label, count) =>
    h(
      "button",
      {
        class: "tab", type: "button", role: "tab", "data-key": key, "aria-selected": String(key === S.tab),
        onclick: () => selectTab(key, true),
      },
      label,
      h("small", {}, count),
    );
  const tabs = $("#d-tabs");
  tabs.hidden = game.sets.length + copies.length < 2;
  tabs.replaceChildren(
    ...game.sets.map((s) => tab(s.key, kindLabel(s.kind), s.versions)),
    ...copies.map((c) => tab(oledKey(c), "OLED · " + c.player, c.versions)),
  );
}

const SOURCES = { Keeper: "sourceKeeper", uNSS: "sourceUnss", JKSV: "sourceJksv" };
const sourceLabel = (source) => (SOURCES[source] ? t(SOURCES[source]) : source);
const OLED_STATES = ["equal", "oled", "switch", "conflict", "initial", "missing", "waiting", "only"];

// Where this game is backed up: the Switch 2, and each OLED profile with its last copy.
function renderConsoles(game) {
  const box = $("#d-consoles");
  box.hidden = !game.title_id;
  if (box.hidden) return box.replaceChildren();
  const row = (name, text, state) =>
    h("div", { class: "c-row" }, h("strong", {}, name), h("span", {}, text), state || null);
  const copies = game.oled || [];
  const onSwitch = game.sets.length
    ? game.switch_at ? t("consoleSaved", when(game.switch_at), ago(game.switch_at)) : t("consoleEmpty")
    : t("consoleAbsent");
  box.replaceChildren(
    row("Switch 2", onSwitch),
    ...(copies.length
      ? copies.map((c) =>
          row(
            "OLED · " + c.player,
            t("consoleSaved", when(c.at), ago(c.at)) + " · " + sourceLabel(c.source),
            h(
              "span",
              { class: "c-state" + (["conflict", "initial", "missing"].includes(c.state) ? " warn" : "") },
              t(OLED_STATES.includes(c.state) ? "oledState_" + c.state : "oledState_only"),
            ),
          ),
        )
      : [row("OLED", t("consoleNoOled"))]),
  );
}

function selectTab(key, updateUrl) {
  const game = S.drawer;
  const set = game.sets.find((s) => s.key === key);
  S.tab = key;
  for (const tab of $("#d-tabs").children) tab.setAttribute("aria-selected", String(tab.dataset.key === key));
  if (isOled(key)) $("#d-path").textContent = t("oledPath", key.slice(5));
  else $("#d-path").textContent = game.sets.length < 2 ? `${kindLabel(set.kind)}: ${set.remote_path}` : set.remote_path;
  if (updateUrl && game.title_id) history.replaceState(null, "", `#/${game.title_id}/${encodeURIComponent(key)}`);
  loadVersions(key);
}

async function loadVersions(key, quiet = false) {
  const list = $("#d-versions");
  if (!quiet) list.replaceChildren(h("li", { class: "empty-note" }, h("span", { class: "spinner" }), t("loadingVersions")));
  if (isOled(key)) return loadOled(key);
  try {
    const data = await api(`/api/versions?set=${encodeURIComponent(key)}`);
    if (S.tab !== key) return;
    S.versions = data;
    renderVersions();
  } catch (e) {
    list.replaceChildren(h("li", { class: "empty-note" }, e.message));
  }
}

// The copies one OLED profile sent, newest first. They can be downloaded; restoring them is the OLED app's job.
async function loadOled(key) {
  const list = $("#d-versions");
  const game = S.drawer;
  try {
    const { items } = await api("/api/console-sync");
    if (S.tab !== key || S.drawer !== game) return;
    const item = items.find((i) => i.title === game.title_id && i.player === key.slice(5));
    const history = item ? item.history : [];
    if (!history.length) return list.replaceChildren(h("li", { class: "empty-note" }, t("emptyFolder")));
    list.replaceChildren(
      ...history.map((v) =>
        h(
          "li",
          { class: "v" },
          h(
            "div",
            { class: "v-row" },
            h(
              "div",
              { class: "v-main" },
              h("div", { class: "v-time" }, when(v.at), h("small", {}, ago(v.at))),
              h("div", { class: "v-facts" }, h("span", { class: "tag" }, sourceLabel(v.source))),
            ),
            h(
              "div",
              { class: "v-actions" },
              h("a", { class: "icon-btn", href: `/api/console-sync/${v.id}.zip`, title: t("downloadZip"), "aria-label": t("downloadZip"), icon: "download" }),
            ),
          ),
        ),
      ),
    );
  } catch (e) {
    list.replaceChildren(h("li", { class: "empty-note" }, e.message));
  }
}

function reasonTag(reason) {
  if (!reason || reason === "sync" || reason === "first" || reason === "changed") return null;
  if (reason === "pre-restore") return h("span", { class: "tag" }, t("preRestore"));
  if (reason === "pre-copy") return h("span", { class: "tag" }, t("preCopy"));
  if (reason.startsWith("restored ")) return h("span", { class: "tag write", title: reason }, t("restored"));
  if (reason.startsWith("copied from ")) {
    return h("span", { class: "tag write", title: reason }, t("copiedFrom", kindLabel(reason.split(" ")[2])));
  }
  return h("span", { class: "tag" }, reason);
}

function keepTag(keep) {
  const kinds = {
    daily: ["keepDaily", "keptAsDaily"],
    weekly: ["keepWeekly", "keptAsWeekly"],
    monthly: ["keepMonthly", "keptAsMonthly"],
  };
  if (keep === "pinned") return h("span", { class: "tag pinned", title: t("pinnedHint") }, t("pinned"));
  if (keep === "expires") return h("span", { class: "tag expire" }, t("expires"));
  if (kinds[keep]) return h("span", { class: "tag", title: t(kinds[keep][1]) }, t(kinds[keep][0]));
  return null;
}

function iconButton(icon, label, onclick, extra = "") {
  return h("button", { class: `icon-btn ${extra}`, type: "button", title: label, "aria-label": label, icon, onclick });
}

function renderVersions() {
  const data = S.versions;
  const list = $("#d-versions");
  if (!data.versions.length) {
    list.replaceChildren(h("li", { class: "empty-note" }, t("emptyFolder")));
    return;
  }
  const open = new Set([...list.querySelectorAll(".v[data-id]")].filter((li) => $(".v-files", li)).map((li) => li.dataset.id));
  const last = data.versions.length - 1;
  list.replaceChildren(
    ...data.versions.map((v, i) => {
      const item = h("li", { class: `v${v.pinned ? " pinned" : ""}`, "data-id": v.id });
      const facts = h(
        "div",
        { class: "v-facts" },
        h("span", {}, t("files", v.files)),
        h("span", {}, size(v.bytes)),
        i < last && v.changed ? h("span", {}, t("changedCount", v.changed)) : null,
        reasonTag(v.reason),
        keepTag(v.keep),
      );
      const pin = iconButton("pin", v.pinned ? t("unpin") : t("pin"), () => togglePin(v), v.pinned ? "on" : "");
      pin.setAttribute("aria-pressed", String(v.pinned));
      const actions = h(
        "div",
        { class: "v-actions" },
        iconButton("files", t("showFiles"), () => toggleFiles(item, v)),
        h("a", { class: "icon-btn", href: `/api/versions/${v.id}/zip`, title: t("downloadZip"), "aria-label": t("downloadZip"), icon: "download" }),
        pin,
        iconButton("note", t("note"), () => openNote(v)),
        data.copy_targets.length ? iconButton("copy", t("copyInto"), () => openCopy(v)) : null,
        iconButton("restore", t("restoreTo"), () => openRestore(v), "write"),
      );
      item.append(
        h(
          "div",
          { class: "v-row" },
          h(
            "div",
            { class: "v-main" },
            h("div", { class: "v-time" }, when(v.captured_at), h("small", {}, ago(v.captured_at))),
            v.note ? h("p", { class: "v-note" }, v.note) : null,
            facts,
          ),
          actions,
        ),
      );
      if (open.has(String(v.id))) toggleFiles(item, v);
      return item;
    }),
  );
}

async function toggleFiles(item, version) {
  const open = $(".v-files", item);
  if (open) return open.remove();
  const box = h("div", { class: "v-files" }, h("span", {}, t("loading")));
  item.append(box);
  try {
    const data = await api(`/api/versions/${version.id}/files`);
    const notes = { added: t("fileNew"), changed: t("fileChanged"), same: "" };
    const rows = data.files.map((f) =>
      h("div", { class: f.state }, h("code", {}, f.path), h("span", {}, notes[f.state] + size(f.size))),
    );
    for (const path of data.removed) rows.push(h("div", { class: "removed" }, h("code", {}, path), h("span", {}, t("fileRemoved"))));
    box.replaceChildren(...rows);
  } catch (e) {
    box.replaceChildren(h("span", {}, e.message));
  }
}

/* ------------------------------------------------------------------ pins, notes, names */

async function togglePin(version) {
  try {
    await post(`/api/versions/${version.id}`, { pinned: !version.pinned });
    toast(version.pinned ? t("unpinnedToast") : t("pinnedToast"));
    await Promise.all([loadVersions(S.tab, true), loadGames()]);
  } catch (e) {
    toast(e.message, "bad");
  }
}

// One text field in the modal: Enter saves, Esc cancels. `extra` is a second button that saves
// nothing (null), for "remove".
function textForm({ title, hint, value, max, placeholder, extra, onsave }) {
  const input = h("input", { type: "text", class: "text", maxlength: max, placeholder: placeholder || null, "aria-label": title });
  input.value = value || "";
  const save = async (text) => {
    try {
      await onsave(text);
      modal.close();
    } catch (e) {
      toast(e.message, "bad");
    }
  };
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); save(input.value.trim()); }
  });
  showModal(
    h("h2", {}, title),
    hint ? h("p", {}, hint) : null,
    input,
    h(
      "div",
      { class: "row" },
      extra ? h("button", { class: "btn ghost push", type: "button", onclick: () => save(null) }, extra) : null,
      closeButton(t("cancel")),
      h("button", { class: "btn", type: "button", onclick: () => save(input.value.trim()) }, t("save")),
    ),
  );
  input.focus();
  input.select();
}

function openNote(version) {
  textForm({
    title: t("noteTitle"),
    hint: t("noteHint"),
    value: version.note,
    max: 200,
    extra: version.note ? t("removeNote") : null,
    onsave: async (text) => {
      await post(`/api/versions/${version.id}`, { note: text || "" });
      toast(t("noteSaved"));
      await Promise.all([loadVersions(S.tab, true), loadGames()]);
    },
  });
}

function openRename() {
  const game = S.drawer;
  if (!game || !game.title_id) return;
  const extra = game.custom_name ? (game.found_name ? t("useFoundName", game.found_name) : t("removeName")) : null;
  textForm({
    title: t("renameTitle", displayName(game)),
    hint: t("renameHint"),
    value: game.name || "",
    placeholder: game.found_name || "",
    max: 120,
    extra,
    onsave: async (text) => {
      if (text === game.name) return; // nothing changed
      await post(`/api/titles/${game.title_id}`, { name: text || null });
      toast(t("renamed"));
      await loadGames();
    },
  });
}

async function setHidden(game, hidden) {
  try {
    await post(`/api/titles/${game.title_id}`, { hidden });
    toast(hidden ? t("hiddenToast", displayName(game)) : t("shownToast"));
    await loadGames();
  } catch (e) {
    toast(e.message, "bad");
  }
}

/* ------------------------------------------------------------------ restore and copy */

const modal = $("#modal");
const modalInner = $("#modal-inner");

function showModal(...content) {
  modalInner.replaceChildren(...content.filter(Boolean));
  if (!modal.open) modal.showModal();
}

const closeButton = (label = t("close")) => h("button", { class: "btn ghost", value: "close" }, label);
const working = (text) => h("p", {}, h("span", { class: "spinner" }), text);

modal.addEventListener("cancel", (event) => {
  if (S.writing) event.preventDefault(); // don't hide a write that is still running
});

async function openRestore(version) {
  const game = S.drawer;
  const title = t("restoreTitle", displayName(game), when(version.captured_at));
  showModal(h("h2", {}, title), working(t("comparing")));
  try {
    const plan = await finish(await post("/api/restore", { version_id: version.id, apply: false }));
    showPlan({ action: "restore", title, plan, body: { version_id: version.id } });
  } catch (e) {
    showModal(h("h2", {}, title), h("p", {}, friendly(e.message)), h("div", { class: "row" }, closeButton()));
  }
}

function openCopy(version, options = {}) {
  const data = options.data || S.versions;
  const game = options.game || S.drawer;
  const source = data.set;
  const title = t("copyTitle", displayName(game));
  const perUser = (kind) => /^(lfs-save|save-lfs)/i.test(kind);
  const target = h(
    "select",
    {},
    ...data.copy_targets.map((x) =>
      h("option", { value: x.kind, selected: x.kind === options.toKind }, kindLabel(x.kind) + (x.exists ? "" : t("newFolder"))),
    ),
  );
  const users = Array.from(new Set([...(data.set_users || []), ...(data.users || [])]));
  const user = h("select", {}, h("option", { value: "" }, t("pickAuto")), ...users.map((u) => h("option", { value: u }, u)));
  const userField = h("label", { class: "field" }, t("consoleUser"), user);
  const sync = () => { userField.hidden = users.length < 2 || !(perUser(target.value) || perUser(source.kind)); };
  target.addEventListener("change", sync);
  sync();

  async function compare() {
    const body = { version_id: version.id, to_kind: target.value, user: userField.hidden ? null : user.value || null };
    showModal(h("h2", {}, title), working(t("comparing")));
    try {
      const plan = await finish(await post("/api/copy", { ...body, apply: false }));
      showPlan({ action: "copy", title, plan, body });
    } catch (e) {
      showModal(h("h2", {}, title), h("p", {}, friendly(e.message)), h("div", { class: "row" }, closeButton()));
    }
  }

  showModal(
    h("h2", {}, title),
    h("p", {}, t("copyIntro", kindLabel(source.kind), when(version.captured_at))),
    h("label", { class: "field" }, t("copyIntoLabel"), target),
    userField,
    h("div", { class: "row" }, closeButton(t("cancel")), h("button", { class: "btn", type: "button", onclick: compare }, t("compare"))),
  );
}

function showPlan({ action, title, plan, body }) {
  const label = kindLabel(plan.target.kind);
  const nothing = !plan.write.length && !plan.extra.length;
  const parts = [h("h2", {}, title)];
  if (nothing) {
    parts.push(h("p", {}, t("nothingToWrite", label)));
    parts.push(h("div", { class: "row" }, closeButton()));
    return showModal(...parts);
  }
  const same = plan.same.length ? t("sameFiles", plan.same.length) : "";
  parts.push(h("p", {}, t("willWrite", plan.write.length, label, plan.target.remote_path, same)));
  if (plan.write.length) {
    parts.push(h("div", { class: "plan" }, ...plan.write.map((p) => h("div", { class: "w" }, h("code", {}, p)))));
  }
  let extra = null;
  if (plan.extra.length) {
    extra = h(
      "select",
      {},
      h("option", { value: "keep" }, t("extraKeep")),
      h("option", { value: "rename" }, t("extraRename")),
      h("option", { value: "delete" }, t("extraDelete")),
    );
    parts.push(
      h("p", {}, t("extraIntro", plan.extra.length)),
      h("div", { class: "plan" }, ...plan.extra.map((p) => h("div", { class: "x" }, h("code", {}, p)))),
      h("label", { class: "field" }, t("extraWhat"), extra),
    );
  }
  parts.push(h("p", {}, t("backedUpFirst")));
  const go = h("button", { class: "btn danger", type: "button" }, action === "restore" ? t("verbRestore") : t("verbCopy"));
  go.addEventListener("click", async () => {
    S.writing = true;
    showModal(h("h2", {}, title), working(t("writingKeepOn")));
    try {
      const done = await finish(await post(`/api/${action}`, { ...body, apply: true, extra: extra ? extra.value : "keep" }));
      S.writing = false;
      modal.close();
      const doneLabel = kindLabel(done.target.kind);
      toast(action === "restore" ? t("doneRestore", done.write.length, doneLabel) : t("doneCopy", done.write.length, doneLabel));
      await refreshAll();
    } catch (e) {
      S.writing = false;
      showModal(h("h2", {}, title), h("p", {}, friendly(e.message)), h("div", { class: "row" }, closeButton()));
    }
  });
  parts.push(h("div", { class: "row" }, closeButton(t("cancel")), go));
  showModal(...parts);
}

/* ------------------------------------------------------------------ downloading many saves */

// The newest version of each chosen game in one zip. The games on the shelf start chosen; hidden
// games, host games and other folders are offered below them.
function openDownload() {
  const keysOf = (sets) => sets.filter((s) => s.latest).map((s) => s.key);
  // Only Switch 2 backups go into this zip. OLED copies are downloaded one by one from the game's page.
  const saved = (g) => keysOf(g.sets).length > 0;
  const main = S.games.filter((g) => saved(g) && onShelf(g)).sort(byName);
  const more = S.games.filter((g) => saved(g) && !onShelf(g)).sort(byName);
  const extras = S.extras.filter((x) => x.latest);
  const boxes = [];
  const counter = h("span", { class: "hint" });
  const go = h("button", { class: "btn", type: "button" }, t("download"));
  const update = () => {
    const n = boxes.filter((b) => b.checked).length;
    counter.textContent = t("chosen", n);
    go.disabled = !n;
  };
  const option = (keys, label, checked, note) => {
    const box = h("input", { type: "checkbox", checked, onchange: update });
    box.keys = keys;
    boxes.push(box);
    return h("label", { class: "pick" }, box, h("span", {}, label), note ? h("small", {}, note) : null);
  };
  const gameOption = (g, checked) =>
    option(keysOf(g.sets), displayName(g), checked, g.hidden ? t("hiddenTag") : g.host_only ? t("kindHost") : null);
  if (!main.length && !more.length && !extras.length) {
    return showModal(h("h2", {}, t("downloadTitle")), h("p", {}, t("firstRun")), h("div", { class: "row" }, closeButton()));
  }
  const list = h(
    "div",
    { class: "picks" },
    ...main.map((g) => gameOption(g, true)),
    more.length || extras.length ? h("p", { class: "picks-head" }, t("moreGames")) : null,
    ...more.map((g) => gameOption(g, false)),
    ...extras.map((x) => option([x.key], x.remote_path, false)),
  );
  const all = (checked) => { for (const box of boxes) box.checked = checked; update(); };
  go.addEventListener("click", () => {
    const keys = boxes.filter((b) => b.checked).flatMap((b) => b.keys);
    if (!keys.length) return;
    const link = h("a", { href: `/api/export?${keys.map((k) => `set=${encodeURIComponent(k)}`).join("&")}`, download: "" });
    document.body.append(link);
    link.click();
    link.remove();
    modal.close();
    toast(t("downloadStarted"));
  });
  showModal(
    h("h2", {}, t("downloadTitle")),
    h("p", {}, t("downloadHint")),
    h(
      "div",
      { class: "row start" },
      h("button", { class: "btn small ghost", type: "button", onclick: () => all(true) }, t("selectAll")),
      h("button", { class: "btn small ghost", type: "button", onclick: () => all(false) }, t("selectNone")),
      counter,
    ),
    list,
    h("div", { class: "row" }, closeButton(t("cancel")), go),
  );
  update();
}

/* ------------------------------------------------------------------ covers set by hand */

async function uploadCover(file) {
  const game = S.drawer;
  if (!game || !game.title_id || !file) return;
  if (!/^image\/(jpeg|png|webp)$/.test(file.type)) return toast(t("coverBadType"), "bad");
  try {
    await api(`/api/artwork/${game.title_id}`, { method: "POST", headers: { "Content-Type": file.type }, body: file });
    toast(t("coverChanged"));
    await loadGames();
  } catch (e) {
    toast(e.message, "bad");
  }
}

async function resetCover() {
  const game = S.drawer;
  try {
    await api(`/api/artwork/${game.title_id}`, { method: "DELETE" });
    toast(t("coverReset"));
    await loadGames();
  } catch (e) {
    toast(e.message, "bad");
  }
}

/* ------------------------------------------------------------------ settings */

function setting(title, hint, control) {
  return h(
    "div",
    { class: "setting" },
    h("div", {}, h("div", { class: "setting-title" }, title), hint ? h("p", { class: "hint" }, hint) : null),
    control,
  );
}

function segmented(name, label, choices, current, onpick) {
  return h(
    "div",
    { class: "segmented", role: "radiogroup", "aria-label": label },
    ...choices.map(([value, text]) =>
      h(
        "label",
        {},
        h("input", { type: "radio", name, value, checked: current === value, onchange: () => onpick(value) }),
        h("span", {}, text),
      ),
    ),
  );
}

const toggle = (label, checked, onchange) =>
  h("input", { type: "checkbox", class: "switch", checked, "aria-label": label, onchange: (e) => onchange(e.target.checked) });

function displaySettings() {
  const hostCount = S.games.filter((g) => g.host_only).length;
  const hidden = S.games.filter((g) => g.hidden).sort(byName);
  return [
    h("h3", { class: "sub" }, t("display")),
    setting(
      t("language"),
      t("languageHint"),
      segmented("language", t("language"), [["en", "English"], ["de", "Deutsch"]], S.prefs.language, (v) => savePrefs({ language: v })),
    ),
    setting(
      t("pictures"),
      t("picturesHint"),
      segmented("art_style", t("pictures"), [["covers", t("gameCases")], ["icons", t("icons")]], S.prefs.art_style, (v) =>
        savePrefs({ art_style: v }),
      ),
    ),
    setting(t("showHosts", hostCount), t("hostsHint"), toggle(t("showHosts", 0), S.prefs.show_hosts, (v) => savePrefs({ show_hosts: v }))),
    hidden.length
      ? h(
          "div",
          { class: "setting stack" },
          h("div", {}, h("div", { class: "setting-title" }, t("hiddenGames")), h("p", { class: "hint" }, t("hiddenHint"))),
          h(
            "ul",
            { class: "hidden-list" },
            ...hidden.map((g) =>
              h(
                "li",
                {},
                h("span", {}, displayName(g)),
                h(
                  "button",
                  { class: "btn small ghost", type: "button", onclick: async () => { await setHidden(g, false); openInfo(); } },
                  t("show"),
                ),
              ),
            ),
          ),
        )
      : null,
  ];
}

function lookupSettings(st) {
  const state = st.title_lookup;
  let line = null;
  if (S.lookingUp) line = h("p", { class: "hint state" }, h("span", { class: "spinner" }), t("lookupRunning"));
  else if (state && state.error) line = h("p", { class: "hint state bad" }, t("lookupFailed", when(state.at), state.error));
  else if (state && state.at) line = h("p", { class: "hint state" }, t("lookupResult", when(state.at), state.named || 0, state.pictures || 0));
  return [
    h("h3", { class: "sub" }, t("names")),
    setting(
      t("lookup"),
      t("lookupHint", st.title_db_host || "TITLE_DB_URL"),
      toggle(t("lookup"), S.prefs.title_lookup, async (on) => {
        if (await savePrefs({ title_lookup: on }) && on) runLookup();
      }),
    ),
    line,
  ];
}

async function runLookup() {
  if (S.lookingUp) return;
  S.lookingUp = true;
  if ($("#info").open) openInfo();
  try {
    const result = await finish(await post("/api/titles/lookup"));
    toast(t("lookupDone", result.named, result.pictures));
    await loadGames();
  } catch (e) {
    toast(e.message, "bad");
  }
  S.lookingUp = false;
  if ($("#info").open) openInfo();
}

// Shows the change at once and keeps it; puts it back if the service refuses it. True if kept.
async function savePrefs(changes) {
  const before = S.prefs;
  S.prefs = { ...S.prefs, ...changes };
  applyPrefs();
  let kept = true;
  try {
    S.prefs = await post("/api/prefs", changes);
  } catch (e) {
    S.prefs = before;
    kept = false;
    toast(t("settingNotSaved", e.message), "bad");
  }
  applyPrefs();
  if ($("#info").open && (!kept || "language" in changes)) openInfo(); // the settings as they are, in their language
  return kept;
}

function applyPrefs() {
  if (S.prefs.language !== LANG) setLanguage(S.prefs.language);
  document.body.classList.toggle("art-icons", squares());
  renderShelf();
  renderAlerts();
  renderConsole();
  if (S.drawer) {
    renderDrawerHead(S.drawer);
    selectTabLabel();
    if (S.versions) renderVersions();
  }
}

// The folder line under the tabs, in the page's language.
function selectTabLabel() {
  if (S.drawer && isOled(S.tab)) $("#d-path").textContent = t("oledPath", S.tab.slice(5));
  const set = S.drawer && S.drawer.sets.find((s) => s.key === S.tab);
  if (set) $("#d-path").textContent = S.drawer.sets.length < 2 ? `${kindLabel(set.kind)}: ${set.remote_path}` : set.remote_path;
}

async function loadPrefs() {
  try {
    S.prefs = await api("/api/prefs");
  } catch { /* keep the defaults */ }
  setLanguage(S.prefs.language);
  document.body.classList.toggle("art-icons", squares());
}

async function openInfo() {
  const dialog = $("#info");
  let st = S.status;
  try { st = await api("/api/status"); } catch { /* show what we have */ }
  if (!st) return toast(t("cantReach"), "bad");
  const notes = st.notifications;
  const recent = S.events.filter((e) => !e.warning).slice(0, 8);
  const test = h("button", { class: "btn", type: "button" }, t("testNotify"));
  test.addEventListener("click", async () => {
    test.disabled = true;
    try {
      const result = await post("/api/notify/test");
      toast(result.ok ? t("testSent") : t("testPartial", result.errors.join("; ")), result.ok ? "" : "bad");
    } catch (e) {
      toast(e.message, "bad");
    }
    test.disabled = false;
  });
  const events = notes.events.map((e) => t(`ev_${e}`)).join(", ");
  const exp = st.export || {};
  const parts = [
    h("h2", { tabindex: "-1", autofocus: true }, t("settings")), // focus starts at the top, not on a choice
    ...displaySettings(),
    ...lookupSettings(st),
    h("h3", { class: "sub" }, t("service")),
    h(
      "dl",
      {},
      h("dt", {}, t("consoleLabel")), h("dd", {}, st.host),
      h("dt", {}, t("lastBackup")),
      h("dd", {}, st.last_backup ? `${when(st.last_backup.finished)}, ${ago(st.last_backup.finished)}` : t("noneYet")),
      h("dt", {}, t("spaceUsed")), h("dd", {}, size(st.stored_bytes)),
      h("dt", {}, t("versionsKeptLabel")), h("dd", {}, t("retention", st.retention)),
      h("dt", {}, t("notifications")),
      h("dd", {}, notes.targets.length ? t("notifyOn", notes.targets.join(", "), events) : t("notifyOff")),
      h("dt", {}, t("zipCopies")), h("dd", {}, exp.dir ? t("zipOn", exp.dir, exp.every_hours, exp.keep) : t("zipOff")),
      h("dt", {}, t("versionLabel")), h("dd", {}, st.version),
    ),
    h("p", { class: "hint" }, t("envHint")),
    recent.length ? h("h3", { class: "sub" }, t("recently")) : null,
    recent.length
      ? h("ul", { class: "activity" }, ...recent.map((e) => h("li", {}, h("span", { class: "when" }, when(e.at)), h("span", {}, e.message))))
      : null,
    h("div", { class: "row" }, notes.targets.length ? test : null, h("button", { class: "btn ghost", value: "close" }, t("close"))),
  ];
  const inner = $("#info-inner");
  const scroll = dialog.open ? inner.scrollTop : 0;
  inner.replaceChildren(...parts.filter(Boolean));
  if (!dialog.open) dialog.showModal();
  else inner.scrollTop = scroll;
}

/* ------------------------------------------------------------------ toasts */

function toast(text, kind = "") {
  const item = h("div", { class: `toast ${kind}`, role: kind === "bad" ? "alert" : "status" }, text);
  $("#toasts").append(item);
  setTimeout(() => item.remove(), kind === "bad" ? 10000 : 5000);
}

/* ------------------------------------------------------------------ loading and polling */

async function loadGames() {
  const data = await api("/api/games");
  S.games = data.games;
  S.extras = data.extras;
  renderShelf();
  if (S.drawer) {
    const fresh = S.drawer.title_id ? S.games.find((g) => g.title_id === S.drawer.title_id) : extraSubject(S.drawer.sets[0].key);
    if (fresh) {
      S.drawer = fresh;
      renderDrawerHead(fresh);
    }
  }
}

async function loadEvents() {
  S.events = (await api("/api/events")).events;
  renderAlerts();
}

async function refreshAll() {
  await Promise.all([loadGames(), loadEvents(), loadStatus(false)]);
  if (S.tab) await loadVersions(S.tab, true);
}

async function loadStatus(follow = true) {
  try {
    S.status = await api("/api/status");
    $("#console-sync").hidden = !S.status.unss_enabled;
  } catch {
    S.status = null;
  }
  renderConsole();
  if (!S.status || !follow) return;
  const run = S.status.last_run;
  const runStamp = run ? `${run.id}:${run.finished}` : null;
  if (S.runStamp !== undefined && runStamp !== S.runStamp && run && run.finished) {
    S.runStamp = runStamp;
    await refreshAll();
  }
  S.runStamp = runStamp;
}

async function backupNow() {
  const button = $("#backup");
  const label = $("span", button);
  button.disabled = true;
  label.textContent = t("backingUp");
  try {
    const job = await post("/api/backup");
    renderConsole();
    const result = await finish(job);
    toast(result.new_versions.length ? t("backedUpNew", result.new_versions.length) : t("backedUpNothing"));
    for (const warning of result.warnings) toast(warning, "warn");
    await refreshAll();
  } catch (e) {
    toast(friendly(e.message), "bad");
  } finally {
    button.disabled = false;
    label.textContent = t("backupNow");
  }
}

async function lookForConsole() {
  try {
    await post("/api/check");
    toast(t("lookingForConsole"));
    for (let i = 0; i < 5; i++) {
      await sleep(1500);
      await loadStatus();
    }
  } catch (e) {
    toast(e.message, "bad");
  }
}

/* ------------------------------------------------------------------ wiring */

function wire() {
  drawer.inert = true;
  $("#backup").addEventListener("click", backupNow);
  $("#console").addEventListener("click", lookForConsole);
  $("#open-info").addEventListener("click", openInfo);
  $("#open-download").addEventListener("click", openDownload);
  $("#d-close").addEventListener("click", () => closeDrawer());
  $("#scrim").addEventListener("click", () => closeDrawer());
  $("#search").addEventListener("input", (e) => {
    S.query = e.target.value.trim().toLowerCase();
    renderShelf();
  });
  $("#d-rename").addEventListener("click", openRename);
  $("#d-hide").addEventListener("click", () => {
    if (S.drawer && S.drawer.title_id) setHidden(S.drawer, !S.drawer.hidden);
  });
  $("#d-cover-change").addEventListener("click", () => $("#d-cover-file").click());
  $("#d-cover-file").addEventListener("change", (e) => {
    uploadCover(e.target.files[0]);
    e.target.value = "";
  });
  $("#d-cover-reset").addEventListener("click", resetCover);

  const head = $(".drawer-head");
  head.addEventListener("dragover", (e) => {
    if (!S.drawer || !S.drawer.title_id) return;
    e.preventDefault();
    $("#d-cover").classList.add("drop");
  });
  head.addEventListener("dragleave", () => $("#d-cover").classList.remove("drop"));
  head.addEventListener("drop", (e) => {
    e.preventDefault();
    $("#d-cover").classList.remove("drop");
    uploadCover(e.dataTransfer.files[0]);
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && drawer.classList.contains("open") && !modal.open && !$("#info").open) closeDrawer();
    if (e.key === "/" && !["INPUT", "SELECT", "TEXTAREA"].includes(document.activeElement.tagName) && !modal.open && !$("#info").open) {
      e.preventDefault();
      $("#search").focus();
    }
  });
  window.addEventListener("hashchange", route);
  setInterval(() => { if (!document.hidden) loadStatus(); }, 5000);
  setInterval(() => { if (!document.hidden) renderShelf(); }, 60000);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) loadStatus(); });
}

async function start() {
  let remembered = "en";
  try { remembered = localStorage.getItem("savekeeper.language") || "en"; } catch { /* private mode */ }
  setLanguage(remembered); // the last choice on this browser, until the service's answer comes
  wire();
  await Promise.all([loadPrefs(), loadStatus()]);
  try {
    await loadGames();
    await loadEvents();
  } catch (e) {
    toast(e.message, "bad");
  }
  route();
}

start();
