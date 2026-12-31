"use strict";
(() => {
  const $ = id => document.getElementById(id);
  const base = document.currentScript?.src || location.href;
  const say = (text, vars) => typeof window.tr === "function" ? window.tr(text, vars) : text;
  const TOKEN = "tgwitness-token";
  const map = (() => {
    try {return JSON.parse(document.querySelector('script[type="importmap"]')?.textContent || "{}");}
    catch {return {};}
  })();
  const loaded = new Map();

  function loadScripts(names, from = base) {
    return Promise.all(names.map(name => {
      const url = new URL(name, from);
      if (!loaded.has(url.href)) loaded.set(url.href, new Promise((resolve, reject) => {
        const address = url.pathname + url.search, kept = map.imports?.[address] || address;
        const script = document.createElement("script"), hash = map.integrity?.[kept];
        script.src = new URL(kept, url).href; script.async = false;
        if (hash) {script.integrity = hash; script.crossOrigin = "anonymous";}
        script.onload = resolve;
        script.onerror = () => {loaded.delete(url.href); reject(new Error(say("Could not load data")));};
        document.head.append(script);
      }));
      return loaded.get(url.href);
    }));
  }
  window.tgwLoadScripts = loadScripts;

  const listening = new AbortController(), on = {signal: listening.signal};
  let started = null;

  function enableStyles() {
    return Promise.all([...document.querySelectorAll("link[data-workspace-style][disabled]")].map(link => new Promise(resolve => {
      link.addEventListener("load", resolve, {once: true}); link.addEventListener("error", resolve, {once: true});
      link.disabled = false; setTimeout(resolve, 8000);
    })));
  }

  function insertWorkspace() {
    const template = $("workspace-template");
    if (!template) return;
    const content = template.content.cloneNode(true), added = [...content.children];
    template.replaceWith(content);
    for (const element of added) {window.tgwTranslate?.(element); window.tgwThemeBind?.(element);}
  }

  function startWorkspace() {
    started ??= (async () => {
      listening.abort();
      await enableStyles();
      insertWorkspace();
      await loadScripts(["privacy.js?v=4", "chat-safety.js?v=3", "app.js?v=0.9.3-alike22"]);
    })().catch(error => {
      started = null; document.documentElement.dataset.session = "none";
      $("login-error").textContent = error.message;
    });
    return started;
  }
  window.tgwStartWorkspace = startWorkspace;

  function reveal(visible) {
    const field = $("panel-token"), toggle = $("panel-token-reveal");
    field.type = visible ? "text" : "password";
    toggle.setAttribute("aria-pressed", String(visible));
    toggle.setAttribute("aria-label", say(visible ? "Hide token" : "Show token")); toggle.title = say(visible ? "Hide token" : "Show token");
  }

  function storedToken() {
    try {return sessionStorage.getItem(TOKEN) || "";} catch {return "";}
  }

  async function answer(response) {
    const result = await response.json().catch(() => ({}));
    if (response.ok) return result;
    const detail = typeof result.detail === "string" ? say(result.detail)
      : [502, 503, 504].includes(response.status) ? say("The panel did not answer. Check that TgWitness is running and that this device can reach it.")
      : say("Request failed") + " · HTTP " + response.status;
    const error = new Error(detail); error.status = response.status;
    throw error;
  }

  async function signIn(event) {
    event.preventDefault();
    const field = $("panel-token"), message = $("login-error");
    const button = event.submitter || $("unlock-form").querySelector('button[type="submit"]'), entered = field.value.trim();
    message.textContent = ""; button.disabled = true; button.setAttribute("aria-busy", "true");
    try {
      let response;
      try {
        response = await fetch("/api/access/login", {method: "POST", headers: {"Content-Type": "application/json"},
          body: JSON.stringify({token: entered}), cache: "no-store"});
      } catch {
        throw new Error(say("The panel did not answer. Check that TgWitness is running and that this device can reach it."));
      }
      const result = await answer(response);
      sessionStorage.setItem(TOKEN, result.session);
      document.documentElement.dataset.session = "pending";
      await startWorkspace();
    } catch (error) {
      message.textContent = error.message;
      if (error.status === 401 || error.status === 403) {
        field.value = entered; field.setAttribute("aria-invalid", "true"); field.focus(); field.select();
      }
    } finally {button.disabled = false; button.removeAttribute("aria-busy");}
  }

  async function offerDemo() {
    try {
      const response = await fetch("/api/demo-access", {cache: "no-store", credentials: "omit"});
      const entry = response.ok ? await response.json() : {};
      if (!entry.available || started || storedToken()) return;
      $("unlock-form").hidden = true; $("open-demo").hidden = false;
      $("gate-description").textContent = say("Explore fictional messages, saved edits, deletion notices and verifiable exports. No Telegram account is connected.");
      $("gate-help").textContent = say("For your own groups, start your own panel with tgwitness and a separate data directory. Demo data cannot be converted into a real investigation.");
      sessionStorage.setItem("tgwitness-demo-token", entry.token);
      sessionStorage.setItem(TOKEN, entry.token);
      document.documentElement.dataset.session = "pending";
      await startWorkspace();
    } catch {
      return;
    }
  }

  function prepare() {
    if (storedToken()) {startWorkspace(); return;}
    const field = $("panel-token");
    $("panel-token-reveal").addEventListener("click", () => {reveal(field.type === "password"); field.focus();}, on);
    field.addEventListener("input", () => field.removeAttribute("aria-invalid"), on);
    field.addEventListener("paste", event => {
      const text = event.clipboardData?.getData("text");
      if (!text || text === text.trim()) return;
      event.preventDefault();
      field.setRangeText(text.trim(), field.selectionStart ?? field.value.length, field.selectionEnd ?? field.value.length, "end");
      field.dispatchEvent(new Event("input", {bubbles: true}));
    }, on);
    $("unlock-form").addEventListener("submit", signIn, on);
    offerDemo();
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", prepare, {once: true});
  else prepare();
})();
