"use strict";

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
};

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const plural = (n, word, many = word + "s") => `${n} ${n === 1 ? word : many}`;

const dateShort = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
const dateLong = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" });
const relative = new Intl.RelativeTimeFormat("en", { numeric: "auto" });

function when(iso) {
  const date = new Date(iso);
  return (date.getFullYear() === new Date().getFullYear() ? dateShort : dateLong).format(date);
}

function ago(iso) {
  if (!iso) return "";
  const seconds = (new Date(iso) - Date.now()) / 1000;
  if (Math.abs(seconds) < 60) return "just now";
  const units = [["minute", 60], ["hour", 3600], ["day", 86400], ["week", 604800], ["month", 2629800], ["year", 31557600]];
  let unit = units[0];
  for (const candidate of units) if (Math.abs(seconds) >= candidate[1]) unit = candidate;
  return relative.format(Math.round(seconds / unit[1]), unit[0]);
}

function size(bytes) {
  if (bytes == null) return "";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let n = bytes;
  let i = 0;
  while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
  return `${i === 0 || n >= 10 ? Math.round(n) : n.toFixed(1)} ${units[i]}`;
}

function hash(text) {
  let x = 2166136261;
  for (const ch of text) { x ^= ch.charCodeAt(0); x = Math.imul(x, 16777619); }
  return x >>> 0;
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
  if (/reach|refused|timed? ?out|unreachable|no route|connect/i.test(message)) {
    return `The console can't be reached. Switch on FTP in nx2-flow or open its Transfer screen, then try again. (${message})`;
  }
  if (/busy|another|running/i.test(message)) {
    return `Another backup, restore or copy is running. Try again when it has finished. (${message})`;
  }
  return message;
}

/* ------------------------------------------------------------------ state */

const S = {
  prefs: { art_style: "covers", show_hosts: false }, // /api/prefs: how the page looks
  games: [],
  extras: [],
  events: [],
  status: null,
  query: "",
  drawer: null, // the game (or other folder) shown in the drawer
  tab: null, // the save folder shown in it
  versions: null, // /api/versions for that folder
  runStamp: undefined,
  writing: false,
  returnFocus: null,
};

const displayName = (game) => game.name || `Unknown game ${game.title_id || ""}`.trim();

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

const squares = () => S.prefs.art_style === "icons";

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
  const label = active ? `Changed on ${plural(active, "day")} of the last 30` : "No changes in the last 30 days";
  const strip = h("div", { class: "days", title: label, role: "img", "aria-label": label });
  for (const count of counts) strip.append(h("i", { class: count ? (count > 1 ? "on many" : "on") : null }));
  return strip;
}

function card(game, small) {
  const art = cover(game);
  if (game.warnings) art.append(h("span", { class: "badge", title: plural(game.warnings, "warning") }, game.warnings));
  return h(
    "a",
    { class: "game", href: `#/${game.title_id}`, "data-tid": game.title_id },
    art,
    h("h3", {}, displayName(game)),
    game.last_change && h("p", { class: "when" }, `Changed ${ago(game.last_change)}`),
    !small && days(game.activity),
  );
}

function matches(game) {
  const q = S.query;
  return !q || (game.name || "").toLowerCase().includes(q) || (game.title_id || "").includes(q);
}

function renderShelf() {
  // Host games (nx2-flow's copies of the saves of the installed games it borrows) are backed up
  // like the others, but only shown when the settings say so.
  const games = S.games.filter((g) => matches(g) && (S.prefs.show_hosts || !g.host_only));
  const main = games.filter((g) => !g.empty && !g.host_only);
  const hosts = games.filter((g) => !g.empty && g.host_only);
  const empty = games.filter((g) => g.empty);
  const extras = S.extras.filter((x) => !S.query || x.remote_path.toLowerCase().includes(S.query));
  const hiddenHosts = !S.prefs.show_hosts && S.games.some((g) => g.host_only);

  const shelf = $("#shelf");
  if (main.length) shelf.replaceChildren(...main.map((g) => card(g)));
  else if (S.query) shelf.replaceChildren(h("p", { class: "first-run" }, `No game matches “${S.query}”.`));
  else if (hiddenHosts && !hosts.length && !empty.length && !extras.length) {
    shelf.replaceChildren(
      h("p", { class: "first-run" }, "So far only host games are backed up. Settings › Show host games shows them."),
    );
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
    actions.append(h("button", { class: "btn small", type: "button", onclick: () => copyFromAlert(event) }, "Copy progress"));
  } else if (event.kind === "shrunk" && game) {
    actions.append(
      h("a", { class: "btn small", href: `#/${game.title_id}/${encodeURIComponent(event.set_key)}` }, "Show versions"),
    );
  }
  actions.append(h("button", { class: "btn small ghost", type: "button", onclick: () => dismiss(event) }, "Dismiss"));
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
    if (!version) throw new Error("That save folder has no kept versions any more.");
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
    text.textContent = "Can't reach savekeeper";
    return;
  }
  const backingUp = st.state === "syncing" || st.jobs.some((j) => j.kind === "backup");
  const writing = st.jobs.some((j) => (j.kind === "restore" || j.kind === "copy") && j.apply);
  let state = st.state;
  let label;
  if (writing) { state = "syncing"; label = "Writing to the console…"; }
  else if (backingUp) { state = "syncing"; label = "Backing up…"; }
  else if (st.state === "online" && st.last_error) { state = "error"; label = "Backup failed, trying again soon"; }
  else if (st.state === "online") label = st.protocol === "ttx" ? "Console connected (Transfer screen)" : "Console connected (FTP)";
  else if (st.state === "stopped") label = "Service stopped";
  else label = "Console offline";
  pill.dataset.state = state;
  text.textContent = label;
  const last = st.last_backup ? `Last backup ${when(st.last_backup.finished)}, ${ago(st.last_backup.finished)}.` : "No backup yet.";
  const error = st.last_error ? ` Last error: ${st.last_error.message}.` : "";
  pill.title = `${last}${error} Click to look for the console now.`;
}

/* ------------------------------------------------------------------ the drawer */

const drawer = $("#drawer");

function route() {
  const match = location.hash.match(/^#\/(x\/)?([^/]+)(?:\/(.+))?$/);
  if (!match) return closeDrawer(false);
  let subject;
  if (match[1]) {
    const key = decodeURIComponent(match[2]);
    const row = S.extras.find((x) => x.key === key);
    if (row) subject = { title_id: null, name: row.remote_path, sets: [row], artwork: null };
  } else {
    subject = S.games.find((g) => g.title_id === match[2]);
  }
  if (!subject) return closeDrawer(false);
  openDrawer(subject, match[3] ? decodeURIComponent(match[3]) : null);
}

function openDrawer(game, setKey) {
  const first = !drawer.classList.contains("open");
  S.drawer = game;
  const set = game.sets.find((s) => s.key === setKey) || game.sets.find((s) => s.latest) || game.sets[0];
  renderDrawerHead(game);
  selectTab(set.key, false);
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
  const kept = game.sets.reduce((n, s) => n + s.versions, 0);
  $("#d-id").textContent = game.title_id ? `Title ID ${game.title_id}, ${plural(kept, "version")} kept` : plural(kept, "version") + " kept";
  $("#d-cover-change").hidden = !game.title_id;
  $("#d-cover-reset").hidden = game.artwork_kind !== "custom";

  const tabs = $("#d-tabs");
  tabs.hidden = game.sets.length < 2;
  tabs.replaceChildren(
    ...game.sets.map((s) =>
      h(
        "button",
        { class: "tab", type: "button", role: "tab", "data-key": s.key, onclick: () => selectTab(s.key, true) },
        s.label,
        h("small", {}, s.versions),
      ),
    ),
  );
}

function selectTab(key, updateUrl) {
  const game = S.drawer;
  const set = game.sets.find((s) => s.key === key);
  S.tab = key;
  for (const tab of $("#d-tabs").children) tab.setAttribute("aria-selected", String(tab.dataset.key === key));
  $("#d-path").textContent = game.sets.length < 2 ? `${set.label}: ${set.remote_path}` : set.remote_path;
  if (updateUrl && game.title_id) history.replaceState(null, "", `#/${game.title_id}/${encodeURIComponent(key)}`);
  loadVersions(key);
}

async function loadVersions(key, quiet = false) {
  const list = $("#d-versions");
  if (!quiet) list.replaceChildren(h("li", { class: "empty-note" }, h("span", { class: "spinner" }), "Loading versions…"));
  try {
    const data = await api(`/api/versions?set=${encodeURIComponent(key)}`);
    if (S.tab !== key) return;
    S.versions = data;
    renderVersions();
  } catch (e) {
    list.replaceChildren(h("li", { class: "empty-note" }, e.message));
  }
}

const REASONS = {
  "pre-restore": ["Taken before a restore", ""],
  "pre-copy": ["Taken before a copy", ""],
};

function reasonTag(reason) {
  if (!reason || reason === "sync" || reason === "first" || reason === "changed") return null;
  if (REASONS[reason]) return h("span", { class: "tag" }, REASONS[reason][0]);
  if (reason.startsWith("restored ")) return h("span", { class: "tag write", title: reason }, "Restored");
  if (reason.startsWith("copied from ")) return h("span", { class: "tag write", title: reason }, `Copied from ${reason.split(" ")[2]}`);
  return h("span", { class: "tag" }, reason);
}

function keepTag(keep) {
  const kinds = { daily: "the day's last", weekly: "the week's last", monthly: "the month's last" };
  if (keep === "expires") return h("span", { class: "tag expire" }, "Removed at the next cleanup");
  if (kinds[keep]) return h("span", { class: "tag", title: `Kept as ${kinds[keep]} version` }, keep[0].toUpperCase() + keep.slice(1));
  return null;
}

function iconButton(icon, label, onclick, extra = "") {
  return h("button", { class: `icon-btn ${extra}`, type: "button", title: label, "aria-label": label, icon, onclick });
}

function renderVersions() {
  const data = S.versions;
  const list = $("#d-versions");
  if (!data.versions.length) {
    list.replaceChildren(
      h("li", { class: "empty-note" }, "This folder is empty on the console, so there is nothing to keep yet."),
    );
    return;
  }
  const last = data.versions.length - 1;
  list.replaceChildren(
    ...data.versions.map((v, i) => {
      const item = h("li", { class: "v" });
      const facts = h(
        "div",
        { class: "v-facts" },
        h("span", {}, plural(v.files, "file")),
        h("span", {}, size(v.bytes)),
        i < last && v.changed ? h("span", {}, `${v.changed} changed`) : null,
        reasonTag(v.reason),
        keepTag(v.keep),
      );
      const actions = h(
        "div",
        { class: "v-actions" },
        iconButton("files", "Show the files", () => toggleFiles(item, v)),
        h("a", {
          class: "icon-btn",
          href: `/api/versions/${v.id}/zip`,
          title: "Download as zip",
          "aria-label": "Download as zip",
          icon: "download",
        }),
        data.copy_targets.length ? iconButton("copy", "Copy into another save folder", () => openCopy(v)) : null,
        iconButton("restore", "Restore to the console", () => openRestore(v), "write"),
      );
      item.append(
        h(
          "div",
          { class: "v-row" },
          h("div", { class: "v-main" }, h("div", { class: "v-time" }, when(v.captured_at), h("small", {}, ago(v.captured_at))), facts),
          actions,
        ),
      );
      return item;
    }),
  );
}

async function toggleFiles(item, version) {
  const open = $(".v-files", item);
  if (open) return open.remove();
  const box = h("div", { class: "v-files" }, h("span", {}, "Loading…"));
  item.append(box);
  try {
    const data = await api(`/api/versions/${version.id}/files`);
    const notes = { added: "new, ", changed: "changed, ", same: "" };
    const rows = data.files.map((f) =>
      h("div", { class: f.state }, h("code", {}, f.path), h("span", {}, notes[f.state] + size(f.size))),
    );
    for (const path of data.removed) rows.push(h("div", { class: "removed" }, h("code", {}, path), h("span", {}, "removed")));
    box.replaceChildren(...rows);
  } catch (e) {
    box.replaceChildren(h("span", {}, e.message));
  }
}

/* ------------------------------------------------------------------ restore and copy */

const modal = $("#modal");
const modalInner = $("#modal-inner");

function showModal(...content) {
  modalInner.replaceChildren(...content.filter(Boolean));
  if (!modal.open) modal.showModal();
}

const closeButton = (label = "Close") => h("button", { class: "btn ghost", value: "close" }, label);
const working = (text) => h("p", {}, h("span", { class: "spinner" }), text);

modal.addEventListener("cancel", (event) => {
  if (S.writing) event.preventDefault(); // don't hide a write that is still running
});

async function openRestore(version) {
  const game = S.drawer;
  const title = `Restore ${displayName(game)} to ${when(version.captured_at)}`;
  showModal(h("h2", {}, title), working("Comparing with the console…"));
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
  const title = `Copy ${displayName(game)} progress`;
  const perUser = (kind) => /^(lfs-save|save-lfs)/i.test(kind);
  const target = h(
    "select",
    {},
    ...data.copy_targets.map((t) =>
      h("option", { value: t.kind, selected: t.kind === options.toKind }, t.label + (t.exists ? "" : " (new folder)")),
    ),
  );
  const users = Array.from(new Set([...(data.set_users || []), ...(data.users || [])]));
  const user = h("select", {}, h("option", { value: "" }, "Pick automatically"), ...users.map((u) => h("option", { value: u }, u)));
  const userField = h("label", { class: "field" }, "Console user", user);
  const sync = () => { userField.hidden = users.length < 2 || !(perUser(target.value) || perUser(source.kind)); };
  target.addEventListener("change", sync);
  sync();

  async function compare() {
    const body = { version_id: version.id, to_kind: target.value, user: userField.hidden ? null : user.value || null };
    showModal(h("h2", {}, title), working("Comparing with the console…"));
    try {
      const plan = await finish(await post("/api/copy", { ...body, apply: false }));
      showPlan({ action: "copy", title, plan, body });
    } catch (e) {
      showModal(h("h2", {}, title), h("p", {}, friendly(e.message)), h("div", { class: "row" }, closeButton()));
    }
  }

  showModal(
    h("h2", {}, title),
    h(
      "p",
      {},
      `Put the ${source.label} save from ${when(version.captured_at)} into another save folder of this game. ` +
        "Use it when a game starts from the beginning after you switch between the game loader and LayeredFS.",
    ),
    h("label", { class: "field" }, "Copy into", target),
    userField,
    h("div", { class: "row" }, closeButton("Cancel"), h("button", { class: "btn", type: "button", onclick: compare }, "Compare")),
  );
}

function showPlan({ action, title, plan, body }) {
  const verb = action === "restore" ? "Restore" : "Copy";
  const nothing = !plan.write.length && !plan.extra.length;
  const parts = [h("h2", {}, title)];
  if (nothing) {
    parts.push(h("p", {}, `${plan.target.label} on the console already holds exactly this. Nothing needs to be written.`));
    parts.push(h("div", { class: "row" }, closeButton()));
    return showModal(...parts);
  }
  const same = plan.same.length ? ` ${plural(plan.same.length, "file is", "files are")} already the same.` : "";
  parts.push(
    h("p", {}, `${plural(plan.write.length, "file")} will be written to ${plan.target.label} (${plan.target.remote_path}).${same}`),
  );
  if (plan.write.length) {
    parts.push(h("div", { class: "plan" }, ...plan.write.map((p) => h("div", { class: "w" }, h("code", {}, p)))));
  }
  let extra = null;
  if (plan.extra.length) {
    extra = h(
      "select",
      {},
      h("option", { value: "keep" }, "Leave them as they are"),
      h("option", { value: "rename" }, "Rename them (they get .savekeeper-… added)"),
      h("option", { value: "delete" }, "Delete them"),
    );
    parts.push(
      h("p", {}, `${plural(plan.extra.length, "file")} on the console ${plan.extra.length === 1 ? "isn't" : "aren't"} part of this version:`),
      h("div", { class: "plan" }, ...plan.extra.map((p) => h("div", { class: "x" }, h("code", {}, p)))),
      h("label", { class: "field" }, "What to do with them", extra),
    );
  }
  parts.push(h("p", {}, "What is on the console now is backed up first, so you can undo this."));
  const go = h("button", { class: "btn danger", type: "button" }, verb);
  go.addEventListener("click", async () => {
    S.writing = true;
    showModal(h("h2", {}, title), working("Writing to the console… Keep it switched on until this finishes."));
    try {
      const done = await finish(await post(`/api/${action}`, { ...body, apply: true, extra: extra ? extra.value : "keep" }));
      S.writing = false;
      modal.close();
      toast(`${action === "restore" ? "Restored" : "Copied"}: ${plural(done.write.length, "file")} written to ${done.target.label}.`);
      await refreshAll();
    } catch (e) {
      S.writing = false;
      showModal(h("h2", {}, title), h("p", {}, friendly(e.message)), h("div", { class: "row" }, closeButton()));
    }
  });
  parts.push(h("div", { class: "row" }, closeButton("Cancel"), go));
  showModal(...parts);
}

/* ------------------------------------------------------------------ covers set by hand */

async function uploadCover(file) {
  const game = S.drawer;
  if (!game || !game.title_id || !file) return;
  if (!/^image\/(jpeg|png|webp)$/.test(file.type)) return toast("Use a JPEG, PNG or WebP picture.", "bad");
  try {
    await api(`/api/artwork/${game.title_id}`, { method: "POST", headers: { "Content-Type": file.type }, body: file });
    toast("Cover changed.");
    await loadGames();
  } catch (e) {
    toast(e.message, "bad");
  }
}

async function resetCover() {
  const game = S.drawer;
  try {
    await api(`/api/artwork/${game.title_id}`, { method: "DELETE" });
    toast("Using the console's cover again.");
    await loadGames();
  } catch (e) {
    toast(e.message, "bad");
  }
}

/* ------------------------------------------------------------------ settings and activity */

function setting(title, hint, control) {
  return h(
    "div",
    { class: "setting" },
    h("div", {}, h("div", { class: "setting-title" }, title), hint ? h("p", { class: "hint" }, hint) : null),
    control,
  );
}

function displaySettings() {
  const style = h(
    "div",
    { class: "segmented", role: "radiogroup", "aria-label": "Pictures" },
    ...[["covers", "Game cases"], ["icons", "Icons"]].map(([value, label]) =>
      h(
        "label",
        {},
        h("input", {
          type: "radio", name: "art_style", value, checked: S.prefs.art_style === value,
          onchange: () => savePrefs({ art_style: value }),
        }),
        h("span", {}, label),
      ),
    ),
  );
  const hostCount = S.games.filter((g) => g.host_only).length;
  const hosts = h("input", {
    type: "checkbox", class: "switch", checked: S.prefs.show_hosts, "aria-label": "Show host games",
    onchange: (e) => savePrefs({ show_hosts: e.target.checked }),
  });
  return [
    h("h3", { class: "sub" }, "Display"),
    setting(
      "Pictures",
      "Game cases: each game's cover, or its icon where it has none. Icons: square tiles like the console's menu, with the cover where a game has no icon.",
      style,
    ),
    setting(
      hostCount ? `Show host games (${hostCount})` : "Show host games",
      "Copies nx2-flow made of the saves of the installed games it borrows to run others. What you play in those games from the console's menu is kept in the console's own memory, not here. They are backed up either way; INCLUDE_DONOR_SAVES=false stops that.",
      hosts,
    ),
  ];
}

async function savePrefs(changes) {
  const before = S.prefs;
  S.prefs = { ...S.prefs, ...changes };
  applyPrefs();
  try {
    S.prefs = await post("/api/prefs", changes);
  } catch (e) {
    S.prefs = before;
    toast(`The setting wasn't saved: ${e.message}`, "bad");
    if ($("#info").open) openInfo(); // show the settings as they are
  }
  applyPrefs();
}

function applyPrefs() {
  document.body.classList.toggle("art-icons", squares());
  renderShelf();
  renderAlerts();
  if (S.drawer) {
    renderDrawerHead(S.drawer);
    for (const tab of $("#d-tabs").children) tab.setAttribute("aria-selected", String(tab.dataset.key === S.tab));
  }
}

async function loadPrefs() {
  try {
    S.prefs = await api("/api/prefs");
  } catch { /* keep the defaults */ }
  document.body.classList.toggle("art-icons", squares());
}

async function openInfo() {
  const dialog = $("#info");
  let st = S.status;
  try { st = await api("/api/status"); } catch { /* show what we have */ }
  if (!st) return toast("Can't reach savekeeper.", "bad");
  const notes = st.notifications;
  const recent = S.events.filter((e) => !e.warning).slice(0, 8);
  const test = h("button", { class: "btn", type: "button" }, "Send a test notification");
  test.addEventListener("click", async () => {
    test.disabled = true;
    try {
      const result = await post("/api/notify/test");
      toast(result.ok ? "Test notification sent." : `Not every notification went out: ${result.errors.join("; ")}`, result.ok ? "" : "bad");
    } catch (e) {
      toast(e.message, "bad");
    }
    test.disabled = false;
  });
  const parts = [
    h("h2", { tabindex: "-1", autofocus: true }, "Settings"), // focus starts at the top, not on a choice
    ...displaySettings(),
    h("h3", { class: "sub" }, "Service"),
    h(
      "dl",
      {},
      h("dt", {}, "Console"), h("dd", {}, st.host),
      h("dt", {}, "Last backup"), h("dd", {}, st.last_backup ? `${when(st.last_backup.finished)}, ${ago(st.last_backup.finished)}` : "None yet"),
      h("dt", {}, "Space used"), h("dd", {}, size(st.stored_bytes)),
      h("dt", {}, "Versions kept"), h("dd", {}, st.retention.summary),
      h("dt", {}, "Notifications"),
      h("dd", {}, notes.targets.length ? `${notes.targets.join(", ")}, for ${notes.events.join(", ")}` : "Off: set NOTIFY_URLS to get them"),
      h("dt", {}, "Version"), h("dd", {}, st.version),
    ),
    h("p", { class: "hint" }, "Change these in the container's settings (KEEP_ALL_DAYS, NOTIFY_URLS and so on); they apply after a restart."),
    recent.length ? h("h3", { class: "sub" }, "Recently") : null,
    recent.length
      ? h("ul", { class: "activity" }, ...recent.map((e) => h("li", {}, h("span", { class: "when" }, when(e.at)), h("span", {}, e.message))))
      : null,
    h("div", { class: "row" }, notes.targets.length ? test : null, h("button", { class: "btn ghost", value: "close" }, "Close")),
  ];
  $("#info-inner").replaceChildren(...parts.filter(Boolean));
  if (!dialog.open) dialog.showModal();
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
    const fresh = S.drawer.title_id
      ? S.games.find((g) => g.title_id === S.drawer.title_id)
      : (() => {
          const row = S.extras.find((x) => x.key === S.drawer.sets[0].key);
          return row && { title_id: null, name: row.remote_path, sets: [row], artwork: null };
        })();
    if (fresh) {
      S.drawer = fresh;
      renderDrawerHead(fresh);
      for (const tab of $("#d-tabs").children) tab.setAttribute("aria-selected", String(tab.dataset.key === S.tab));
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
  } catch {
    S.status = null;
  }
  renderConsole();
  if (!S.status || !follow) return;
  const run = S.status.last_run;
  const stamp = run ? `${run.id}:${run.finished}` : null;
  if (S.runStamp !== undefined && stamp !== S.runStamp && run && run.finished) {
    S.runStamp = stamp;
    await refreshAll();
  }
  S.runStamp = stamp;
}

async function backupNow() {
  const button = $("#backup");
  const label = $("span", button);
  button.disabled = true;
  label.textContent = "Backing up…";
  try {
    const job = await post("/api/backup");
    renderConsole();
    const result = await finish(job);
    toast(
      result.new_versions.length
        ? `Backed up: ${plural(result.new_versions.length, "new version")}.`
        : "Backed up: nothing changed since the last backup.",
    );
    for (const warning of result.warnings) toast(warning, "warn");
    await refreshAll();
  } catch (e) {
    toast(friendly(e.message), "bad");
  } finally {
    button.disabled = false;
    label.textContent = "Back up now";
  }
}

async function lookForConsole() {
  try {
    await post("/api/check");
    toast("Looking for the console…");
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
  $("#d-close").addEventListener("click", () => closeDrawer());
  $("#scrim").addEventListener("click", () => closeDrawer());
  $("#search").addEventListener("input", (e) => {
    S.query = e.target.value.trim().toLowerCase();
    renderShelf();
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
    if (e.key === "/" && document.activeElement.tagName !== "INPUT" && !modal.open) {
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
