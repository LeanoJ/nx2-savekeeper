"use strict";

(() => {
  const panel = $("#console-sync"), dialog = $("#sync-dialog"), apiRoot = "/api/console-sync";
  const list = $("#sync-list"), message = $("#sync-message");
  const headers = { "X-Savekeeper": "sync" };
  const labels = {
    initial: "Choose first copy", conflict: "Both changed", missing: "Slot missing",
    oled: "OLED changed", switch: "Switch 2 changed", equal: "In sync",
  };
  const button = (text, fn, style = "") => h("button", {type: "button", class: "btn small " + style, onclick: fn}, text);
  const field = (name, input) => h("label", {class: "field"}, name, input);
  const nameOf = item => (item.name || item.title) + " · " + item.player;
  let busy = false;

  function modal(title, content, ok, run, danger = false) {
    const error = h("p", {class: "sync-warn", role: "alert"});
    const close = button(run ? "Cancel" : "Close", () => dialog.close());
    const apply = run && button(ok, async () => {
      busy = true;
      apply.disabled = close.disabled = true;
      error.textContent = "Working…";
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
    const user = h("input", {maxlength: 32, placeholder: "Exact OLED nickname"});
    const title = h("input", {maxlength: 16, placeholder: "0100…", spellcheck: "false"});
    const file = h("input", {type: "file", accept: ".zip"});
    modal("Import an OLED backup", [
      h("p", {}, "Choose a JKSV ZIP with the save files at its root. This becomes the latest OLED backup for this profile. Neither console is written."),
      field("OLED profile", user), field("Title ID · 16 hex digits", title), field("JKSV ZIP", file),
    ], "Import", async () => {
      if (!user.value || !/^[a-f0-9]{16}$/i.test(title.value) || !file.files.length) throw Error("Complete all three fields.");
      const query = new URLSearchParams({player: user.value, title: title.value});
      await api(apiRoot + "/import?" + query, {method: "POST", headers, body: file.files[0]});
    });
  };

  function pair(item) {
    const choices = h("select", {}, h("option", {value: ""}, "Select user and slot…"),
      item.targets.map((t, i) => h("option", {value: String(i)}, t.label)));
    modal("Link " + nameOf(item), [
      h("p", {}, "Confirm the same game, edition and player. Each Switch 2 slot can belong to one OLED profile."),
      h("code", {}, item.title), field("Switch 2 save folder", choices),
      h("p", {}, "Linking compares backups. It does not write to either console."),
    ], "Link", () => {
      const t = item.targets[choices.value];
      if (!t) throw Error("Choose a slot first.");
      return act(item, "pair", t);
    });
  }

  function history(item) {
    modal("OLED backups · " + nameOf(item), [
      h("p", {}, "Most recent 50 backups. ZIP contains just the game files. SAR includes any BCAT data from the upload."),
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
      h("p", {class: "sync-warn"}, resolve ? "These backups differ. Choosing this direction replaces the destination's progress." : "This replaces the destination's progress."),
      h("p", {}, toOLED
        ? "First push from the OLED and back up Switch 2 with the game closed. After approval, use Pull in uNSS within 10 minutes, then Push to verify. Pull applies every approved game for this profile."
        : "Savekeeper will back up the target again, check it for changes and replace only this slot. Wait for verification before playing."),
      h("strong", {}, l.changed.length + " changed · " + add.length + " added · " + del.length + " removed"),
      h("div", {class: "plan"}, [l.changed, add, del].flatMap((a, i) =>
        a.map(p => h("code", {}, ["~ ", "+ ", "− "][i] + p)))),
      h("label", {}, agree, " The game is closed, both backups are current and the versions are compatible."),
    ], toOLED ? "Allow one pull" : "Write to Switch 2", () => {
      if (!agree.checked) throw Error("Confirm the checks before continuing.");
      return act(item, toOLED ? "to-oled" : "to-switch", {confirm: true, resolve});
    }, true);
  }

  function row(item) {
    const l = item.link, v = item.history[0];
    const actions = [button("Backups", () => history(item))];
    let status = "Waiting for Switch 2 backup";
    if (!l && item.targets.length) {
      status = "Not linked";
      actions.push(button("Link slot", () => pair(item), "primary"));
    }
    if (l) {
      status = labels[l.state];
      if (l.delivered) status = "Downloaded · push to verify";
      else if (l.expires) {
        status = "Pull by " + when(l.expires * 1000);
        actions.push(button("Revoke", () => modal("Revoke transfer", [h("p", {}, nameOf(item))],
          "Revoke", () => act(item, "cancel"))));
      }
      if (!l.expires || l.delivered) {
        if (["initial", "conflict", "oled"].includes(l.state)) actions.push(button("To Switch 2", () => transfer(item, false)));
        if (["initial", "conflict", "switch"].includes(l.state)) {
          if (v.source === "uNSS") actions.push(button("To OLED", () => transfer(item, true)));
          else status += " · push via uNSS for return";
        }
      }
      if (l.auto || l.state === "equal") {
        actions.push(button(l.auto ? "Auto on" : "Enable auto", () => modal(l.auto ? "Disable automatic transfers" : "Enable automatic transfers", [
          h("strong", {}, nameOf(item)), h("code", {}, l.key + "/" + l.prefix),
          h("p", {}, l.auto ? "Return to manual confirmation and revoke any pending pull." :
            "Only enable after testing both directions. When only OLED changed, a backup over the NX2 Flow Transfer screen can overwrite this Switch 2 slot. FTP stays manual. When only Switch 2 changed, a Transfer screen backup allows one pull for 10 minutes. Push first on OLED. Pull applies ALL approved games for this profile."),
        ], l.auto ? "Disable" : "Enable for this slot", () => act(item, "auto", {enable: !l.auto, confirm: true}), !l.auto)));
      }
      actions.push(button("Unlink", () => modal("Unlink slot", [h("p", {}, nameOf(item) + " · Both backups are kept. The shared baseline is cleared.")],
        "Unlink", () => act(item, "unpair"))));
    }
    return h("article", {class: "sync-game"},
      h("div", {}, h("strong", {}, nameOf(item)),
        h("small", {}, "OLED · " + when(v.at) + " · " + v.source + (item.switch_at ? "   /   Switch 2 · " + when(item.switch_at) : "")),
        h("small", {}, l ? l.key + "/" + l.prefix : item.title)),
      h("span", {class: "sync-state" + (["initial", "conflict", "missing"].includes(l?.state) ? " warn" : "")}, status),
      h("div", {class: "sync-actions"}, actions));
  }

  async function refresh() {
    try {
      const {items} = await api(apiRoot);
      const conflicts = items.filter(i => i.link?.state === "conflict").length;
      $("#sync-summary").textContent = "OLED ↔ Switch 2 · " + items.length + " linked or available" +
        (conflicts ? " · " + conflicts + " conflicts" : "");
      message.textContent = items.length ? "Comparing saved backups. Refresh both sides after closing the game."
        : "Set the uNSS server URL to " + location.origin + " and push from the OLED, or import a JKSV ZIP.";
      list.replaceChildren(...items.map(row));
    } catch (e) { message.textContent = e.message; }
  }
  panel.ontoggle = () => { if (panel.open) refresh(); };
  $("#sync-reload").onclick = refresh;
  setInterval(() => { if (!panel.hidden && panel.open && !dialog.open && !document.hidden && !list.contains(document.activeElement)) refresh(); }, 15000);
})();
