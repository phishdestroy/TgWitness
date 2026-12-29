// What protects the record for the goal of this workspace, and what is still missing.
export function createProtection({node, tr, json, may, status, query, go, goalName, chooseGoal}) {
  let data = null, key = '', loadedAt = 0, request = 0;
  const button = (cls, text) => { const b = node('button', cls, text); b.type = 'button'; return b; };

  const wizard = node('dialog', 'protection-dialog tsa-wizard');
  wizard.id = 'tsa-wizard'; wizard.setAttribute('aria-labelledby', 'tsa-wizard-title');
  document.body.append(wizard);

  const card = node('section', 'card padded protection-card');
  card.id = 'protection-card'; card.hidden = true; card.setAttribute('aria-labelledby', 'protection-card-title');
  query('#extras-overview .extras-intro')[0]?.after(card);

  function rows(layers) {
    const list = node('ul', 'protection-layers');
    for (const layer of layers) {
      const row = node('li', 'protection-layer ' + layer.state);
      const mark = node('span', 'protection-mark', {on: '✓', pending: '…', off: '○'}[layer.state]);
      mark.setAttribute('aria-hidden', 'true');
      const text = node('span', 'protection-text');
      text.append(node('span', '', tr(layer.name)),
        node('small', '', layer.place ? tr({on: 'On', pending: 'Waiting for confirmation', off: 'Off'}[layer.state]) : tr('Built in')));
      row.append(mark, text);
      if (layer.place && (layer.state === 'off' || layer.state === 'pending' && layer.place !== 'wizard:timestamps') && may('settings')) {
        const setup = button('quiet', tr('Set up'));
        setup.setAttribute('aria-label', tr('Set up') + ': ' + tr(layer.name));
        setup.addEventListener('click', () => open(layer.place));
        row.append(setup);
      }
      list.append(row);
    }
    return list;
  }

  function render() {
    card.hidden = !data;
    const signature = data ? JSON.stringify([data, may('settings')]) : '';
    if (!data || card.dataset.signature === signature) return;
    card.dataset.signature = signature;
    const wasOpen = card.querySelector('details')?.open;
    card.replaceChildren();
    const head = node('div', 'card-heading compact'), title = node('h2', '', tr('Protection level'));
    title.id = 'protection-card-title'; head.append(title);
    if (may('settings')) {
      const change = button('secondary', tr(data.goal ? 'Change goal' : 'Choose a goal'));
      change.addEventListener('click', chooseGoal); head.append(change);
    }
    const count = tr('{active} of {total} layers ({percent}%)', {active: data.active, total: data.total, percent: Math.round(100 * data.active / data.total)});
    const bar = node('div', 'protection-bar'), fill = node('span', '');
    fill.style.width = 100 * data.active / data.total + '%'; bar.append(fill);
    bar.setAttribute('role', 'img'); bar.setAttribute('aria-label', count);
    card.append(head, node('p', 'protection-summary', (data.goal ? goalName(data.goal) : tr('No goal chosen')) + ' · ' + count), bar);
    const needed = data.layers.filter(layer => layer.needed), missing = needed.filter(layer => layer.state !== 'on');
    if (!data.goal) card.append(node('p', 'hint', tr('A goal sets files, timestamps and notifications at once. You can undo it right after.')));
    else if (missing.length) card.append(node('h3', '', tr('Still missing for this goal')), rows(missing));
    else card.append(node('p', 'protection-done', tr('Everything this goal needs is on.')));
    const details = node('details', 'protection-details'), summary = node('summary', '', tr('The {total} protection layers', {total: data.layers.length}));
    details.append(summary, node('h3', '', tr('Already on')), rows(needed.filter(layer => layer.state === 'on')),
      node('h3', '', tr('Stronger still, optional')), rows(data.layers.filter(layer => !layer.needed || !data.goal && layer.state !== 'on')));
    details.open = !!wasOpen;
    card.append(details);
  }

  async function load(force = false) {
    if (!status() || window.TGW_ONLINE_DEMO && !force) { data = null; render(); return; }
    const mine = ++request, wanted = key;
    let result = null;
    try { result = await json('protection'); } catch { /* the card stays hidden */ }
    if (mine !== request || wanted !== key) return;
    data = result; loadedAt = Date.now(); render();
  }

  function reset() {
    wizardRun++; request++;
    if (wizard.open) wizard.close();
  }

  function sync(sessionKey) {
    if (sessionKey !== key) { reset(); key = sessionKey; data = null; render(); void load(); return; }
    if (Date.now() - loadedAt > 60000) void load();
  }

  function open(place) {
    if (place === 'wizard:timestamps') openWizard(); else go(place);
  }

  let wizardRun = 0;
  async function openWizard() {
    const run = ++wizardRun;
    wizard.replaceChildren();
    const head = node('div', 'protection-dialog-head'), title = node('h2', '', tr('Turn on trusted timestamps')), close = button('quiet', '×');
    title.id = 'tsa-wizard-title'; close.setAttribute('aria-label', tr('Close'));
    close.addEventListener('click', () => wizard.close());
    head.append(title, close);
    const steps = node('ol', 'tsa-steps'), body = node('div', 'tsa-body'), result = node('div', 'tsa-result');
    result.setAttribute('role', 'status');
    for (const text of [tr('Choose the services'), tr('Turn on and timestamp the current checkpoint'), tr('Check the answer')])
      steps.append(node('li', '', text));
    wizard.append(head, steps, body, result);
    if (!wizard.open) wizard.showModal();
    const step = n => [...steps.children].forEach((item, i) => { item.classList.toggle('current', i === n); item.classList.toggle('complete', i < n); });
    step(0);
    if (status()?.demo) { body.append(node('p', 'hint', tr('Evidence mode works in a real workspace, not in the demo.'))); return; }
    let evidence;
    try { evidence = await json('evidence'); } catch (error) { body.append(node('p', 'form-error', error.message)); return; }
    if (run !== wizardRun) return;
    const saved = evidence.settings, settings = saved.tsa_urls.length || saved.ots_calendars.length ? saved : {...saved, ...evidence.defaults};
    body.append(node('p', 'muted', tr('Only the SHA-256 of each signed checkpoint is sent, through this workspace\'s connection route. The answers are kept with the checkpoints, travel in evidence exports and are checked by verify.py.')));
    const services = node('ul', 'tsa-services');
    for (const url of settings.tsa_urls) services.append(node('li', '', 'RFC 3161 · ' + url));
    for (const url of settings.ots_calendars) services.append(node('li', '', 'OpenTimestamps · ' + url));
    body.append(services);
    const actions = node('div', 'tsa-actions'), start = button('primary', tr(evidence.settings.enabled ? 'Timestamp the current checkpoint' : 'Turn on and timestamp')),
      edit = button('quiet', tr('Edit the services'));
    edit.addEventListener('click', () => { wizard.close(); go('extras:evidence'); });
    actions.append(start, edit); body.append(actions);
    if (evidence.route_problem) {
      start.disabled = true;
      const problem = node('p', 'form-error', tr(evidence.route_problem)), fix = button('secondary', tr('Open connection settings'));
      fix.addEventListener('click', () => { wizard.close(); go('connection'); });
      body.append(problem, fix);
      return;
    }
    start.addEventListener('click', async () => {
      start.disabled = true; step(1);
      try {
        if (evidence.settings.enabled) await json('evidence/anchor', {});
        else await json('evidence', {enabled: true, interval_minutes: settings.interval_minutes, tsa_urls: settings.tsa_urls, ots_calendars: settings.ots_calendars});
      } catch (error) { start.disabled = false; result.replaceChildren(node('p', 'form-error', error.message)); return; }
      result.replaceChildren(node('p', 'hint', tr('Sending the checkpoint hash to timestamp services…')));
      const deadline = Date.now() + 90000;
      while (run === wizardRun && wizard.open && Date.now() < deadline) {
        await new Promise(resolve => setTimeout(resolve, 2000));
        let state;
        try { state = await json('evidence'); } catch { continue; }
        const health = state.health;
        if (state.busy || ['first_pending', 'sending', 'no_checkpoint'].includes(health.reason)) continue;
        step(2); showAnswer(result, state); void load(true);
        return;
      }
      if (run === wizardRun) result.replaceChildren(node('p', 'hint', tr('No answer yet. The timestamps keep running in the background; check Extras → Evidence later.')));
    });
  }

  function showAnswer(box, state) {
    const verified = (state.last?.results || []).filter(r => r.ok && r.kind === 'rfc3161');
    const pending = (state.last?.results || []).filter(r => r.ok && r.kind === 'opentimestamps');
    const failed = (state.last?.results || []).filter(r => !r.ok);
    box.replaceChildren();
    if (verified.length) box.append(node('p', 'tsa-ok', tr('Verified timestamps: {list}.', {list: verified.map(r => new URL(r.service).hostname).join(', ')})));
    if (pending.length) box.append(node('p', 'hint', tr('OpenTimestamps proofs received; Bitcoin confirms them within hours.')));
    if (failed.length) box.append(node('p', 'form-error', tr('No valid answer from: {list}.', {list: failed.map(r => new URL(r.service).hostname + ' — ' + r.error).join('; ')})));
    if (!verified.length && !pending.length && !failed.length) box.append(node('p', 'hint', tr('Every service has already answered for the latest checkpoint.')));
    const done = button('secondary', tr('Done'));
    done.addEventListener('click', () => wizard.close());
    box.append(done);
  }

  return {sync, reset, refresh: () => load(), openWizard};
}
