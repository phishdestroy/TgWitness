"use strict";
(() => {
  const $ = id => document.getElementById(id), TOKEN = "tgwitness-token", TONES = ["blue", "coral", "violet", "teal"];
  const node = (tag, cls = "", text = "") => {const n = document.createElement(tag); if (cls) n.className = cls; if (text !== "") n.textContent = text; return n;};
  const icon = name => {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg"), use = document.createElementNS(svg.namespaceURI, "use");
    svg.setAttribute("aria-hidden", "true"); use.setAttribute("href", "#i-" + name); svg.append(use); return svg;
  };
  const number = value => Number(value || 0).toLocaleString(LANG);
  const relative = new Intl.RelativeTimeFormat(LANG, {numeric: "auto", style: "short"});
  const ago = value => {
    const s = (new Date(value) - Date.now()) / 1000;
    for (const [unit, size] of [["day", 86400], ["hour", 3600], ["minute", 60]]) if (Math.abs(s) >= size) return relative.format(Math.round(s / size), unit);
    return relative.format(Math.round(s), "second");
  };
  // How long something took, in its largest unit.
  const lasted = seconds => {
    const [unit, size] = [["day", 86400], ["hour", 3600], ["minute", 60], ["second", 1]].find(([, size]) => seconds >= size) || ["second", 1];
    return new Intl.NumberFormat(LANG, {style: "unit", unit, unitDisplay: "short"}).format(Math.round(seconds / size));
  };
  const moment = value => new Date(value).toLocaleString(LANG, {dateStyle: "medium", timeStyle: "short"});
  const bytes = value => new Intl.NumberFormat(LANG, {style: "unit", unit: value >= 1048576 ? "megabyte" : "kilobyte", maximumFractionDigits: value >= 1048576 ? 1 : 0})
    .format(value / (value >= 1048576 ? 1048576 : 1024));
  const KINDS = {
    "message.new": ["new", "post", () => tr("New post")], "message.snapshot": ["new", "post", () => tr("Post saved")],
    "message.edited": ["edited", "edit", () => tr("Rewritten")], "message.recovered": ["back", "back", () => tr("Returned")],
    "message.missing_on_recheck": ["gone", "gone", () => tr("Disappeared")], "message.deleted": ["gone", "gone", () => tr("Deleted")],
    "public_channel.changed": ["edited", "edit", () => tr("Changed")], "public_channel.available": ["back", "back", () => tr("Returned")],
    "coverage.gap": ["gone", "gone", () => tr("Unavailable")]};

  let channels = [], results = null, chosen = null, filter = "all", cursor = null, newest = 0, ticket = 0, mark = "", timer = null, objects = [];
  // Other workspaces are other witnesses: each keeps its own journal, and the feed brings their records together.
  let labels = {}, showWitnesses = false, period = "";
  const ROOT = "default";
  let words = "", picked = null, group = "", sign = "texts", signChosen = false, shownFinds = 100, shownSigns = 50, typing = null, titles = {}, bundle = null, english = false, unread = null;

  const GROUPS = {watched: () => tr("Watched values"), wallets: () => tr("Wallets"), domains: () => tr("Domains"), links: () => tr("Links"), accounts: () => tr("Accounts"), contacts: () => tr("Contacts")};
  const SIGNS = {
    texts: [() => tr("Same text"), () => tr("The same or nearly the same text in more than one channel. Links, names, numbers, emoji and a channel's own signature are not compared. This does not show who wrote the text.")],
    swaps: [() => tr("Swapped"), () => tr("An edit that turned a short text into a long one, or put another wallet, contact or domain in place of the old one.")],
    wipes: [() => tr("Wiped"), () => tr("Many posts of one channel found gone within an hour. The time shows when it was noticed, not when they were deleted.")],
    contacts: [() => tr("Same contact"), () => tr("Contacts and wallets that several channels name themselves; forwarded posts are not counted.")]};

  // Parts of the page are drawn again only when what they show has changed, so a click or focus is not lost to an update.
  const drawn = {}, same = (part, ...facts) => {const key = JSON.stringify(facts); if (drawn[part] === key) return true; drawn[part] = key; return false;};
  const FEW = 6, places = new Map(), cards = new Map(); let every = false, told = 0;
  const SEEN = "tgwitness-watch-seen", SMALL = "tgwitness-watch-small";
  // Numbers of records belong to one journal, and another one can answer at the same address.
  let journal = "";
  const lastSeen = () => {try {return Number(localStorage.getItem(SEEN + journal)) || 0;} catch {return 0;}};
  const titleOf = id => channels.find(one => one.chat_id === id)?.title || titles[id] || String(id);

  function storedToken() {try {return sessionStorage.getItem(TOKEN) || "";} catch {return "";}}
  function remember(value) {try {value ? sessionStorage.setItem(TOKEN, value) : sessionStorage.removeItem(TOKEN);} catch {}}

  async function call(path, {method = "GET", body, raw = false, workspace = ROOT} = {}) {
    let response;
    try {
      response = await fetch((workspace === ROOT ? "" : "/profiles/" + workspace) + "/api/" + path, {method, cache: "no-store", body: body && JSON.stringify(body),
        headers: {Authorization: "Bearer " + storedToken(), ...(body ? {"Content-Type": "application/json"} : {})}});
    } catch {throw new Error(tr("The panel did not answer. Check that TgWitness is running and that this device can reach it."));}
    if (response.ok) return raw ? response : response.json();
    if (response.status === 401) {remember(""); showLogin();}
    const detail = (await response.json().catch(() => ({}))).detail;
    throw new Error(typeof detail === "string" ? tr(detail) : tr("Request failed") + " · HTTP " + response.status);
  }

  // A message whose place is out of sight stands at the bottom of the window for a while.
  let unheard = null, broken = false;
  function say(text, error = false) {
    const line = $("status"); clearTimeout(unheard); broken = false;
    line.classList.remove("float"); line.textContent = text; line.classList.toggle("error", error);
    const place = line.getBoundingClientRect(); if (!text || place.bottom > 0 && place.top < innerHeight) return;
    line.classList.add("float"); if (error) unheard = setTimeout(() => line.classList.remove("float"), 12000);
  }
  // Tells whether it worked. The button keeps the keyboard focus it loses while it is switched off.
  async function busy(button, run) {
    const held = document.activeElement === button; button.disabled = true;
    try {await run(); return true;} catch (error) {say(error.message, true); return false;}
    finally {button.disabled = false; if (held && button.isConnected && idle()) button.focus({preventScroll: true});}
  }
  const idle = () => !document.activeElement || document.activeElement === document.body;
  // Draws a part again and gives the focus back to the button that had it, or to the one that took its place.
  function redraw(box, draw) {
    const buttons = () => [...box.querySelectorAll("button")], at = buttons().indexOf(document.activeElement), key = document.activeElement?.dataset?.key;
    draw(); if (at < 0 || !idle()) return;
    (buttons().find(one => key && one.dataset.key === key) || buttons()[Math.min(at, buttons().length - 1)])?.focus({preventScroll: true});
  }

  function showLogin() {
    clearTimeout(timer);
    for (const id of ["add", "look", "catalogue", "fine", "board", "consent", "problem", "live", "panel-link", "direct-off"]) $(id).hidden = true;
    $("login").hidden = false;
  }

  function showBoard(state) {
    // Cards keep their places while the page is open; a channel added later goes first.
    const first = !places.size;
    state.channels.forEach((item, index) => {if (!places.has(item.chat_id)) places.set(item.chat_id, first ? index : -places.size);});
    channels = state.channels.sort((a, b) => places.get(a.chat_id) - places.get(b.chat_id));
    boards++; journal = state.journal ? ":" + state.journal : "";
    small(channels.length > 0);
    const asks = Boolean(state.problem && state.can_allow);
    $("login").hidden = true; $("board").hidden = !channels.length;
    for (const id of ["add", "look", "live", "panel-link"]) $(id).hidden = false;
    $("look-consent").hidden = state.can_search; for (const id of ["look-form", "look-off"]) $(id).hidden = !state.can_search;
    if (!state.can_search) results = null; drawFound(); $("direct-off").hidden = !state.direct;
    $("consent").hidden = !asks; $("fine").hidden = asks;
    $("fine").textContent = tr(state.proxied ? "Telegram sees the proxy's address, but no account. Private chats and groups need an account."
      : "Telegram sees this computer's address, but no account. Private chats and groups need an account.");
    $("problem").hidden = !state.problem || asks; $("problem").textContent = state.problem ? tr(state.problem) : "";
    $("live").classList.toggle("off", !channels.some(item => !item.paused && item.state === "watching"));
    if (chosen !== null && !channels.some(item => item.chat_id === chosen)) chosen = null;
    const partial = [...$("filters").children].find(button => button.value === "partial"), many = channels.some(watchedByMany);
    partial.hidden = !many; if (!many && filter === "partial") choose("all");
    drawTiles(); drawChannels(); drawManage(); drawBundle(); drawAgain(state.seen_again);
    if (showWitnesses && chosen !== null) drawWitnesses().catch(() => {});
  }

  // Another channel, or none, is chosen: the panels below never keep what belongs to the one before.
  function select(id) {
    chosen = id; $("witnesses").hidden = true; delete drawn.witnesses; drawTiles(); drawChannels(); drawManage();
    if (showWitnesses && id !== null) drawWitnesses().catch(error => say(error.message, true));
  }

  // The introduction is for the first visit; with channels on the list only the field stays.
  function small(on) {$("hero").classList.toggle("small", on); try {on ? localStorage.setItem(SMALL, "1") : localStorage.removeItem(SMALL);} catch {}}

  // A watched value that came up in a new record stays on top until it is opened.
  function drawAgain(found) {
    const box = $("again"), title = document.title.replace(/^● /, "");
    unread = found && found.last_hit > lastSeen() ? found : null;
    box.hidden = !unread; document.title = (unread ? "● " : "") + title;
    if (!unread || same("again", found.last_hit)) return;
    const show = node("button", "button small", tr("Show")); show.type = "button";
    const text = tr("Seen again: {value} · {chat}", {value: found.note || found.value, chat: titleOf(found.last_chat)});
    const open = () => {
      try {localStorage.setItem(SEEN + journal, String(found.last_hit));} catch {}
      drawAgain(null); group = "watched"; select(null); choose("found");
    };
    show.addEventListener("click", open); box.replaceChildren(node("span", "", text), show);
    if (found.last_hit > told && !document.hasFocus()) announce(text, open);
    told = Math.max(told, found.last_hit);
  }

  // The browser's own notification, for a page left open behind other windows. Nothing is sent anywhere.
  function announce(text, open) {
    if (window.Notification?.permission !== "granted") return;
    try {const note = new Notification("TgWitness", {body: text, tag: "tgwitness-watch", icon: "/mark.svg"}); note.onclick = () => {window.focus(); note.close(); open();};} catch {}
  }

  // Several channels go into one signed archive.
  function drawBundle() {
    const box = $("bundle"); if (box.dataset.busy) return;
    const act = (label, run, cls = "") => {const button = node("button", "button small " + cls, label); button.type = "button"; button.addEventListener("click", () => run(button)); return button;};
    const pick = value => {bundle = value; select(null); redraw(box, drawBundle);};
    if (same("bundle", channels.map(one => one.chat_id), bundle && [...bundle], english, every)) return;
    if (channels.length < 2) {bundle = null; box.replaceChildren(); return;}
    const rest = channels.length - FEW;
    if (!bundle) {box.replaceChildren(...(rest > 2 ? [act(every ? tr("Hide") : tr("Show more") + " · " + number(rest), () => {every = !every; drawChannels(); drawBundle();})] : []),
      act(tr("Export several channels"), () => {const had = chosen; pick(new Set(had === null ? [] : [had])); if (had !== null) load();})); return;}
    bundle = new Set([...bundle].filter(id => channels.some(one => one.chat_id === id)));
    const save = act(tr("Export signed ZIP"), async button => {
      const those = channels.filter(one => bundle.has(one.chat_id)), others = [...box.querySelectorAll("button, input")];
      box.dataset.busy = "1"; for (const one of others) one.disabled = true; drawChannels();
      const done = await busy(button, () => exported(those));
      for (const one of others) one.disabled = false;
      delete box.dataset.busy; if (done) bundle = null; save.disabled = !bundle?.size; drawChannels(); redraw(box, drawBundle);
    }, "primary");
    save.disabled = !bundle.size;
    box.replaceChildren(node("b", "", tr("Channels selected: {n}", {n: number(bundle.size)})), act(tr("Select all"), () => pick(new Set(channels.map(one => one.chat_id)))),
      ...copyChoice(), save, act(tr("Cancel"), () => pick(null)));
  }

  function copyChoice() {
    if (LANG === "en") return [];
    const label = node("label", "tick"), input = node("input"); input.type = "checkbox"; input.checked = english;
    input.addEventListener("change", () => {english = input.checked;});
    label.title = tr("For a certified translation. Preparing the archive takes longer."); label.append(input, node("span", "", tr("English copy of the report")));
    return [label];
  }

  function drawTiles() {
    const shown = channels.filter(item => chosen === null || item.chat_id === chosen);
    const sum = key => number(shown.reduce((total, item) => total + item.counts[key], 0));
    if (same("tiles", sum("posts"), sum("missing"), sum("edited"), channels.length)) return;
    $("tiles").replaceChildren(...[[tr("Posts saved"), "posts", "blue", "post"], [tr("Disappeared"), "missing", "coral", "gone"],
      [tr("Rewritten"), "edited", "violet", "edit"], [tr("Channels"), null, "teal", "list"]].map(([label, key, tone, symbol]) => {
      const tile = node(key ? "button" : "div", "tile " + tone), head = node("span", "", label);
      head.append(icon(symbol)); tile.append(head, node("strong", "", key ? sum(key) : number(channels.length)));
      if (key) {tile.type = "button"; tile.addEventListener("click", () => {picked = null; choose(key === "posts" ? "all" : key, true); $("search").scrollIntoView({block: "center", behavior: "smooth"});});}
      return tile;
    }));
  }

  const watchedByMany = item => (item.witnesses || []).filter(one => one.kind).length > 1;
  const condition = item => item.paused ? ["idle", tr("Paused")] : item.error ? [item.state === "account" ? "held" : "bad", tr(item.error)]
    : item.loading_history ? ["busy", tr("Loading history")] : item.checking ? ["busy", tr("Checking…")]
    : ["", ago(item.checked_at)];

  function pressed(id) {
    if (bundle) {bundle.has(id) ? bundle.delete(id) : bundle.add(id); drawChannels(); drawBundle(); return;}
    select(chosen === id ? null : id); load();
  }

  function newCard(id) {
    const card = node("button", "channel"), who = node("span", "who"); card.type = "button";
    who.append(node("b"), node("small")); card.append(node("span", "face " + TONES[Math.abs(id) % 4]), who, node("span", "times"), node("span"));
    card.addEventListener("click", () => pressed(id)); cards.set(id, card); return card;
  }

  // A long list is folded; the chosen channel and those with a problem are always shown.
  function drawChannels() {
    const all = every || bundle || channels.length <= FEW + 2;
    const shown = channels.filter((item, index) => all || index < FEW || chosen === item.chat_id || item.error && !item.paused).map(item => {
      const card = cards.get(item.chat_id) || newCard(item.chat_id), [state, note] = condition(item), [face, who, count, dot] = card.children;
      card.disabled = Boolean(bundle && $("bundle").dataset.busy);
      card.setAttribute("aria-pressed", String(bundle ? bundle.has(item.chat_id) : chosen === item.chat_id));
      card.title = state ? note : tr("Last check {time}", {time: note}); dot.className = "dot " + state;
      face.textContent = [...item.title][0]?.toUpperCase() || "#"; who.firstChild.textContent = item.title;
      who.lastChild.className = state === "bad" ? "bad" : ""; who.lastChild.textContent = "@" + item.name + " · " + note;
      const many = (item.witnesses || []).filter(one => one.state === "watching").length;
      count.hidden = many < 2; count.textContent = "×" + number(many); count.title = tr("Witnesses watching: {n}", {n: number(many)});
      return card;
    });
    const box = $("channels");
    if (shown.length !== box.childElementCount || shown.some((card, index) => box.children[index] !== card)) box.replaceChildren(...shown);
  }

  function drawManage() {
    const item = channels.find(one => one.chat_id === chosen), box = $("manage");
    box.hidden = !item;
    if (!item) $("witnesses").hidden = true;
    if (!item || box.dataset.busy === String(item.chat_id) || same("manage", item.chat_id, item.name, item.title, item.about, item.error, item.state, item.paused, english, showWitnesses)) return;
    if (!showWitnesses) $("witnesses").hidden = true;
    const about = node("div", "about"), actions = node("div", "actions"), path = "public-channels/" + item.chat_id, own = String(item.chat_id);
    delete box.dataset.busy; about.append(node("b", "", item.title), node("div", item.error && item.state !== "account" ? "bad" : "", item.error ? tr(item.error) : item.about || "@" + item.name));
    const act = (key, label, cls, run) => {
      const button = node("button", "button small " + cls, label); button.type = "button";
      button.addEventListener("click", () => {
        box.dataset.busy = own;
        busy(button, run).finally(() => {if (box.dataset.busy === own) delete box.dataset.busy; drawManage();});
      });
      button.dataset.key = key; actions.append(button); return button;
    };
    if (!item.paused) act("check", tr("Check now"), "", async () => {showBoard(await call(path + "/check", {method: "POST"})); await fresh();});
    act("pause", item.paused ? tr("Resume") : tr("Pause"), "", async () => showBoard(await call(path + (item.paused ? "/resume" : "/pause"), {method: "POST"})));
    act("witnesses", tr("Witnesses"), "", async () => {showWitnesses = !showWitnesses; delete drawn.witnesses; $("witnesses").hidden = !showWitnesses; if (showWitnesses) await drawWitnesses();})
      .setAttribute("aria-expanded", String(showWitnesses));
    actions.append(...copyChoice());
    act("export", tr("Export signed ZIP"), "", () => exported([item]));
    act("remove", tr("Remove"), "danger", async () => {
      if (!confirm(tr("Stop watching {name}? Saved posts stay in the journal.", {name: item.title}))) return;
      showBoard(await call(path, {method: "DELETE"})); await load();
    });
    redraw(box, () => box.replaceChildren(about, actions));
  }

  const via = kind => kind === "page" ? tr("Web page") : tr("Account");

  // Who watches the chosen channel, when each of them was interrupted and who was watching meanwhile.
  async function drawWitnesses() {
    const item = channels.find(one => one.chat_id === chosen), box = $("witnesses"); if (!item) return;
    const chat = item.chat_id, found = await call("public-channels/" + chat + "/witnesses");
    if (chat !== chosen || !showWitnesses || box.dataset.busy === String(chat)) return;
    delete box.dataset.busy; box.hidden = false; for (const one of found.witnesses) labels[one.workspace] = one.label;
    if (same("witnesses", chat, found)) return;
    const STATES = {watching: ["", tr("Watching")], paused: ["idle", tr("Paused")], stopped: ["idle", tr("Stopped")],
      signed_out: ["bad", tr("Not signed in")], unavailable: ["bad", tr("Unavailable")]};
    const act = (label, run, cls = "") => {
      const button = node("button", "button small " + cls, label); button.type = "button";
      button.addEventListener("click", () => {
        box.dataset.busy = String(chat); say("");
        busy(button, run).finally(async () => {if (box.dataset.busy === String(chat)) delete box.dataset.busy; delete drawn.witnesses; showBoard(await call("public-channels")); await fresh();}).catch(error => say(error.message, true));
      });
      return button;
    };
    const follow = one => call("targets/public", {method: "POST", body: {chat_id: chat, name: item.name}, workspace: one.workspace});
    const lines = found.witnesses.map(one => {
      const line = node("li", "witness"), main = node("div", "body"), about = node("div", "meta"), actions = node("div", "actions");
      const [dot, state] = STATES[one.state] || ["idle", tr("Stopped")];
      about.append(node("span", "", one.kind ? via(one.kind) + " · " + state : tr("Stopped")), node("span", "", tr("Records: {n}", {n: number(one.records)})));
      if (one.last_at) {const last = node("span", "", ago(one.last_at)); last.title = new Date(one.last_at).toLocaleString(LANG); about.append(last);}
      if (one.since) about.append(node("span", "", tr("Watching since {time}", {time: moment(one.since)})));
      main.append(node("b", "", one.label), about);
      if (one.kind) {
        if (!one.gaps.length) main.append(node("p", "note", tr("No interruptions in the last 7 days")));
        else {
          const gaps = node("details", "gaps"), list = node("ul"); gaps.append(node("summary", "", tr("Interruptions in the last 7 days: {n}", {n: number(one.gaps.length)})), list);
          list.append(...one.gaps.map(gap => {
            const entry = node("li"), time = node("time", "", moment(gap.from) + " · " + lasted(gap.seconds)); time.title = new Date(gap.from).toLocaleString(LANG) + (gap.to ? " – " + new Date(gap.to).toLocaleString(LANG) : "");
            entry.append(time, gap.covered_by.length ? node("b", "", tr("Covered by {names}", {names: gap.covered_by.map(key => labels[key]).join(", ")})) : node("span", "lost", tr("Nobody else was watching")));
            if (gap.records) entry.append(node("span", "", tr("Records: {n}", {n: number(gap.records)}))); return entry;
          }));
          main.append(gaps);
        }
      }
      if (one.workspace !== ROOT && one.records) actions.append(act(tr("Export signed ZIP"), () => exported([item], one.workspace)));
      if (one.kind === "account" && one.workspace !== ROOT) {
        if (one.state === "stopped") actions.append(act(tr("Resume"), () => call("collector/start", {method: "POST", workspace: one.workspace})));
        actions.append(act(tr("Remove"), () => call("targets", {method: "POST", body: {chat_id: chat, enabled: false}, workspace: one.workspace}), "danger"));
      } else if (!one.kind && found.available.some(other => other.workspace === one.workspace && other.signed_in)) actions.append(act(tr("Resume"), () => follow(one)));
      line.append(node("span", "dot " + (one.kind ? dot : "idle")), main, actions); return line;
    });
    const free = found.available.filter(one => !found.witnesses.some(other => other.workspace === one.workspace)).map(one => {
      const line = node("li", "witness"), main = node("div", "body"), actions = node("div", "actions");
      main.append(node("b", "", one.label), node("div", "meta", one.signed_in ? tr("Not watching this channel") : tr("Not signed in")));
      if (one.signed_in) actions.append(act(tr("Add as witness"), () => follow(one)));
      line.append(node("span", "dot idle"), main, actions); return line;
    });
    const list = node("ul", "witness-list"), note = node("p", "note", tr("Each account works in its own workspace with its own journal and key. It reads a public channel without joining it.") + " "), more = node("a", "", tr("Add account"));
    more.href = "/accounts"; note.append(more); list.append(...lines, ...free);
    redraw(box, () => box.replaceChildren(node("h2", "", tr("Witnesses")), list, ...(found.witnesses.length > 1 ? [agreement(item)] : []), note));
  }

  // The signed report on where the witnesses of a channel agree, for the chosen time.
  function agreement(item) {
    const line = node("div", "agreement"), choice = node("select"), make = node("button", "button small", tr("Agreement report")); make.type = "button";
    choice.setAttribute("aria-label", tr("Period"));
    choice.append(...[["", tr("All the time")], ["30", tr("30 days")], ["7", tr("7 days")], ["1", tr("24 hours")]].map(([value, label]) => {
      const option = node("option", "", label); option.value = value; option.selected = value === period; return option;
    }));
    choice.addEventListener("change", () => {period = choice.value;});
    make.addEventListener("click", () => busy(make, async () => {
      say(tr("Preparing the archive…"));
      const response = await call("public-channels/" + item.chat_id + "/agreement?" + new URLSearchParams({language: LANG, ...(period ? {days: period} : {})}), {raw: true});
      await keep(response, "witnesses-" + item.name + "-" + new Date().toISOString().slice(0, 10) + ".zip"); say("");
    }));
    line.append(choice, make); return line;
  }

  async function exported(items, workspace = ROOT) {
    say(tr("Preparing the archive…"));
    const names = items.map(item => "@" + item.name).join(", ");
    const response = await call("handover", {method: "POST", raw: true, workspace, body: {
      purpose: (items.length > 1 ? "Public channels " : "Public channel ") + (names.length > 900 ? names.slice(0, 900) + "…" : names),
      chats: items.map(item => item.chat_id), others: "show", text: "all", attachments: "all", language: LANG, english_copy: english}});
    await keep(response, (items.length > 1 ? items.length + "-channels" : items[0].name) + (workspace === ROOT ? "" : "-" + (labels[workspace] || workspace).replace(/[^\p{L}\p{N}]+/gu, "-")) + "-" + new Date().toISOString().slice(0, 10) + ".zip"); say("");
  }

  async function keep(response, name) {
    const link = node("a"), url = URL.createObjectURL(await response.blob());
    link.href = url; link.download = "tgwitness-" + name; link.click(); setTimeout(() => URL.revokeObjectURL(url), 60000);
  }

  // Links are added one after another; those that were refused stay in the field with the reason. In a list, a channel
  // that is already watched is passed over.
  async function watch(links) {
    const refused = [], reasons = [], list = links.length > 1, had = chosen; let state = null;
    for (const [index, link] of links.entries()) {
      say(tr("Checking…") + (list ? " " + number(index + 1) + "/" + number(links.length) : ""));
      try {state = await call("public-channels", {method: "POST", body: {link, history: $("history").value}}); showBoard(state);}
      catch (error) {
        if (!storedToken()) throw error;
        if (list && error.message === tr("This channel is already on the list.")) continue;
        refused.push(link); reasons.push((list ? link + ": " : "") + error.message);
      }
    }
    if (state) {if (chosen === had) select(null); await load(); tick();}
    say(reasons.join("\n"), Boolean(reasons.length)); return refused;
  }

  // Channels of the catalogue. Only the operator's click adds one, and it is then read from t.me like a typed link.
  // A single word in the field for links may be a name or a topic, so the channel of that name is offered first.
  const looks = new Map(); let queue = Promise.resolve(), queued = 0, named = null;
  function drawFound() {
    const items = [...(named && !results?.some(one => one.name.toLowerCase() === named.toLowerCase()) ? [{name: named, title: "@" + named}] : []), ...(results || [])];
    const listed = new Set(channels.map(one => one.name.toLowerCase()));
    if (same("found", items, [...listed], [...looks])) return;
    const button = document.activeElement?.closest?.("#look-list button"), held = button?.closest("li").dataset.name, reads = button?.hasAttribute("aria-expanded");
    $("look-list").replaceChildren(...items.map(item => {
      const line = node("li"), top = node("div", "top-line"), body = node("div", "body"), actions = node("div", "actions");
      const has = listed.has(item.name.toLowerCase()), look = looks.get(item.name) || {}; line.dataset.name = item.name;
      body.append(node("b", "", item.title));
      if (item.title !== "@" + item.name) body.append(node("small", "", "@" + item.name + (item.subscribers ? " · " + tr("Subscribers: {n}", {n: number(item.subscribers)}) : "")));
      if (item.about) body.append(node("p", "", item.about));
      const act = (label, run) => {const button = node("button", "button small", label); button.type = "button"; button.setAttribute("aria-label", label + ": " + item.title); button.addEventListener("click", run); actions.append(button); return button;};
      act(tr("Latest posts"), () => glance(item)).setAttribute("aria-expanded", String(Boolean(look.open)));
      act(has ? tr("On the list") : look.adding ? tr("Checking…") : tr("Add"), () => take(item)).disabled = has || Boolean(look.adding);
      top.append(body, actions); line.append(top);
      if (look.error) line.append(node("p", "bad", look.error));
      if (look.open) {
        const posts = node("div", "glance"); line.append(posts);
        if (!look.posts) posts.append(node("p", "", tr("Loading…")));
        else if (!look.posts.length) posts.append(node("p", "", tr("This channel shows no posts on its page.")));
        else posts.append(...look.posts.map(post => {
          const row = node("div"), kind = {photo: tr("Photo"), video: tr("Video"), preview: ""}[post.media] ?? (post.media || !post.text ? tr("Attachment") : "");
          row.append(node("time", "", (post.sent_at ? moment(post.sent_at) : "") + (kind ? " · " + kind : "")));
          if (post.text) row.append(node("p", "", post.text.replace(/\n\s*\n/g, "\n"))); return row;
        }));
      }
      return line;
    }));
    const line = held && [...$("look-list").children].find(line => line.dataset.name === held);
    if (line) (!reads && line.querySelector("button:not([aria-expanded]):not(:disabled)") || line.querySelector("button")).focus({preventScroll: true});
  }
  const noted = (item, facts) => {looks.set(item.name, {...looks.get(item.name), ...facts}); drawFound();};

  // The newest posts of a found channel, before it is added. They come through TgWitness and are not saved.
  async function glance(item) {
    const look = looks.get(item.name) || {}; if (!allowed()) return;
    noted(item, {open: !look.open, error: ""}); if (look.open || look.posts) return;
    try {noted(item, {posts: (await call("public-channels/glance", {method: "POST", body: {link: "@" + item.name}})).posts});}
    catch (error) {noted(item, {open: false, error: error.message});}
  }

  // Several channels can be pressed one after another; each is checked in its turn and answers in its own line.
  function take(item) {
    if (!allowed()) return;
    noted(item, {adding: true, error: ""}); queued++;
    queue = queue.then(async () => {
      let state = null, error = "";
      try {state = await call("public-channels", {method: "POST", body: {link: "@" + item.name, history: $("history").value}});}
      catch (problem) {error = problem.message;}
      queued--; if (state) showBoard(state); noted(item, {adding: false, error});
      if (state && !queued) {await load(); tick();}
    }).catch(error => say(error.message, true));
  }

  // t.me is opened only after its own permission.
  function allowed() {if ($("consent").hidden) return true; $("allow").focus(); return false;}

  async function lookUp() {
    if (!allowed()) return;
    const note = (text, error = false) => {$("look-note").textContent = text; $("look-note").classList.toggle("error", error);};
    note(tr("Checking…"));
    try {
      results = (await call("public-channels/search", {method: "POST", body: {words: $("look-words").value.trim()}})).channels;
      for (const [name, look] of looks) if (!look.adding) looks.delete(name);
      drawFound(); $("look-list").scrollTop = 0;
      note(results.length ? tr("Found on qusou.app: {n}. TgWitness checks a channel on t.me when you add it.", {n: number(results.length)}) : tr("Nothing was found on qusou.app."));
    } catch (error) {note(error.message, true);}
  }

  function showCatalogue(shown) {
    $("catalogue").hidden = !shown; $("look").setAttribute("aria-expanded", String(shown));
    if (shown) ($("look-form").hidden ? $("look-allow") : $("look-words")).focus();
  }

  // Words typed in place of a link. Bare names count as a list only with commas between them, as a pasted list has.
  const NAME = /^[a-z]\w{3,31}$/i, topic = text => !/[@/.:]/.test(text) && (NAME.test(text) || !text.split(/[,;]/).every(part => NAME.test(part.trim())));

  // Words that were removed and added between two versions of a post.
  function difference(before, after) {
    const a = before.split(/(\s+)/), b = after.split(/(\s+)/);
    if (a.length * b.length > 1500000) return [["del", before], ["", "\n\n"], ["ins", after]];
    const table = Array.from({length: a.length + 1}, () => new Uint16Array(b.length + 1));
    for (let i = a.length - 1; i >= 0; i--) for (let j = b.length - 1; j >= 0; j--)
      table[i][j] = a[i] === b[j] ? table[i + 1][j + 1] + 1 : Math.max(table[i + 1][j], table[i][j + 1]);
    const parts = [], put = (kind, text) => {const last = parts.at(-1); if (last && last[0] === kind) last[1] += text; else parts.push([kind, text]);};
    let i = 0, j = 0;
    while (i < a.length || j < b.length) {
      if (i < a.length && j < b.length && a[i] === b[j]) {put("", a[i++]); j++;}
      else if (j >= b.length || i < a.length && table[i + 1][j] >= table[i][j + 1]) put("del", a[i++]);
      else put("ins", b[j++]);
    }
    // Two versions without a common word are shown one after the other, not glued together.
    return before.trim() && after.trim() && !parts.some(([kind, part]) => !kind && part.trim()) ? [["del", before], ["", /^\P{L}*[\p{sc=Arabic}\p{sc=Hebrew}]/u.test(before) ? " ← " : " → "], ["ins", after]] : parts;
  }

  async function blob(file) {
    const url = URL.createObjectURL(await (await call("media/" + file.sha256 + "?inline=true", {raw: true, workspace: file.workspace})).blob());
    objects.push(url); return url;
  }
  const visible = new IntersectionObserver(entries => {
    for (const {target, isIntersecting} of entries) if (isIntersecting) {
      visible.unobserve(target); blob(target.file).then(url => {target.src = url; target.alt = target.name;}).catch(() => target.replaceWith(again(target)));
    }
  }, {rootMargin: "300px"});

  // A picture that did not load leaves a button that asks for it once more.
  function again(image) {
    const button = node("button", "button small", image.name + " · " + bytes(image.file.size)); button.type = "button";
    button.addEventListener("click", () => busy(button, async () => {image.src = await blob(image.file); image.alt = image.name; button.replaceWith(image);}));
    return button;
  }

  function attachment(item, file) {
    const name = {photo: tr("Photo"), video: tr("Video")}[item.media] || tr("Attachment");
    if (file && item.workspace) file.workspace = item.workspace;
    if (!file) return item.media && !["preview", "poll"].includes(item.media) ? node("p", "note", name) : null;
    if ((file.mime_type || "").startsWith("image/")) {
      const image = node("img", "picture"); image.alt = ""; image.name = name; image.file = file; visible.observe(image); return image;
    }
    const button = node("button", "button small", name + " · " + bytes(file.size)); button.type = "button";
    button.addEventListener("click", () => busy(button, async () => {
      const kind = (file.mime_type || "").split("/")[0], url = await blob(file);
      if (kind === "video" || kind === "audio") {
        const player = node(kind, "picture"); player.controls = true; player.src = url; button.replaceWith(player); player.play().catch(() => {});
      } else {const link = node("a"); link.href = url; link.download = file.sha256; link.click();}
    }));
    return button;
  }

  // The search also finds other forms of a word, so the mark covers the word that starts like the one typed.
  function marked(text) {
    const forms = (picked ? [] : words.match(/[\p{L}\p{N}_]{2,}/gu) || []).map(word => word.length > 4 ? word.slice(0, -2) : word);
    if (!forms.length) return [text];
    return text.split(new RegExp("(?<![\\p{L}\\p{N}])((?:" + forms.join("|") + ")[\\p{L}\\p{N}]*)", "giu"))
      .map((part, index) => index % 2 ? node("mark", "", part) : part);
  }

  // A long text is folded, with a button that opens it.
  function fold(text) {
    requestAnimationFrame(() => {
      if (text.scrollHeight <= text.clientHeight + 4) return;
      const more = node("button", "unfold", tr("Show more")); more.type = "button";
      more.addEventListener("click", () => {text.classList.remove("clip"); more.remove();}); text.after(more);
    });
    return text;
  }

  const album = item => item.album && item.kind !== "message.edited" ? [item.chat_id, item.kind, item.album].join() : "";

  // The items of one album stand next to each other and are shown as one post.
  function rows(items, arriving) {
    const groups = [];
    for (const item of items) {
      const last = groups.at(-1);
      if (last && album(item) && album(last[0]) === album(item)) last.push(item); else groups.push([item]);
    }
    return groups.map(group => row(group, arriving));
  }

  function changedChannel(item, body) {
    if (item.kind === "coverage.gap") {body.append(node("div", "text", tr(item.detail || "The channel's public page could not be read"))); return;}
    body.append(node("p", "note", item.kind === "public_channel.changed" ? tr("Public channel changed") : tr("Public page available again")));
    for (const [key, sign] of [["title", ""], ["name", "@"], ["about", ""]]) {
      const [was, is] = [item.before?.[key] || "", item.after?.[key] || ""]; if (was === is) continue;
      const text = node("div", "text"); for (const [kind, part] of difference(was && sign + was, is && sign + is)) text.append(kind ? node(kind, "", part) : part);
      body.append(text);
    }
  }

  const place = item => (item.workspace || ROOT) + ":" + item.seq;

  // How many witnesses recorded this; opened, it shows who, how much later each noticed it, and who has no record.
  function witnesses(item, body, meta) {
    const have = item.witnesses || [], lack = item.absent || []; if (have.length < 2 && !lack.length) return;
    const button = node("button", "times" + (lack.length ? " some" : ""), "×" + number(have.length)), box = node("ul", "copies seen");
    button.type = "button"; button.title = tr("Witnesses that recorded this: {n}", {n: number(have.length)}) + (lack.length ? " · " + tr("No record: {n}", {n: number(lack.length)}) : "");
    button.setAttribute("aria-label", button.title); button.setAttribute("aria-expanded", "false"); box.hidden = true;
    button.addEventListener("click", () => {box.hidden = !box.hidden; button.setAttribute("aria-expanded", String(!box.hidden));});
    const line = (when, key, kind, cls = "") => {const entry = node("li", cls); entry.append(when, node("b", "", labels[key] || key), node("span", "", kind)); return entry;};
    const later = one => {
      const time = node("time", "", one.history ? tr("From history") : one.later ? "+" + (one.later < 10 ? new Intl.NumberFormat(LANG, {style: "unit", unit: "second", unitDisplay: "short", maximumFractionDigits: 1}).format(one.later) : lasted(one.later)) : new Date(one.at).toLocaleTimeString(LANG));
      time.dateTime = one.at; time.title = new Date(one.at).toLocaleString(LANG); return time;
    };
    box.append(...have.map(one => line(later(one), one.workspace, via(one.kind))), ...lack.map(key => line(node("span", "lost", tr("No record")), key,
      via((channels.find(one => one.chat_id === item.chat_id)?.witnesses || []).find(one => one.workspace === key)?.kind))));
    if (have.length > 1) {
      const entry = node("li"), save = node("button", "unfold", tr("Download signed comparison")); save.type = "button";
      save.addEventListener("click", () => busy(save, async () => keep(await call("observations/compare?" + new URLSearchParams({chat_id: item.chat_id, message_id: item.message_id, signed: "true"}), {raw: true}), "comparison-" + item.message_id + ".json")));
      entry.append(save); box.append(entry);
    }
    meta.append(button); body.append(box);
  }

  function row(group, arriving) {
    const item = group.find(one => one.text) || group.at(-1);
    const [cls, symbol, label] = KINDS[item.kind], line = node("article", "row" + (cls === "gone" ? " missing" : "") + (arriving ? " fresh" : ""));
    const history = item.kind === "message.snapshot" && item.sent_at, at = new Date(history || item.observed_at), time = node("time", "", at.toLocaleTimeString(LANG, {hour: "2-digit", minute: "2-digit"}));
    time.dateTime = at.toISOString(); time.title = at.toLocaleString(LANG);
    time.append(node("small", "", at.toLocaleDateString(LANG, {day: "numeric", month: "short", ...(at.getFullYear() === new Date().getFullYear() ? {} : {year: "2-digit"})})));
    const tag = node("span", "tag " + cls); tag.append(icon(symbol), node("span", "", label()));
    const channel = channels.find(one => one.chat_id === item.chat_id), body = node("div", "body"), meta = node("div", "meta");
    if (chosen === null) meta.append(node("b", "", titleOf(item.chat_id)));
    if (item.author && item.author !== item.title) meta.append(node("span", "", item.author));
    if (item.sent_at && !history) meta.append(node("span", "", new Date(item.sent_at).toLocaleString(LANG, {dateStyle: "medium", timeStyle: "short"})));
    body.append(meta); line.items = group;
    if (!item.message_id) {changedChannel(item, body); line.append(time, tag, body); return line;}
    const rewritten = item.before !== null && item.before !== item.text;
    if (item.text || rewritten) {
      const text = node("div", "text clip");
      if (rewritten) for (const [kind, part] of difference(item.before, item.text)) text.append(kind ? node(kind, "", part) : part);
      else text.append(...marked(item.text));
      body.append(fold(text));
    }
    if (item.kind === "message.edited" && !rewritten)
      body.append(node("p", "note", (item.changed || []).some(name => name !== "edited_label") ? tr("The text is the same; formatting, buttons or media changed.")
        : tr("The text is the same; Telegram marks the post as edited.")));
    if (item.preview) body.append(node("p", "note", [item.preview.site_name, item.preview.title].filter(Boolean).join(" · ")));
    const file = attachment(item, item.files[0]);
    if (group.length > 1) {
      const all = node("div", "album"); all.append(...[...group].reverse().map(one => attachment(one, one.files[0])).filter(Boolean)); body.append(all);
    } else if (item.files_before.length) {
      const both = node("div", "swap");
      for (const [kind, shown] of [["del", attachment(item, item.files_before[0])], ["ins", file]])
        if (shown) {const side = node(kind); side.append(shown); both.append(side);}
      body.append(both);
    } else if (file) body.append(file);
    witnesses(item, body, meta);
    const last = group[0].message_id, link = node("a", "", "#" + item.message_id + (last > item.message_id ? "–" + last : "")); link.href = channel ? "https://t.me/" + channel.name + "/" + item.message_id : "/chats/" + item.chat_id;
    link.target = "_blank"; link.rel = "noopener noreferrer"; link.title = channel ? tr("Open the post in Telegram") : tr("Open chat");
    line.append(time, tag, body, link); return line;
  }

  const within = () => chosen === null ? $("everywhere").checked && (filter === "found" || filter === "signs" || picked) ? {everywhere: true} : {} : {chat_id: chosen};
  const query = extra => new URLSearchParams({kind: filter, limit: "30", ...within(),
    ...(picked ? {value: picked.identity} : words ? {q: words} : {}), ...extra});
  const signature = () => JSON.stringify(channels.map(item => [item.chat_id, item.counts, item.waiting_files, item.heads]));
  const latest = (items, known = {}) => {const found = {...known}; for (const item of items) {const key = item.workspace || ROOT; found[key] = Math.max(found[key] || 0, item.seq);} return found;};

  function press(box, value) {for (const button of box.children) button.setAttribute("aria-pressed", String(button.value === value));}

  // A word looks through posts, or through the lists on their own tabs, so it is not carried between them.
  const list = value => ["found", "signs"].includes(value) ? value : "";
  function choose(value, clear = false) {
    if (clear || list(filter) !== list(value)) words = $("words").value = "";
    filter = value; press($("filters"), value); $("kinds").hidden = !list(value); return load();
  }

  // The groups of a list, each with the number of its entries.
  function drawGroups(label, names, totals, current, pick) {
    $("groups").setAttribute("aria-label", label);
    redraw($("groups"), () => $("groups").replaceChildren(...names.map(([name, title]) => {
      const button = node("button", "", title() + " · " + number(totals[name])); button.type = "button"; button.value = button.dataset.key = name;
      button.addEventListener("click", () => {pick(name); load();}); return button;
    })));
    press($("groups"), current);
  }

  function left(page, mine) {
    if (!page.waiting_chats) return [];
    const here = filter; setTimeout(() => {if (mine === ticket && filter === here) load();}, 300);
    return [node("p", "", tr("Reading saved messages… Chats left: {n}", {n: number(page.waiting_chats)}))];
  }

  function drawPicked(page) {
    const box = $("picked"); box.hidden = page?.matched === undefined;
    if (box.hidden) return;
    const clear = node("button", "button small", tr("Clear search")); clear.type = "button";
    clear.addEventListener("click", () => {picked = null; words = $("words").value = ""; load();});
    box.replaceChildren(...(picked ? [node("b", "", picked.shown)] : []), node("span", "", tr("Posts: {n}", {n: number(page.matched) + (page.more_matches ? "+" : "")})), clear);
  }

  const watching = (item, on) => {
    if (on && window.Notification?.permission === "default") Promise.resolve(Notification.requestPermission()).catch(() => {});
    return call("public-channels/findings/watch", {method: "POST", body: {kind: item.kind || "", value: item.value, on}});
  };

  // Nothing was found: the same words can be watched for.
  function nothing() {
    const box = node("div", "empty", filter === "signs" && !words ? tr("Nothing like this in the saved posts.") : tr("Nothing matches these filters."));
    if (words && !picked && (filter === "all" || filter === "found")) {
      const button = node("button", "button small", tr("Notify me if it appears")); button.type = "button";
      button.addEventListener("click", () => busy(button, async () => {await watching({value: words}, true); group = "watched"; await choose("found", true);}));
      box.append(button);
    }
    return box;
  }

  // Over plain HTTP from another device the browser offers only the old way to copy.
  async function copied(text) {
    if (navigator.clipboard) return navigator.clipboard.writeText(text);
    const field = node("textarea"), held = document.activeElement; field.value = text; field.style.position = "fixed"; document.body.append(field);
    field.select(); const done = document.execCommand("copy"); field.remove(); held?.focus({preventScroll: true}); if (!done) throw new Error(tr("Request failed"));
  }

  function find(item) {
    const line = node("article", "find"), value = node("button", "value", item.shown), about = node("div", "meta"), actions = node("div", "actions");
    value.type = "button"; value.dir = "ltr"; value.title = tr("Show messages");
    value.addEventListener("click", async () => {
      if (item.identity) {picked = item; choose("all"); return;}
      choose("all", true); words = $("words").value = item.value; load();
    });
    if (item.chain) about.append(node("span", "tag back", item.chain));
    if (item.sources?.includes("qr code")) about.append(node("span", "tag new", tr("QR code")));
    if (item.sources?.includes("recognized text")) about.append(node("span", "tag new", tr("Recognized text")));
    if (item.watched?.count) {
      const again = node("span", "again-count", tr("Seen again: {n}", {n: number(item.watched.count)}) + " · " + ago(item.watched.last_at) + " · " + titleOf(item.watched.last_chat));
      again.title = new Date(item.watched.last_at).toLocaleString(LANG); about.append(again);
    } else if (item.watched && group === "watched") about.append(node("span", "", tr("Not seen since it was added")));
    about.append(node("span", "", tr("Posts: {n}", {n: number(item.count)})));
    if (item.removed) about.append(node("span", "lost", tr("No longer shown: {n}", {n: number(item.removed)})));
    const names = item.chats.map(titleOf);
    const where = node("span", names.length > 1 ? "wide" : "", names.slice(0, 3).join(", ") + (names.length > 3 ? " +" + (names.length - 3) : ""));
    where.title = names.join(", "); about.append(where);
    if (item.last_seen) {
      const seen = node("span", "", ago(item.last_seen)); seen.title = new Date(item.first_seen).toLocaleString(LANG) + " – " + new Date(item.last_seen).toLocaleString(LANG);
      about.append(seen);
    }
    const act = (label, run) => {const button = node("button", "button small", label); button.type = "button"; button.addEventListener("click", () => busy(button, () => run(button))); actions.append(button);};
    if (item.kind === "telegram" && !channels.some(one => "@" + one.name.toLowerCase() === item.value.toLowerCase()))
      act(tr("Start watching"), () => watch([item.value]));
    act(tr(item.watched ? "Stop notifying" : "Notify me"), async () => {await watching(item, !item.watched); await load();});
    act(tr("Copy"), async button => {await copied(item.shown); button.textContent = tr("Copied");});
    const main = node("div", "body"); main.append(value, about); line.append(main, actions); return line;
  }

  async function finds(mine) {
    const ask = () => call("public-channels/findings?" + new URLSearchParams({group: group || "wallets", limit: shownFinds, ...within(), ...(words ? {q: words} : {})}));
    let page = await ask();
    const filled = Object.keys(GROUPS).find(name => name !== "watched" && page.totals[name]);
    if (filled && group !== "watched" && !page.totals[group || "wallets"]) {group = filled; page = await ask();}
    if (mine !== ticket) return;
    titles = {...titles, ...page.titles}; $("everywhere-label").hidden = !page.other_chats || chosen !== null;
    const hints = left(page, mine);
    if (group === "watched" && !page.notifications) {
      const line = node("p", "", tr("New matches are marked on this page. To get them by Telegram, email or another service, turn on notifications.") + " "), link = node("a", "", tr("Notifications"));
      link.href = "/extras/alerts"; line.append(link); hints.push(line);
    }
    if (!page.reads_codes && group === "wallets") hints.push(node("p", "", tr("QR codes in pictures are not read: install the optional part tgwitness[qr].")));
    $("hints").replaceChildren(...hints); $("hints").hidden = !hints.length;
    group ||= "wallets"; drawPicked(); newest = 0; cursor = null; mark = signature();
    if (same("list", filter, page, group, words, chosen, channels.map(one => one.name)) && $("feed").childElementCount) return;
    drawGroups(tr("Wallets and links"), Object.entries(GROUPS).filter(([name]) => name !== "watched" || page.totals.watched || group === name),
      page.totals, group, name => {group = name; shownFinds = 100;});
    $("csv").hidden = !filled || Boolean(words) || group === "watched"; $("more").hidden = !page.more || shownFinds >= 2000;
    $("feed").replaceChildren(...page.items.map(find));
    if (!page.items.length && !page.waiting_chats) $("feed").append(nothing());
  }

  // One text in several channels: where it was posted first and how much later the others followed.
  function copies(item) {
    const box = node("ul", "copies"), first = new Date(item.copies[0].at), all = item.copies.map((copy, index) => {
      const line = node("li"), channel = channels.find(one => one.chat_id === copy.chat), link = node("a", "", "#" + copy.message);
      link.href = channel ? "https://t.me/" + channel.name + "/" + copy.message : "/chats/" + copy.chat; link.target = "_blank"; link.rel = "noopener noreferrer";
      link.title = channel ? tr("Open the post in Telegram") : tr("Open chat");
      const time = node("time", "", index ? "+" + lasted((new Date(copy.at) - first) / 1000) : moment(copy.at)); time.dateTime = copy.at; time.title = new Date(copy.at).toLocaleString(LANG);
      line.append(time, node("b", "", titleOf(copy.chat)));
      if (copy.forwarded) line.append(node("span", "", tr("Forwarded")));
      if (copy.gone) line.append(node("span", "lost", tr("Disappeared")));
      line.append(link); return line;
    });
    box.append(...all.slice(0, 5));
    if (item.chats.length > 5) {
      const more = node("li"), button = node("button", "unfold", tr("Show more") + " · " + number(item.chats.length - 5)); button.type = "button";
      button.addEventListener("click", () => more.replaceWith(...all.slice(5), ...(item.chats.length > all.length ? [node("li", "", "+" + number(item.chats.length - all.length))] : [])));
      more.append(button); box.append(more);
    }
    return box;
  }

  function pattern(item) {
    const line = node("article", "find sign"), about = node("div", "meta"), main = node("div", "body"), actions = node("div", "actions");
    const fact = (text, cls = "") => about.append(node("span", cls, text)), text = node("div", "text clip");
    if (sign === "texts") {
      fact(tr("Channels: {n}", {n: number(item.chats.length)}), "tag new"); fact(tr("Posts: {n}", {n: number(item.count)}));
      if (item.varied) fact(tr("Links, names or numbers differ"), "tag edited");
      if (item.reworded) fact(tr("A few words differ"));
      if (item.forwarded) fact(tr("Forwarded: {n}", {n: number(item.forwarded)}));
      if (item.removed) fact(tr("Disappeared: {n}", {n: number(item.removed)}), "lost");
      text.textContent = item.text; main.append(about, fold(text), copies(item));
    } else if (sign === "swaps") {
      if (item.short) fact(tr("A short text became a long one"), "tag edited");
      fact(titleOf(item.chats[0]), "wide"); fact(moment(item.at));
      if (item.seconds !== null) fact(tr("Edited {time} after posting", {time: lasted(item.seconds)}));
      main.append(about);
      for (const one of item.replaced) {
        // The arrow points to the new value in every language.
        const values = node("p", "values"); values.dir = "ltr"; const side = (kind, list) => {const part = node(kind, "", list.join(", ")); part.dir = "ltr"; return part;};
        values.append(side("del", one.before), " → ", side("ins", one.after)); main.append(values);
      }
      for (const [kind, part] of difference(item.before, item.text)) text.append(kind ? node(kind, "", part) : part);
      main.append(fold(text));
    } else {
      fact(tr("Posts: {n}", {n: number(item.count)}), "tag gone"); fact(titleOf(item.chats[0]), "wide");
      fact(moment(item.first_at) + (item.first_at.slice(0, 16) === item.last_at.slice(0, 16) ? "" : " – " + moment(item.last_at)));
      if (item.returned) fact(tr("Returned: {n}", {n: number(item.returned)}));
      main.append(about, ...item.samples.map(one => node("div", "text sample", one)));
    }
    const show = node("button", "button small", tr("Show messages")); show.type = "button";
    show.addEventListener("click", () => {
      picked = {identity: item.identity, shown: SIGNS[sign][0]() + (item.text ? ": " + item.text.slice(0, 80) + (item.text.length > 80 ? "…" : "") : "")};
      select(null); choose("all");
    });
    actions.append(show); line.append(main, actions); return line;
  }

  async function signs(mine) {
    const ask = () => call("public-channels/patterns?" + new URLSearchParams({group: sign, limit: shownSigns, ...within(), ...(words ? {q: words} : {})}));
    if (!signChosen) sign = "texts";
    let page = await ask();
    if (mine !== ticket) return;
    // Until someone chooses a group, the first one with entries is shown, once every channel has been read.
    const filled = Object.keys(SIGNS).find(name => page.totals[name]);
    if (!signChosen && filled && filled !== sign && !page.waiting_chats) {sign = filled; page = await ask();}
    if (mine !== ticket) return;
    titles = {...titles, ...page.titles}; $("everywhere-label").hidden = !page.other_chats || chosen !== null;
    $("hints").replaceChildren(...left(page, mine), node("p", "", SIGNS[sign][1]())); $("hints").hidden = false;
    drawPicked(); newest = 0; cursor = null; mark = signature();
    if (same("list", filter, page, sign, words, chosen, channels.map(one => one.name)) && $("feed").childElementCount) return;
    drawGroups(tr("Analysis"), Object.entries(SIGNS).map(([name, [title]]) => [name, title]), page.totals, sign, name => {sign = name; signChosen = true; shownSigns = 50;});
    $("csv").hidden = true; $("more").hidden = !page.more || shownSigns >= 1000;
    $("feed").replaceChildren(...page.items.map(sign === "contacts" ? find : pattern));
    if (!page.items.length && !page.waiting_chats) $("feed").append(nothing());
  }

  async function load(append = false) {
    const mine = ++ticket, seen = signature(); $("feed").setAttribute("aria-busy", "true");
    try {
      if (filter === "found") {if (append) shownFinds += 100; await finds(mine); return;}
      if (filter === "signs") {if (append) shownSigns += 50; await signs(mine); return;}
      $("hints").hidden = filter !== "partial"; delete drawn.list;
      if (filter === "partial") $("hints").replaceChildren(node("p", "", tr("A witness was watching but has no record of these. Only an account that joined the channel gets every change at once; otherwise the channel is read at intervals, and what changed in between is missed. Deletion or concealment takes more evidence than a missing record.")));
      const page = await call("public-channels/feed?" + query(append && cursor ? {before: cursor} : {}));
      if (mine !== ticket) return;
      titles = {...titles, ...page.titles}; labels = {...labels, ...page.labels};
      if (!append) {for (const url of objects) URL.revokeObjectURL(url); objects = []; $("feed").replaceChildren(); newest = page.items.length ? latest(page.items) : 0;}
      const tail = $("feed").lastElementChild, first = page.items[0];
      // An album that continues on the next page stays one post.
      if (append && first && album(first) && tail?.items && album(tail.items[0]) === album(first)) {page.items.unshift(...tail.items); tail.remove();}
      $("feed").append(...rows(page.items));
      if (!$("feed").childElementCount) $("feed").append(nothing());
      cursor = page.next_before; $("more").hidden = !cursor; if (!append) mark = seen; drawPicked(page);
    } catch (error) {if (mine === ticket) {say(error.message, true); broken = true;}}
    finally {if (mine === ticket) $("feed").removeAttribute("aria-busy");}
  }

  // New records go on top without moving what is being read; a long backlog reloads the list instead.
  async function fresh() {
    const seen = signature(); if (seen === mark) return;
    if (!newest) {await load(); return;}
    const mine = ticket, page = await call("public-channels/feed?" + query({}));
    if (mine !== ticket) return;
    labels = {...labels, ...page.labels};
    const shown = new Map([...$("feed").children].flatMap(line => (line.items || []).map(item => [place(item), line])));
    const added = page.items.filter(item => item.seq > (newest[item.workspace || ROOT] || 0) && !shown.has(place(item)));
    if (added.length === page.items.length && page.next_before) {await load(); return;}
    newest = latest(added, newest); mark = seen;
    // Another witness recorded something already on the page: its line is drawn again with the new count.
    for (const item of page.items) {
      const line = shown.get(place(item)), before = line?.items.length === 1 && line.items[0];
      if (!before || JSON.stringify([before.witnesses, before.absent]) === JSON.stringify([item.witnesses, item.absent]) || line.querySelector(".seen:not([hidden])")) continue;
      line.replaceWith(row([item]));
    }
    // A record that says more took the place of one shown before.
    if (page.labels) {
      const now = new Set(page.items.map(place)), oldest = page.items.at(-1);
      for (const line of [...$("feed").children].slice(0, page.items.length)) if (line.items && line.items.every(item => item.message_id && !now.has(place(item))
        && page.items.some(other => other !== oldest && other.chat_id === item.chat_id && other.message_id === item.message_id && other.text === item.text))) line.remove();
    }
    $("feed").querySelector(":scope > .empty")?.remove(); $("feed").prepend(...rows(added, true));
    // A page left open for days does not grow without end.
    if ($("feed").childElementCount > 400 && scrollY < 200) await load();
  }

  let boards = 0;
  async function tick() {
    clearTimeout(timer);
    try {
      // What a button brought meanwhile is newer than this answer.
      const before = boards, state = await call("public-channels");
      if (broken) say("");
      if (document.hidden) drawAgain(state.seen_again); else {if (boards === before) showBoard(state); if (channels.length) await fresh();}
    } catch (error) {if (storedToken()) {say(error.message, true); broken = true;}}
    if (storedToken()) timer = setTimeout(tick, document.hidden ? 30000 : channels.some(item => item.loading_history || item.waiting_files) ? 3000 : 10000);
  }

  // The language is one setting for the whole panel; a language in the address is a choice made just now.
  let preferences = null;
  window.tgwSaveLanguage = async language => {
    if (preferences && preferences.language !== language) preferences = (await call("preferences", {method: "POST", body: {...preferences, language}})).saved;
  };
  async function speak() {
    preferences = (await call("preferences").catch(() => null))?.saved || null;
    if (!preferences || preferences.language === LANG) return true;
    if (new URLSearchParams(location.search).get("lang") === LANG) {await window.tgwSaveLanguage(LANG); return true;}
    await setLanguage(preferences.language); return false;
  }

  async function open() {
    if (!await speak()) return;
    // The panel opens this page at one channel by its number.
    if (location.hash) chosen = Number(location.hash.slice(1));
    showBoard(await call("public-channels")); say("");
    if (channels.length) await load(); tick();
    if (!channels.length && matchMedia("(pointer: fine)").matches) $("link").focus();
  }

  $("login").addEventListener("submit", event => {
    event.preventDefault();
    busy($("login").querySelector("button"), async () => {
      const response = await fetch("/api/access/login", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({token: $("token").value.trim()})})
        .catch(() => {throw new Error(tr("The panel did not answer. Check that TgWitness is running and that this device can reach it."));});
      const result = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(typeof result.detail === "string" ? tr(result.detail) : tr("Request failed"));
      remember(result.session); $("token").value = ""; await open();
    });
  });
  const add = () => busy($("add-button"), async () => {
    const text = $("link").value, refused = await watch([...new Set(text.split(/[\s,;]+/).filter(Boolean))]);
    // What was typed meanwhile stays, after the links that were refused.
    const now = $("link").value, more = now === text ? "" : now.startsWith(text) ? now.slice(text.length) : now;
    $("link").value = [...refused, more.replace(/^[\s,;]+/, "")].filter(Boolean).join(" ");
  });
  // Without the permission nothing can be read yet: the question comes first, and the answer carries on with the link.
  $("add").addEventListener("submit", event => {
    event.preventDefault(); const text = $("link").value.trim();
    if (topic(text)) {
      named = NAME.test(text) ? text : null; results = null; $("look-words").value = text.slice(0, 80); $("link").value = ""; $("look-note").textContent = ""; say(""); showCatalogue(true); drawFound();
      if (!$("look-form").hidden) busy($("look-button"), lookUp);
      if (named) $("look-list").querySelector("button:not([aria-expanded]):not(:disabled)")?.focus();
      return;
    }
    if (allowed()) add();
  });
  $("look").addEventListener("click", () => showCatalogue($("catalogue").hidden));
  $("look-form").addEventListener("submit", event => {event.preventDefault(); named = null; if ($("look-words").value.trim()) busy($("look-button"), lookUp);});
  const permit = (button, on) => busy(button, async () => {
    if (on && !allowed()) return;
    showBoard(await call("public-channels/search/permission", {method: "POST", body: {on}})); say("");
    $("look-note").textContent = ""; if (!on) return;
    $("look-words").focus(); if ($("look-words").value.trim()) await lookUp();
  });
  $("look-allow").addEventListener("click", () => permit($("look-allow"), true));
  $("look-off").addEventListener("click", () => permit($("look-off"), false));
  // A list copied from a document has one link per line; the field itself would join the lines.
  $("link").addEventListener("paste", event => {
    const text = event.clipboardData.getData("text"); if (!/\n/.test(text.trim())) return;
    event.preventDefault(); $("link").setRangeText(text.trim().split(/[\s,;]+/).join(", "), $("link").selectionStart, $("link").selectionEnd, "end");
  });
  const search = () => {
    clearTimeout(typing); const text = $("words").value.trim(); if (text === words && !picked) return;
    words = text; picked = null; load();
  };
  $("search").addEventListener("submit", event => {event.preventDefault(); search();});
  $("words").addEventListener("input", () => {clearTimeout(typing); typing = setTimeout(search, 350);});
  $("everywhere").addEventListener("change", () => {shownFinds = 100; shownSigns = 50; load();});
  $("csv").addEventListener("click", () => busy($("csv"), async () => keep(await call("public-channels/findings.csv?" + new URLSearchParams(within()), {raw: true}), "findings.csv")));
  $("allow").addEventListener("click", () => busy($("allow"), async () => {
    showBoard(await call("public-channels/route", {method: "POST", body: {direct: true}}));
    if ($("link").value.trim() && $("consent").hidden) await add(); else $("link").focus();
  }));
  $("direct-off").addEventListener("click", () => busy($("direct-off"), async () => showBoard(await call("public-channels/route", {method: "POST", body: {direct: false}}))));
  $("more").addEventListener("click", () => busy($("more"), () => load(true)));
  document.addEventListener("visibilitychange", () => {if (!document.hidden && storedToken()) tick();});

  for (const [value, label] of [["page", tr("Latest posts")], ["100", tr("About {n} posts", {n: number(100)})], ["500", tr("About {n} posts", {n: number(500)})], ["all", tr("Full history")]])
    $("history").append(new Option(label, value, value === "100", value === "100"));
  for (const [value, label] of [["all", tr("All")], ["missing", tr("Disappeared")], ["edited", tr("Rewritten")], ["new", tr("New posts")], ["partial", tr("Not seen by everyone")], ["found", tr("Wallets and links")], ["signs", tr("Analysis")]]) {
    const button = node("button", "", label); button.type = "button"; button.value = value; button.setAttribute("aria-pressed", String(value === filter));
    button.addEventListener("click", () => choose(value)); button.hidden = value === "partial";
    $("filters").append(button);
  }
  try {small(localStorage.getItem(SMALL) === "1");} catch {}
  const clock = () => {$("clock").textContent = new Date().toISOString().slice(11, 19) + " UTC";};
  clock(); setInterval(clock, 1000);

  (async () => {
    if (!storedToken()) {
      const demo = await fetch("/api/demo-access", {cache: "no-store", credentials: "omit"}).then(r => r.ok ? r.json() : null).catch(() => null);
      if (demo?.available) remember(demo.token); else {showLogin(); return;}
    }
    try {await open();} catch (error) {if (storedToken()) say(error.message, true);}
  })();
})();
