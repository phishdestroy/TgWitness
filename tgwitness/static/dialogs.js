(() => {
  const t = (text, vars) => (typeof tr === "function" ? tr(text, vars) : text);
  const active = new Set();
  let serial = 0;
  const mac = /Mac|iPhone|iPad/.test(navigator.platform);

  function open({title, message, danger, confirmText, field, expected, choices, choicesLabel, alternative, copy, opener: origin}) {
    return new Promise(resolve => {
      const dialog = document.createElement("dialog"), opener = origin || document.activeElement, id = "panel-dialog-" + ++serial;
      dialog.className = "export-dialog panel-dialog";
      dialog.setAttribute("aria-labelledby", "panel-dialog-title");
      const form = document.createElement("form");
      form.method = "dialog";
      const heading = document.createElement("h2");
      heading.id = "panel-dialog-title";
      heading.textContent = title || t(danger ? "Please confirm" : "Confirm");
      form.append(heading);
      const described = [];
      for (const part of String(message || "").split("\n\n").filter(Boolean)) {
        const paragraph = document.createElement("p");
        paragraph.className = "panel-dialog-text";
        paragraph.id = id + "-text-" + described.length;
        paragraph.textContent = part;
        form.append(paragraph);
        described.push(paragraph.id);
      }
      if (described.length) dialog.setAttribute("aria-describedby", described.join(" "));
      let input = null;
      if (field) {
        const label = document.createElement("label");
        label.className = "panel-dialog-field";
        label.textContent = field.label || "";
        input = document.createElement("input");
        input.type = field.type === "password" ? "password" : "text";
        input.value = field.value || "";
        input.maxLength = field.maxLength || 200;
        input.autocomplete = field.autocomplete || "off";
        if (field.placeholder) input.placeholder = field.placeholder;
        label.append(input);
        form.append(label);
      }
      if (copy !== undefined) {
        const box = document.createElement("div");
        box.className = "panel-dialog-field";
        input = document.createElement(copy.includes("\n") ? "textarea" : "input");
        input.readOnly = true;
        input.spellcheck = false;
        input.value = copy;
        input.setAttribute("aria-labelledby", "panel-dialog-title");
        if (input.tagName === "TEXTAREA") input.rows = Math.min(8, copy.split("\n").length);
        box.append(input);
        form.append(box);
      }
      let boxes = null;
      if (choices?.length) {
        const set = document.createElement("fieldset");
        set.className = "panel-dialog-choices";
        const legend = document.createElement("legend");
        legend.textContent = choicesLabel || "";
        set.append(legend);
        boxes = choices.map(choice => {
          const row = document.createElement("label"), box = document.createElement("input");
          row.className = "check-label";
          box.type = "checkbox"; box.value = choice.value; box.checked = !!choice.checked;
          row.append(box, document.createTextNode(" " + choice.label));
          set.append(row);
          return box;
        });
        form.append(set);
      }
      const actions = document.createElement("div");
      actions.className = "export-dialog-actions";
      const cancel = document.createElement("button");
      cancel.type = "button";
      cancel.className = "secondary";
      cancel.textContent = t("Cancel");
      const accept = document.createElement("button");
      accept.type = "submit";
      accept.className = danger ? "danger" : "primary";
      accept.textContent = confirmText || t("OK");
      if (copy === undefined) actions.append(cancel);
      if (alternative) {
        const other = document.createElement("button");
        other.type = "button";
        other.className = "secondary";
        other.textContent = alternative;
        other.addEventListener("click", () => { result = "alternative"; dialog.close(); });
        actions.append(other);
      }
      actions.append(accept);
      form.append(actions);
      dialog.append(form);

      const value = () => (input ? (input.type === "password" ? input.value : input.value.trim()) : "");
      const ready = () => {
        if (expected !== undefined) accept.disabled = value() !== expected;
        else if (field?.required) accept.disabled = !value();
      };
      let result = null;
      const dismiss = () => { result = null; if (dialog.open) dialog.close(); };
      active.add(dismiss);
      input?.addEventListener("input", ready);
      cancel.addEventListener("click", () => dialog.close());
      form.addEventListener("submit", event => {
        if (accept.disabled) { event.preventDefault(); return; }
        result = input ? value() : choices ? (boxes || []).filter(box => box.checked).map(box => box.value) : true;
      });
      dialog.addEventListener("close", () => {
        active.delete(dismiss);
        if (input) input.value = "";
        dialog.remove();
        if (result === "alternative") resolve("alternative");
        else if (expected !== undefined) resolve(result === expected);
        else if (choices) resolve(Array.isArray(result) ? result : null);
        else resolve(input ? result : result === true);
        // A command that waits on the dialog is usually disabled meanwhile, so the browser cannot return focus to it.
        setTimeout(() => {
          if (opener && opener !== document.body && opener.isConnected && !opener.disabled &&
              (!document.activeElement || document.activeElement === document.body)) opener.focus({preventScroll: true});
        });
      });
      document.body.append(dialog);
      ready();
      dialog.showModal();
      (input || (danger ? cancel : accept)).focus();
      if (copy !== undefined) input.select();
    });
  }

  function legacyCopy(text) {
    const area = document.createElement("textarea"), focused = document.activeElement;
    area.value = text;
    area.readOnly = true;
    area.tabIndex = -1;
    area.setAttribute("aria-hidden", "true");
    area.style.cssText = "position:fixed;top:0;left:0;width:1px;height:1px;opacity:0;pointer-events:none";
    (document.querySelector("dialog:modal") || document.body).append(area);
    let done = false;
    try { area.focus({preventScroll: true}); area.select(); done = document.execCommand("copy") === true; } catch {}
    area.remove();
    if (focused && focused !== document.body && focused.isConnected) focused.focus({preventScroll: true});
    return done;
  }

  async function copyText(text, label, options = {}) {
    const value = String(text ?? ""), opener = options.opener || document.activeElement;
    const notify = options.notify || (typeof toast === "function" ? message => toast(message) : () => {});
    let done = false;
    if (navigator.clipboard?.writeText && window.isSecureContext) {
      try { await navigator.clipboard.writeText(value); done = true; } catch {}
    }
    if (!done) done = legacyCopy(value);
    if (done) { notify(options.done || t("Copied: {label}", {label})); return true; }
    open({title: label, message: t("Copy it manually: {keys}", {keys: mac ? "Cmd+C" : "Ctrl+C"}), confirmText: t("Close"), copy: value, opener});
    return false;
  }

  window.TgWitnessDialogs = {
    confirm: (message, options = {}) => open({...options, message}),
    prompt: (message, options = {}) => open({...options, message, field: {label: options.label, value: options.value,
      placeholder: options.placeholder, maxLength: options.maxLength, required: options.required !== false,
      type: options.type, autocomplete: options.autocomplete}}),
    typed: (message, expected, options = {}) => open({...options, message, danger: true, expected,
      field: {label: options.label || t("Type the name to confirm"), placeholder: expected, maxLength: 300}}),
    choose: (message, options = {}) => open({...options, message, choices: options.choices || []}),
    copyText,
    closeAll: () => { for (const dismiss of [...active]) dismiss(); },
  };
})();
