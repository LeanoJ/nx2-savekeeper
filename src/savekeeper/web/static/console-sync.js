"use strict";

(() => {
  const panel = $("#console-sync"), dialog = $("#sync-dialog"), apiRoot = "/api/console-sync";
  const list = $("#sync-list"), message = $("#sync-message");
  const headers = { "X-Savekeeper": "sync" };
  const labels = () => ({
    initial: t("syncInitial"), conflict: t("syncConflict"), missing: t("syncMissing"),
    oled: t("syncOledChanged"), switch: t("syncSwitchChanged"), equal: t("syncEqual"),
  });
  const button = (text, fn, style = "") => h("button", {type: "button", class: "btn small " + style, onclick: fn}, text);
  const field = (name, input) => h("label", {class: "field"}, name, input);
  const nameOf = item => (item.name || item.title) + " · " + item.player;
  let busy = false;

  function modal(title, content, ok, run, danger = false) {
    const error = h("p", {class: "sync-warn", role: "alert"});
    const close = button(run ? t("cancel") : t("close"), () => dialog.close());
    const apply = run && button(ok, async () => {
      busy = true;
      apply.disabled = close.disabled = true;
      error.textContent = t("syncWorking");
      try {
        await run();
        dialog.close();
        await refresh();
        await loadGames();
      } catch (e) {
        error.textContent = friendly(e.message);
      } finally {
        busy = false;
        apply.disabled = close.disabled = false;
      }
    }, danger ? "danger" : "primary");
    $(".modal-inner", dialog).replaceChildren(h("h2", {}, title), ...content, error,
      h("div", {class: "row"}, close, apply));
    dialog.showModal();
  }
  dialog.oncancel = e => { if (busy) e.preventDefault(); };

  async function act(item, action, extra = {}) {
    const body = {player: item.player, title: item.title, token: item.link?.token, action, ...extra};
    await finish(await api(apiRoot, {method: "POST", headers: {...headers, "Content-Type": "application/json"},
      body: JSON.stringify(body)}));
  }

  $("#sync-import").onclick = () => {
    const user = h("input", {maxlength: 32, placeholder: t("syncNickname")});
    const title = h("input", {maxlength: 16, placeholder: "0100…", spellcheck: "false"});
    const file = h("input", {type: "file", accept: ".zip"});
    modal(t("syncImportTitle"), [
      h("p", {}, t("syncImportHint")),
      field(t("syncProfile"), user), field(t("syncTitleId"), title), field("JKSV ZIP", file),
    ], t("syncImport"), async () => {
      if (!user.value || !/^[a-f0-9]{16}$/i.test(title.value) || !file.files.length) throw Error(t("syncFill"));
      const query = new URLSearchParams({player: user.value, title: title.value});
      await api(apiRoot + "/import?" + query, {method: "POST", headers, body: file.files[0]});
    });
  };

  function editProfile(item, profiles) {
    const choices = h("select", {}, h("option", {value: ""}, t("profileOff")),
      profiles.filter(p => !p.owner || p.owner === item.player).map(p =>
        h("option", {value: p.uid, selected: p.uid === item.uid},
          p.uid.slice(-8) + " · " + p.titles.slice(0, 3).join(", "))));
    if (!item.uid) {
      // Do not guess from a single available folder or a similar display name.
      choices.value = "";
    }
    const uid = h("code", {});
    choices.onchange = () => { uid.textContent = choices.value; };
    choices.onchange();
    const agree = h("input", {type: "checkbox"});
    modal(t("profileTitle") + item.player, [
      h("p", {}, t("profileHint")), field("Switch 2 · LayeredFS", choices), uid,
      h("label", {}, agree, t("profileAgree")),
    ], t("save"), () => {
      if (!agree.checked) throw Error(t("syncCheck"));
      return act(item, "profile", {uid: choices.value, confirm: true});
    });
  }

  function closedSync() {
    modal(t("syncClosed"), [h("p", {}, t("syncClosedHint"))], t("syncClosedConfirm"),
      async () => finish(await api("/api/sync-closed", {method: "POST",
        headers: {...headers, "Content-Type": "application/json"}, body: JSON.stringify({closed: true})})));
  }

  function pair(item) {
    const choices = h("select", {}, h("option", {value: ""}, t("syncSelect")),
      item.targets.map((t, i) => h("option", {value: String(i)}, t.label)));
    modal(t("syncLinkTitle") + nameOf(item), [
      h("p", {}, t("syncConfirmProfile")),
      h("code", {}, item.title), field(t("syncFolder"), choices),
      h("p", {}, t("syncLinkHint")),
    ], t("syncLink"), () => {
      const target = item.targets[choices.value];
      if (!target) throw Error(t("syncSelectFirst"));
      return act(item, "pair", target);
    });
  }

  function history(item) {
    modal(t("syncHistory") + nameOf(item), [
      h("p", {}, t("syncHistoryHint")),
      h("div", {class: "sync-history"}, item.history.map(v => h("p", {},
        when(v.at) + " · " + v.source + " · " + v.digest.slice(0, 10) + "  ",
        h("a", {href: apiRoot + "/" + v.id + ".zip"}, "ZIP"), "  ",
        h("a", {href: apiRoot + "/" + v.id + ".sar"}, "SAR")))),
    ]);
  }

  function transfer(item, toOLED) {
    const l = item.link, resolve = ["initial", "conflict"].includes(l.state);
    const add = toOLED ? l.switch_only : l.oled_only;
    const del = toOLED ? l.oled_only : l.switch_only;
    const agree = h("input", {type: "checkbox"});
    modal(toOLED ? "Switch 2 → OLED" : "OLED → Switch 2", [
      h("strong", {}, nameOf(item)), h("code", {}, l.key + "/" + l.prefix),
      h("p", {class: "sync-warn"}, resolve ? t("syncDifferent") : t("syncReplace")),
      h("p", {}, toOLED
        ? t("syncOledHint")
        : t("syncSwitchHint")),
      h("strong", {}, t("syncDiff", l.changed.length, add.length, del.length)),
      h("div", {class: "plan"}, [l.changed, add, del].flatMap((a, i) =>
        a.map(p => h("code", {}, ["~ ", "+ ", "− "][i] + p)))),
      h("label", {}, agree, t("syncAgree")),
    ], toOLED ? t("syncAllow") : t("syncWrite"), () => {
      if (!agree.checked) throw Error(t("syncCheck"));
      return act(item, toOLED ? "to-oled" : "to-switch", {confirm: true, resolve});
    }, true);
  }

  function row(item) {
    const l = item.link, v = item.history[0];
    const actions = [button(t("syncBackups"), () => history(item)),
      button(t("rename"), () => textForm({
        title: t("renameTitle", item.name || item.title),
        hint: t("renameHint"), value: item.name, max: 120,
        extra: item.custom_name ? t("removeName") : null,
        onsave: async (name) => {
          if (name === item.name) return;
          await post("/api/titles/" + item.title, {name: name || null});
          await Promise.all([loadGames(), refresh()]);
        },
      }))];
    if (item.uid || item.excluded) {
      const label = t(item.excluded ? "profileInclude" : "profileExclude");
      actions.push(button(label, () => modal(label, [h("p", {}, nameOf(item))], label,
        () => act(item, "exclude", {exclude: !item.excluded, confirm: true}))));
    }
    // A game the Switch 2 doesn't have at all is only backed up. That is no fault.
    let status = t(item.on_switch === false ? "syncOnlyOled" : "syncWaiting");
    if (!l && item.targets.length) {
      status = t("syncUnlinked");
      actions.push(button(t("syncLinkSlot"), () => pair(item), "primary"));
    }
    if (l) {
      status = labels()[l.state];
      if (l.delivered) status = t("syncDelivered");
      else if (l.expires) {
        status = t("syncDeadline") + when(l.expires * 1000);
        actions.push(button(t("syncRevoke"), () => modal(t("syncRevokeTitle"), [h("p", {}, nameOf(item))],
          t("syncRevoke"), () => act(item, "cancel"))));
      }
      if (!l.expires || l.delivered) {
        if (["initial", "conflict", "oled"].includes(l.state)) actions.push(button(t("syncToSwitch"), () => transfer(item, false)));
        if (["initial", "conflict", "switch"].includes(l.state)) {
          if (v.source === "uNSS") actions.push(button(t("syncToOled"), () => transfer(item, true)));
          else status += t(v.source === "Keeper" ? "keeperPullHint" : "syncPushHint");
        }
      }
      if (!item.excluded && (l.auto || l.state === "equal")) {
        actions.push(button(l.auto ? t("syncAutoOn") : t("syncEnableAuto"), () => modal(l.auto ? t("syncAutoOffTitle") : t("syncAutoOnTitle"), [
          h("strong", {}, nameOf(item)), h("code", {}, l.key + "/" + l.prefix),
          h("p", {}, l.auto ? t("syncAutoOffHint") :
            t(v.source === "Keeper" ? "keeperAutoHint" : "syncAutoHint")),
        ], l.auto ? t("syncDisable") : t("syncEnableSlot"), () => act(item, "auto", {enable: !l.auto, confirm: true}), !l.auto)));
      }
      actions.push(button(t("syncUnlink"), () => modal(t("syncUnlinkTitle"), [h("p", {}, nameOf(item) + t("syncUnlinkHint"))],
        t("syncUnlink"), () => act(item, "unpair"))));
    }
    return h("article", {class: "sync-game"},
      h("div", {}, h("strong", {}, nameOf(item)),
        h("small", {}, "OLED · " + when(v.at) + " · " + v.source + (item.switch_at ? "   /   Switch 2 · " + when(item.switch_at) : "")),
        h("small", {}, l ? l.key + "/" + l.prefix : item.title),
        item.excluded ? h("small", {}, t("profilePaused")) :
          !l && !item.targets.length && item.on_switch !== false ? h("small", {}, t(item.uid ? "profileWait" : "syncSlotHint")) : null),
      h("span", {class: "sync-state" + (["initial", "conflict", "missing"].includes(l?.state) ? " warn" : "")}, status),
      h("div", {class: "sync-actions"}, actions));
  }

  async function refresh() {
    try {
      const {items, profiles = [], paused} = await api(apiRoot);
      const players = [...new Map(items.map(item => [item.player, item])).values()];
      $("#sync-profiles").replaceChildren(...players.map(item =>
        button(t("profileTitle") + item.player + " · " + (item.uid ? item.uid.slice(-8) : t("profileOff")),
          () => editProfile(item, profiles))), items.length && !paused ? button(t("syncClosed"), closedSync, "primary") : "",
        items.length ? button(t(paused ? "profileResume" : "profilePause"), () =>
          modal(t(paused ? "profileResume" : "profilePause"), [h("p", {}, t("profilePauseHint"))],
            t(paused ? "profileResume" : "profilePause"), () => act(items[0], "pause", {paused: !paused, confirm: true}))) : "");
      const conflicts = items.filter(i => i.link?.state === "conflict").length;
      $("#sync-summary").textContent = "OLED ↔ Switch 2 · " + t("syncCount", items.length, conflicts);
      message.textContent = paused ? t("profilePauseHint") : items.length ? t("syncCompared")
        : t("syncEmpty", location.origin);
      list.replaceChildren(...items.map(row));
    } catch (e) { message.textContent = e.message; }
  }
  document.addEventListener("savekeeper-language", () => {
    $("#sync-summary").textContent = "OLED ↔ Switch 2";
    if (panel.open && !panel.hidden) refresh();
  });
  panel.ontoggle = () => { if (panel.open) refresh(); };
  $("#sync-reload").onclick = refresh;
  setInterval(() => { if (!panel.hidden && panel.open && !dialog.open && !document.hidden && !list.contains(document.activeElement)) refresh(); }, 15000);
})();
