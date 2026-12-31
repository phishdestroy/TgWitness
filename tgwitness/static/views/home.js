import {createTrustCard} from '../components/trust-card.js?v=3';
const TASKS = {
  observation: ['Observing live updates', 'Connection changes and signing out', 'Background history, account archives, reading saved messages, search and reports', 'Pause observation', 'collector/stop'],
  starting_observation: ['Starting observation', 'Other Telegram tasks until observation has started', 'Reading saved messages and reports', null, null],
  history: ['Loading full history', 'Other acquisitions and connection changes', 'Live observation, reading saved messages and reports', 'Pause history', 'history/pause'],
  chat_export: ['Exporting a chat', 'Other exports, full history and connection changes', 'Observation, reading saved messages and reports', 'Cancel export', null],
  export: ['Running an account or multi-account export', 'Other acquisitions and connection changes', 'Live observation for account archives, reading saved messages and reports', 'Open exports', null],
  loading_messages: ['Loading messages of a chat', 'Other Telegram tasks for a moment', 'Everything else', null, null],
  measuring_chat: ['Measuring a chat for export', 'Other Telegram tasks for a moment', 'Everything else', null, null],
  planning_export: ['Planning an export', 'Other Telegram tasks for a moment', 'Everything else', null, null],
  checking_export: ['Checking export settings', 'Other Telegram tasks for a moment', 'Everything else', null, null],
  profile_photo: ['Loading a profile photo', 'Other Telegram tasks for a moment', 'Everything else', null, null],
  panel_action: ['Running a panel action', 'Other Telegram tasks for a moment', 'Everything else', null, null],
  profiling: ['Collecting people profiles', 'Nothing; exports and full history pause it', 'Everything else', 'Pause', 'profiling/pause'],
  connection_change: ['Changing the connection', 'All Telegram tasks until the new connection is checked', 'Reading saved messages and reports', null, null],
  sign_in_required: ['Telegram signed this account out', 'All Telegram tasks until you sign in again', 'Reading saved messages, reports and exports of saved observations', 'Sign in', null],
};

export function taskInfo(activity) {
  const row = TASKS[activity?.task];
  return row ? {label: row[0], blocks: row[1], allows: row[2], action: row[3], path: row[4]} : null;
}

const STOP_REASONS = {operator: 'Stopped from the panel', shutdown: 'TgWitness was shut down'};

export function createHome({root, tr, node, icon, getState, accountState, switchProfile, navigate, json, refresh, formatTime, busy, toast, humanSize, openChatIn, signInText, openJournal, openArchives,
  go, openRecording, allowed, scopeName, filesText, openMessage, markSeen}) {
  let session = null;
  const resources = {activity: {interval: 60000}, live: {interval: 10000}, sources: {interval: 60000}, changes: {interval: 15000, path: 'chats/changes'}};
  const sessionKey = () => getState().workspaceRevision + ':' + getState().profile;
  window.addEventListener('tgwitness:lock', () => resetSession(null));

  // A rebuild between press and release replaces the pressed button, and the browser then sends no click.
  let pressed = false, waiting = false, released = 0;
  root?.addEventListener('pointerdown', event => {if (event.button === 0) {clearTimeout(released); pressed = true;}});
  for (const name of ['pointerup', 'pointercancel', 'blur']) window.addEventListener(name, event => {
    // The press itself moves the focus, so only the window losing it counts.
    if (!pressed || (name === 'blur' && event.target !== window)) return;
    // Touch screens send the click a moment after the release.
    clearTimeout(released);
    released = setTimeout(() => {pressed = false; if (waiting) render();}, 100);
  }, true);

  function resetSession(next) {
    session = next;
    for (const resource of Object.values(resources)) {
      resource.request?.abort();
      Object.assign(resource, {value: null, checkedAt: 0, loadedAt: 0, retryAt: 0, error: false, request: null});
    }
    root.replaceChildren();
  }

  async function loadResource(name, force = false) {
    const resource = resources[name], now = Date.now();
    if (resource.request || now < resource.retryAt || (!force && resource.checkedAt && now - resource.checkedAt < resource.interval)) return;
    const key = session, profile = getState().profile, request = new AbortController();
    const current = () => resource.request === request && session === key && sessionKey() === key && !!getState().status;
    resource.request = request;
    if (force) render();
    try {
      const next = await json(resource.path || 'overview/' + name, undefined, {profile, signal: request.signal});
      if (!current()) return;
      resource.value = next; resource.loadedAt = Date.now(); resource.error = false; resource.retryAt = 0;
    } catch (error) {
      if (!current()) return;
      resource.error = true;
      resource.retryAt = Date.now() + Math.max(0, Number(error.retryAfterMs) || 0);
    } finally {
      if (current()) {
        resource.request = null; resource.checkedAt = Date.now();
        render();
      }
    }
  }

  function readState(name) {
    const resource = resources[name];
    if (resource.value && !resource.error) return null;
    const box = node('div', 'home-activity home-request-state');
    box.setAttribute('role', 'status');
    box.setAttribute('aria-busy', String(!!resource.request));
    box.append(node('p', resource.error && !resource.request ? 'home-warning' : 'home-empty',
      tr(resource.request || !resource.error ? 'Loading…' : 'Could not load data')));
    if (resource.error) {
      if (resource.loadedAt) box.append(node('small', 'home-note', tr('Last update') + ': ' + formatTime(new Date(resource.loadedAt).toISOString())));
      if (resource.retryAt > Date.now()) box.append(node('small', 'home-note', tr('Next attempt: {time}', {time: formatTime(new Date(resource.retryAt).toISOString())})));
      const retry = node('button', 'secondary small', tr('Retry'));
      retry.type = 'button'; retry.dataset.overviewRetry = name;
      retry.disabled = !!resource.request || Date.now() < resource.retryAt;
      retry.addEventListener('click', () => loadResource(name, true));
      box.append(retry);
    }
    return box;
  }

  function observationFacts(collector) {
    if (!collector.has_session && !collector.last_heartbeat && !collector.last_update_at) return null;
    const box = node('div', 'home-observation');
    for (const [key, label] of [['last_heartbeat', 'Collector heartbeat: {time}'], ['last_update_at', 'Last event received: {time}']]) {
      const value = collector[key], time = value ? formatTime(value) : '—';
      box.append(node('p', 'home-note', tr(label, {time})));
    }
    return box;
  }
  let ticker = null;
  const number = value => Number(value || 0).toLocaleString(document.documentElement.lang || undefined, {maximumFractionDigits: 1});

  function ago(iso) {
    const seconds = Math.max(0, Math.round((Date.now() - Date.parse(iso)) / 1000));
    if (!Number.isFinite(seconds)) return '';
    if (seconds < 60) return tr('{n} s ago', {n: seconds});
    if (seconds < 3600) return tr('{n} min ago', {n: Math.floor(seconds / 60)});
    if (seconds < 172800) return tr('{n} h ago', {n: Math.floor(seconds / 3600)});
    return tr('{n} days ago', {n: Math.floor(seconds / 86400)});
  }

  function lasting(iso) {
    const minutes = Math.max(0, Math.floor((Date.now() - Date.parse(iso)) / 60000));
    if (!Number.isFinite(minutes)) return '';
    if (minutes < 60) return tr('{n} min', {n: minutes});
    if (minutes < 2880) return tr('{h} h {m} min', {h: Math.floor(minutes / 60), m: minutes % 60});
    return tr('{n} days', {n: Math.floor(minutes / 1440)});
  }

  function clock(iso, render) {
    const element = node('span', 'home-clock');
    element.dataset.at = iso;
    element.dataset.format = render;
    element.textContent = render === 'ago' ? ago(iso) : lasting(iso);
    return element;
  }

  function tick() {
    if (!root?.isConnected || document.hidden || getState().view !== 'start' || !getState().status) return;
    for (const button of root.querySelectorAll('[data-overview-retry]')) {
      const resource = resources[button.dataset.overviewRetry];
      button.disabled = !!resource.request || Date.now() < resource.retryAt;
    }
    for (const element of root.querySelectorAll('.home-clock[data-at]'))
      element.textContent = element.dataset.format === 'ago' ? ago(element.dataset.at) : lasting(element.dataset.at);
  }

  function summary(state) {
    const s = state.status || {}, c = s.collector || {}, info = accountState(s), items = [];
    if (!s.demo && info.needsSignIn) items.push(['bad', tr('Sign-in required'), () => navigate('connection')]);
    if (!s.demo && c.storage_low) items.push(['warn', tr('Files paused: low disk space'), null]);
    if (!items.length) return null;
    const box = node('section', 'home-summary');
    box.setAttribute('aria-label', tr('Overview'));
    for (const [tone, text, action] of items) {
      const item = node(action ? 'button' : 'span', 'home-summary-item');
      if (action) {item.type = 'button'; item.addEventListener('click', action);}
      item.dataset.tone = tone; item.append(node('span', 'home-summary-dot'), node('span', '', text));
      box.append(item);
    }
    return box;
  }

  const trustCard = createTrustCard({tr, node, json, busy, toast, formatTime, openJournal,
    canStamp: () => !!(getState().me?.admin || getState().me?.permissions?.includes('settings'))});
  function courtLine() {
    const collector = getState().status?.collector || {};
    if (!collector.has_session && !collector.account) return null;
    return trustCard(resources.live.value, async () => { resources.live.checkedAt = 0; await refresh(); });
  }

  function publicChannels() {
    return Object.values(getState().status?.public_channels || {}).filter(one => one !== 'paused').length;
  }

  // What the software does right now. Each answer opens the place where it is changed.
  function doing(state) {
    const s = state.status || {}, live = resources.live.value;
    if (s.chats_limited || (!s.demo && !s.collector?.has_session)) return null;
    const mode = s.scope?.mode || 'selected', chosen = (s.targets || []).filter(target => target.enabled).length;
    const box = node('div', 'home-doing');
    const tile = (label, value, on, open) => {
      const item = node(open ? 'button' : 'div', 'home-doing-item');
      item.dataset.on = String(!!on);
      item.append(node('span', '', label), node('strong', '', value));
      if (open) {item.type = 'button'; item.addEventListener('click', () => busy(item, async () => {await open();}));}
      box.append(item);
    };
    tile(tr('Chats'), mode === 'selected' ? tr('Chosen: {n}', {n: number(chosen)}) : scopeName(mode), mode !== 'selected' || chosen,
         allowed('sources') ? () => navigate('sources') : null);
    tile(tr('Files'), filesText(), s.capture?.download_media, allowed('sources') ? openRecording : null);
    if (live) {
      const lists = window.TgWitnessDocumentation?.openLists;
      tile(tr('Tracked words'), number(live.words), live.words, lists ? () => lists() : null);
      if (live.bot) tile(tr('Messages in Telegram'), tr({on: 'On', pairing: 'In progress'}[live.bot] || 'Off'), live.bot === 'on', () => go('extras:alerts'));
      tile(tr('Independent timestamps'), tr(live.evidence_enabled ? 'On' : 'Off'), live.evidence_enabled,
           allowed('witness') ? () => go('extras:evidence') : null);
    }
    return box;
  }

  function recorded(state) {return Object.keys(state.status?.stats?.counts || {}).some(kind => kind.startsWith('message.'));}

  function hero(state) {
    const live = resources.live.value;
    const collector = state.status?.collector || {}, observation = live?.observation || {};
    const running = !!collector.running, starting = collector.activity?.task === 'starting_observation';
    const none = !running && !starting && !collector.has_session && !state.status?.demo;
    // Public channels are read without an account: then the page says what is running, not what is missing.
    const channels = none ? publicChannels() : 0, blank = none && !channels && !recorded(state);
    // A running collector with chosen-chats scope and no enabled chat records no conversation: say so, not "Observing".
    const s = state.status || {}, unchosen = running && collector.connected && !s.demo && !s.chats_limited
      && (s.scope?.mode || 'selected') === 'selected' && !(s.targets || []).some(target => target.enabled);
    const reconnecting = running && !collector.connected && !s.demo;
    const box = node('section', 'home-hero ' + ((running && !unchosen && !reconnecting) || channels ? 'is-live' : starting || reconnecting ? 'is-starting'
      : none ? 'is-empty' : 'is-paused'));
    const head = node('div', 'home-hero-head'), title = node('h2', 'home-hero-title');
    title.append(node('span', 'home-hero-dot'), document.createTextNode(unchosen ? tr('Connected · no chats chosen')
      : reconnecting ? tr('Reconnecting') : running ? tr('Observing') : starting ? tr('Starting observation')
      : channels ? tr('Public channels') + ' · ' + number(channels)
      : none ? tr('No Telegram account connected') : tr(collector.has_session && !accountState(state.status).needsSignIn ? 'Connected · observation off' : 'Observation off')));
    if (observation.since && !starting && !none && !unchosen) title.append(node('span', 'home-hero-since', ' · '), clock(observation.since, 'lasting'));
    head.append(title);
    if (unchosen && (state.me?.admin || state.me?.permissions?.includes('sources'))) {
      const choose = node('button', 'primary', tr('Choose chats'));
      choose.type = 'button';
      choose.addEventListener('click', () => navigate('sources'));
      head.append(choose);
    }
    const can = state.me?.admin || state.me?.permissions?.includes('collect');
    if (can && collector.has_session && !state.status?.demo && !starting) {
      const action = node('button', running ? 'secondary' : 'primary', running ? tr('Pause') : tr('Start observation'));
      action.type = 'button';
      action.addEventListener('click', () => busy(action, async () => {
        await json('collector/' + (running ? 'stop' : 'start'), {});
        resources.live.checkedAt = 0;
        await refresh();
      }));
      head.append(action);
    }
    box.append(head);
    const pending = readState('live');
    if (pending) box.append(pending);
    const facts = node('p', 'home-hero-facts');
    if (none) {
      if (channels) {
        const open = node('button', 'primary', tr('Open'));
        open.type = 'button';
        open.addEventListener('click', () => location.assign('/watch'));
        head.append(open);
      }
      const connect = node('button', channels ? 'secondary' : 'primary', tr('Connect account'));
      connect.type = 'button';
      connect.addEventListener('click', () => navigate('connection'));
      head.append(connect);
    } else if (!running && !starting && observation.change === 'observation.stopped')
      facts.append(node('span', '', tr(STOP_REASONS[observation.reason] || 'Stopped by an error or a change of the account')));
    else if (!running && !starting && observation.change === 'process.stopped') facts.append(node('span', '', tr(STOP_REASONS.shutdown)));
    if (blank) facts.append(node('span', '', tr('TgWitness reads chats through an account you control. Connect it with a phone number, QR code or session file.')));
    else if (live?.last_record_at) {
      const last = node('span', '', tr('Last record') + ' ');
      last.append(clock(live.last_record_at, 'ago'));
      facts.append(last);
    }
    if (facts.childNodes.length) box.append(facts);
    const now = doing(state);
    if (now) box.append(now);
    if (live && s.collector?.has_session) {
      const strip = node('div', 'home-rates');
      const stat = (value, label, warn) => {
        const tile = node('div', 'home-rate' + (warn ? ' warn' : ''));
        tile.append(node('strong', '', value), node('span', '', label));
        return tile;
      };
      strip.append(stat(number(live.rates.messages_per_minute), tr('messages per minute')),
                   stat(number(live.rates.media_per_minute), tr('files per minute')),
                   stat(tr('{n} s', {n: number(live.floodwait_today.seconds)}), tr('Telegram waits today'), live.floodwait_today.seconds > 0));
      box.append(strip, node('p', 'home-note', tr('Averages over the last 5 minutes. Waits are the pauses Telegram requested since midnight UTC.')));
    }
    return box;
  }

  let changeKind = 'all';
  function changeRow(state, item) {
    const row = node('li'), open = node('button', 'home-change'), mark = node('span', 'home-change-mark'), body = node('span', 'home-change-body');
    open.type = 'button'; open.dataset.kind = item.kind; open.classList.toggle('is-new', !!item.new);
    mark.append(icon(item.kind === 'deleted' ? 'trash' : 'edit'));
    const head = node('span', 'home-change-head');
    head.append(node('span', 'home-change-kind', tr(item.kind === 'deleted' ? 'Deleted' : 'Edited')),
      node('strong', '', item.title || tr('Chat {id}', {id: item.chat_id})));
    if (item.times > 1) head.append(node('span', 'home-change-times', '×' + number(item.times)));
    head.append(clock(item.at, 'ago'));
    const shown = value => window.TgWitnessPrivacy.preview(value), text = node('span', 'home-change-text');
    if (item.sender && item.sender !== item.title) text.append(node('span', 'home-change-sender', item.sender + ': '));
    if (item.before) text.append(node('del', '', shown(item.before)), document.createTextNode(' '));
    if (item.text) text.append(item.before ? node('ins', '', shown(item.text)) : document.createTextNode(shown(item.text)));
    else {text.classList.add('is-empty'); text.append(tr(item.saved ? 'Media or service message' : 'Content was not saved.'));}
    body.append(head, text); open.append(mark, body);
    open.addEventListener('click', () => busy(open, () => openMessage(state.profile, item.chat_id, item.message_id)));
    row.append(open);
    return row;
  }

  function changesCard(state) {
    const data = resources.changes.value;
    if (!data) return null;
    const every = [...data.deleted, ...data.edited].sort((a, b) => b.seq - a.seq);
    if (!every.length && !data.chats.length) return null;
    const box = node('section', 'home-card home-changes'), head = node('div', 'home-heading');
    head.append(node('h2', '', tr('Recent changes')));
    const kinds = node('div', 'segmented');
    kinds.setAttribute('role', 'group'); kinds.setAttribute('aria-label', tr('Filters'));
    for (const [kind, label] of [['all', 'All'], ['deleted', 'Deletions'], ['edited', 'Edits']]) {
      const button = node('button', '', tr(label));
      button.type = 'button'; button.setAttribute('aria-pressed', String(kind === changeKind));
      button.addEventListener('click', () => {changeKind = kind; render();});
      kinds.append(button);
    }
    if (data.deleted.length && data.edited.length) head.append(kinds); else changeKind = 'all';
    if (data.chats.length || every.some(item => item.new)) {
      const read = node('button', 'text-link home-changes-read', tr('Mark all as read'));
      read.type = 'button';
      read.addEventListener('click', () => busy(read, async () => {await markSeen(); await loadResource('changes', true);}));
      head.append(read);
    }
    const columns = node('div', 'home-changes-columns'), list = node('ul', 'home-change-list');
    list.append(...(changeKind === 'all' ? every : data[changeKind]).slice(0, 6).map(item => changeRow(state, item)));
    if (!list.children.length) columns.append(node('p', 'home-empty', tr('No deletions or edits recorded yet.'))); else columns.append(list);
    if (data.chats.length) {
      const side = node('div', 'home-chat-column'), fresh = node('ul', 'home-chat-list');
      side.append(node('h3', '', tr('New messages')), fresh);
      for (const chat of data.chats) {
        const row = node('li'), open = node('button', 'home-chat-open'), marks = node('span', 'home-news');
        open.type = 'button';
        if (chat.new_deleted) {
          const gone = node('span', 'home-news-deleted'), label = tr('new deletions: {n}', {n: number(chat.new_deleted)});
          gone.title = label; gone.setAttribute('aria-label', label); gone.append(icon('trash'), document.createTextNode(number(chat.new_deleted))); marks.append(gone);
        }
        if (chat.new) {
          const fresh = node('span', 'home-news-count', number(chat.new));
          fresh.title = tr('new: {n}', {n: number(chat.new)}); marks.append(fresh);
        }
        open.append(node('span', 'home-chat-name', chat.title || tr('Chat {id}', {id: chat.chat_id})), marks);
        open.addEventListener('click', () => busy(open, () => openChatIn(state.profile, chat.chat_id)));
        row.append(open); fresh.append(row);
      }
      columns.append(side); columns.classList.add('has-news');
    }
    box.append(head, columns);
    return box;
  }

  function chatsCard(state) {
    const live = resources.live.value;
    if (!live) return null;
    const box = node('section', 'home-card home-chats'), head = node('div', 'home-heading');
    head.append(node('h2', '', tr('Chats')));
    box.append(head);
    const columns = node('div', 'home-chat-columns');
    const column = (title, rows, value, empty) => {
      const wrap = node('div', 'home-chat-column');
      wrap.append(node('h3', '', title));
      if (!rows.length) { wrap.append(node('p', 'home-empty', empty)); return wrap; }
      const list = node('ul', 'home-chat-list');
      for (const row of rows) {
        const item = node('li'), open = node('button', 'home-chat-open');
        open.type = 'button';
        open.append(node('span', 'home-chat-name', row.title || ('#' + row.chat_id)), value(row));
        open.addEventListener('click', () => busy(open, () => openChatIn ? openChatIn(state.profile, row.chat_id) : navigate('chats')));
        item.append(open); list.append(item);
      }
      wrap.append(list);
      return wrap;
    };
    columns.append(
      column(tr('Most active, 24 hours'), live.active_chats, row => node('span', 'home-chat-value', number(row.events)),
             tr('No new messages in the last 24 hours.')),
      column(tr('Longest silence'), live.quiet_chats, row => row.last_at ? clock(row.last_at, 'ago') : node('span', 'home-chat-value', tr('nothing saved yet')),
             tr('No enabled sources.')));
    box.append(columns);
    return box;
  }

  function witnessesCard() {
    const live = resources.live.value;
    if (!live || (!live.witnesses && !live.evidence_enabled)) return null;
    const box = node('section', 'home-card home-witnesses'), head = node('div', 'home-heading');
    head.append(node('h2', '', tr('Time witnesses')));
    box.append(head);
    const w = live.witnesses;
    if (w) {
      const all = w.answered === w.total && w.total > 0;
      box.append(node('p', 'home-witness-score' + (all ? ' ok' : ' partial'), tr('{ok} of {total} services', {ok: w.answered, total: w.total})));
      const when = node('p', 'home-note', tr('Last checkpoint') + ' ');
      when.append(clock(w.at, 'ago'));
      if (w.records) when.append(document.createTextNode(' · ' + trn('{n} record', '{n} records', w.records)));
      box.append(when);
    } else box.append(node('p', 'home-empty', tr('No independent timestamp yet.')));
    if (live.evidence_enabled && !getState().status?.demo) {
      const verify = node('button', 'secondary small', tr('Timestamp now'));
      verify.type = 'button';
      verify.addEventListener('click', () => busy(verify, async () => {
        await json('evidence/anchor', {});
        toast(tr('An independent timestamp was requested. Results appear in a minute.'));
        resources.live.checkedAt = 0;
      }));
      box.append(verify);
    }
    return box;
  }
  function sourcesCard() {
    const data = resources.sources.value, box = node('section', 'home-card home-sources'), head = node('div', 'home-heading');
    head.append(node('h2', '', tr('Data sources')));
    box.append(head);
    const pending = readState('sources');
    if (pending) box.append(pending);
    if (!data) return box;
    const count = value => Number(value).toLocaleString(document.documentElement.lang || undefined), grid = node('div', 'home-source-grid');
    const block = (key, title, caption) => {
      const item = node('div', 'home-source');
      item.dataset.source = key; item.append(node('h3', '', tr(title)), node('p', 'home-note', tr(caption)));
      grid.append(item);
      return item;
    };
    const journal = data.journal, archives = data.account_archives;
    block('journal', 'Observation journal', 'Events, edits and deletions recorded while observation runs.').append(node('p', 'home-source-value',
      [tr('Messages: {n}', {n: count(journal.messages)}), tr('Edits') + ': ' + count(journal.edits), tr('Deletions') + ': ' + count(journal.deletions)].join(' · ')));
    const item = block('archives', 'Account archives', 'History obtained by separate account export jobs.');
    if (!archives) item.append(node('p', 'home-empty', tr('Not available for this access.')));
    else {
      const messages = archives.messages_unknown ? (archives.messages ? count(archives.messages) + ' + ' : '') + tr('Unknown') : count(archives.messages);
      item.append(node('p', 'home-source-value', archives.completed ? tr('Completed exports: {n}', {n: count(archives.completed)}) + ' · ' + tr('Messages: {n}', {n: messages})
        : tr('No finished account export is available.')));
      if (archives.unfinished) item.append(node('p', 'home-note', tr('Unfinished jobs: {n}', {n: count(archives.unfinished)})));
      if (openArchives) {
        const open = node('button', 'secondary small', tr('Open account exports'));
        open.type = 'button';
        open.addEventListener('click', () => busy(open, openArchives));
        item.append(open);
      }
    }
    box.append(grid);
    return box;
  }
  const svgNS = 'http://www.w3.org/2000/svg';
  const svgNode = (tag, attributes) => {
    const element = document.createElementNS(svgNS, tag);
    for (const [key, value] of Object.entries(attributes || {})) element.setAttribute(key, value);
    return element;
  };

  function chart() {
    const activity = resources.activity.value;
    const box = node('section', 'home-card home-chart');
    const head = node('div', 'home-heading');
    const sub = node('span', 'home-sub', tr('last {n} days, this account', {n: activity?.days || 60}));
    head.append(node('h2', '', tr('Saved by day')), sub);
    box.append(head);
    const pending = readState('activity');
    if (pending) box.append(pending);
    if (!activity) return box;
    const days = activity?.days || 60, start = activity ? new Date(activity.since + 'T00:00:00Z') : new Date(Date.now() - (days - 1) * 86400000);
    const byDay = new Map((activity?.series || []).map(item => [item.day, item]));
    const values = [...Array(days).keys()].map(index => {
      const day = new Date(start.getTime() + index * 86400000).toISOString().slice(0, 10);
      return byDay.get(day) || {day, messages: 0, edits: 0, deletions: 0};
    });
    const total = values.reduce((sum, v) => sum + v.messages + v.edits + v.deletions, 0);
    if (!total) {
      box.append(node('p', 'home-empty', tr('Nothing saved in this period yet. Start observation or load history; saved messages, edits and deletions appear here by day.')));
      return box;
    }
    const first = values.findIndex(v => v.messages + v.edits + v.deletions > 0);
    const span = Math.min(days, Math.max(14, days - first + 1)), shown = values.slice(days - span);
    sub.textContent = tr('last {n} days, this account', {n: span});
    const peak = Math.max(1, ...shown.map(v => v.messages)), changes = Math.max(1, ...shown.map(v => v.edits + v.deletions));
    const width = 600, height = 140, pad = 10, top = 16, step = (width - pad * 2) / span;
    const svg = svgNode('svg', {viewBox: `0 0 ${width} ${height + 52}`, class: 'home-svg', role: 'img', 'aria-label': tr('Saved by day')});
    svg.append(svgNode('path', {d: `M0 ${height}H${width}`, class: 'home-axis'}));
    const short = day => new Date(day + 'T00:00:00Z').toLocaleDateString(document.documentElement.lang || undefined, {day: 'numeric', month: 'short', timeZone: 'UTC'});
    const tick = (x, anchor, text, cls = 'home-tick', y = height + 46) => {
      const label = svgNode('text', {x, y, 'text-anchor': anchor, class: cls});
      label.textContent = text;
      svg.append(label);
    };
    tick(pad, 'start', short(shown[0].day));
    tick(width - pad, 'end', short(shown[span - 1].day));
    let labelled = false;
    shown.forEach((v, index) => {
      const w = Math.max(1, Math.min(26, step - 2)), x = pad + index * step + (step - w) / 2;
      const h = v.messages ? Math.max(2, v.messages / peak * (height - top - 4)) : 0;
      const bar = svgNode('rect', {x, y: height - h, width: w, height: h, rx: Math.min(4, w / 2), class: 'home-bar'});
      if (v.messages === peak && h && !labelled) {
        labelled = true;
        tick(Math.max(pad + 8, Math.min(width - pad - 8, x + w / 2)), 'middle', v.messages.toLocaleString(document.documentElement.lang||undefined), 'home-tick home-peak', height - h - 5);
      }
      const title = svgNode('title');
      title.textContent = v.day + ': ' + trn('{n} message', '{n} messages', v.messages) + ' · ' + tr('{n} edits', {n: v.edits}) + ' · ' + tr('{n} deletions', {n: v.deletions});
      bar.append(title);
      svg.append(bar);
      const lost = v.edits + v.deletions;
      if (lost) {
        const r = 2 + Math.round(lost / changes * 5);
        const dot = svgNode('circle', {cx: x + w / 2, cy: height + 18, r, class: v.deletions ? 'home-dot-loss' : 'home-dot-edit'});
        dot.append(title.cloneNode(true));
        svg.append(dot);
      }
    });
    box.append(svg);
    const legend = node('div', 'home-legend');
    legend.append(node('span', 'home-key messages', tr('Messages')), node('span', 'home-key deletions', tr('Deletions')), node('span', 'home-key edits', tr('Edits only')));
    box.append(legend, node('p', 'home-note', tr('By the day TgWitness saved them. Hover a day for exact numbers; Journal and Chats hold the records.')));
    return box;
  }
  const chip = (kind, text) => node('span', 'home-chip home-chip-' + kind, text);
  const progressOf = activity => {
    const d = activity?.detail;
    if (!d) return null;
    const [done, total] = d.stage === 'files' ? [d.files_done, d.files_total]
      : d.stage === 'recheck' ? [d.recheck_done, d.recheck_total] : [d.captured, d.total];
    if (!total || done == null) return null;
    return Math.max(0, Math.min(100, Math.round(done / total * 100)));
  };
  const exportStep = d => {
    const n = value => (value || 0).toLocaleString(document.documentElement.lang || undefined);
    if (d.stage === 'files' && d.files_total) return tr('{captured} messages saved; files: {done}/{total}', {captured: n(d.captured), done: n(d.files_done), total: n(d.files_total)});
    if (d.stage === 'recheck') return tr('rechecking absent message numbers') + (d.recheck_total ? ' ' + n(d.recheck_done) + '/' + n(d.recheck_total) : '');
    if (d.stage === 'packaging') return tr('packaging and signing the archive');
    return tr('{done} of {total} messages', {done: n(d.captured), total: n(d.total)});
  };

  function activityLine(profile) {
    const activity = profile.collector?.activity, info = taskInfo(activity), wrap = node('div', 'home-activity');
    if (!info) {
      wrap.append(node('span', 'home-idle' + (profile.collector?.has_session ? '' : ' none'), tr(profile.collector?.has_session ? 'Idle: ready for any task' : 'No Telegram account connected')));
      return wrap;
    }
    const tasks = activity.tasks || [activity.task];
    const title = node('strong', '', tasks.map(task => tr(taskInfo({task})?.label || task)).join(' · '));
    wrap.append(title);
    const d = activity.detail;
    if (activity.task === 'chat_export' && d) {
      const name = d.title || ('#' + d.chat_id);
      title.textContent = tr('Exporting {chat}', {chat: name});
      const percent = progressOf(activity);
      if (percent !== null) {
        const bar = node('div', 'home-progress'), fill = node('span');
        fill.style.width = percent + '%'; bar.append(fill);
        wrap.append(bar, node('small', '', exportStep(d)
          + (d.eta_seconds ? ' · ' + tr('about {minutes} min left', {minutes: Math.max(1, Math.round(d.eta_seconds / 60))}) : '')));
      }
    }
    wrap.append(node('small', 'home-blocked', tr('Not available now: {list}', {list: tr(info.blocks)})),
                node('small', 'home-allowed', tr('Still available: {list}', {list: tr(info.allows)})));
    return wrap;
  }

  function accountCard(profile, state) {
    const info = accountState(profile), collector = profile.collector || {}, account = collector.account || {};
    const card = node('article', 'home-account' + (profile.id === state.profile ? ' current' : ''));
    const head = node('div', 'home-account-head'), who = node('div', 'home-who');
    const initial = node('span', 'home-avatar', (profile.label || '?').trim().slice(0, 1).toUpperCase());
    who.append(node('strong', '', profile.label), node('small', '', account.username ? '@' + account.username : account.name ? account.name : account.id ? 'ID ' + account.id : tr('No Telegram account yet')));
    head.append(initial, who, chip(info.kind, tr(info.label)));
    card.append(head, activityLine(profile));
    if (info.needsSignIn && signInText) card.append(node('p', 'home-warning', signInText(collector)));
    if (collector.storage_low && collector.disk_free_bytes != null)
      card.append(node('p', 'home-warning', tr('Free disk space: {free} of the required {min}. Exports and file downloads wait until space is freed.',
        {free: humanSize(collector.disk_free_bytes), min: humanSize(collector.media_min_free_bytes)})));
    const observed = observationFacts(collector);
    if (observed) card.append(observed);
    const pause = collector.activity?.telegram_pause_until;
    if (pause) card.append(node('p', 'home-warning', tr('Telegram asked to pause requests until {time}.', {time: formatTime(new Date(pause * 1000).toISOString())})));
    const actions = node('div', 'home-actions');
    const signIn = !state.status?.demo && (info.needsSignIn || !info.hasSession), connect = signIn && info.kind !== 'unavailable';
    const open = node('button', connect ? 'primary' : 'secondary',
      connect ? info.needsSignIn ? tr('Sign in again') : tr('Connect account') : profile.id === state.profile ? tr('Open chats') : tr('Open account'));
    open.type = 'button';
    open.addEventListener('click', () => busy(open, async () => {
      if (profile.id !== state.profile) await switchProfile(profile.id);
      navigate(connect ? 'connection' : 'chats');
    }));
    actions.append(open);
    for (const kind of collector.activity?.tasks || [collector.activity?.task]) {
    const task = taskInfo({task: kind});
    if (task?.action && !(connect && collector.activity.task === 'sign_in_required')) {
      const act = node('button', 'quiet', tr(task.action));
      act.type = 'button';
      act.addEventListener('click', () => busy(act, async () => {
        if (task.path) {
          await json(task.path, {}, {profile: profile.id});
          toast(tr('Paused.'));
          await refresh();
        } else {
          if (profile.id !== state.profile) await switchProfile(profile.id);
          navigate(collector.activity.task === 'sign_in_required' ? 'connection' : 'evidence');
        }
      }));
      actions.append(act);
    }
    }
    const jobs = collector.media_jobs || {};
    const loading = collector.chat_loading || {};
    if (loading.running || loading.pending) card.append(node('p', 'home-note', tr('Chat loading: {running} active · {pending} pending', {running: loading.running || 0, pending: loading.pending || 0})));
    if (loading.retrying) {
      card.append(node('p', 'home-note', tr('Retry') + ': ' + loading.retrying + (collector.running && loading.next_retry_at * 1000 > Date.now()
        ? ' · ' + tr('Next attempt: {time}', {time: formatTime(new Date(loading.next_retry_at * 1000).toISOString())}) : '')));
    }
    if (collector.has_session) card.append(node('p', 'home-note', tr('Files: {running} downloading · {pending} queued · {failed} failed', {running: jobs.running || 0, pending: (jobs.queued || 0) + (jobs.retry || 0), failed: jobs.failed || 0})));
    const history = profile.id === state.profile ? state.status?.history : null;
    if (history && history.phase !== 'none') {
      const phases = {running: 'Loading history', paused: 'History paused', complete: 'History reading finished', incomplete: 'History finished with gaps', cancelled: 'History run ended'};
      card.append(node('p', 'home-note', tr(phases[history.phase] || history.phase) + ' · ' +
        tr('{messages} messages · {done} of {total} sources', {messages: history.captured || 0,
          done: ['complete', 'failed', 'skipped'].reduce((sum, key) => sum + (history.sources_by_phase?.[key] || 0), 0), total: history.sources_total || 0})));
      const manage = node('button', 'quiet', tr('History progress and signed report'));
      manage.type = 'button';
      manage.addEventListener('click', async () => {
        await navigate('sources');
        root.ownerDocument.getElementById('sources-tab-chats')?.click();
      });
      actions.append(manage);
      if (history.phase === 'paused' && collector.available_for_history) {
        const resume = node('button', 'secondary', tr('Continue history'));
        resume.type = 'button';
        resume.addEventListener('click', () => busy(resume, async () => {
          await json('history/resume', {}, {profile: profile.id});
          await refresh();
        }));
        actions.append(resume);
      }
    }
    card.append(actions);
    return card;
  }

  function running(profiles) {
    const box = node('section', 'home-card home-running');
    box.append(node('h2', '', tr('Running now')));
    const items = profiles.filter(p => taskInfo(p.collector?.activity) && p.collector.activity.task !== 'sign_in_required');
    const watched = publicChannels();
    if (!items.length && !watched) {
      box.append(node('p', 'home-empty', tr('Nothing is running. Every connected account is free for a new task.')));
      return box;
    }
    const list = node('ul', 'home-process');
    if (watched) {
      const item = node('li'), link = node('a', '', tr('Public channels'));
      link.href = '/watch';
      item.append(link, node('span', '', ' · ' + number(watched)));
      list.append(item);
    }
    for (const profile of items) {
      for (const kind of profile.collector.activity.tasks || [profile.collector.activity.task]) {
      const activity = {...profile.collector.activity, task: kind}, info = taskInfo(activity), item = node('li');
      const percent = kind === 'chat_export' ? progressOf(activity) : null;
      item.append(node('strong', '', profile.label), node('span', '', ' · ' + (activity.task === 'chat_export' && activity.detail
        ? tr('Exporting {chat}', {chat: activity.detail.title || ('#' + activity.detail.chat_id)}) : tr(info.label))));
      if (percent !== null) {
        const bar = node('div', 'home-progress'), fill = node('span');
        fill.style.width = percent + '%'; bar.append(fill); item.append(bar);
      }
      list.append(item);
      }
    }
    box.append(list);
    return box;
  }

  function system(state) {
    const box = node('section', 'home-card home-system'), status = state.status || {}, collector = status.collector || {};
    box.append(node('h2', '', tr('System')));
    const facts = node('dl', 'home-facts');
    const health = status.health?.state;
    const parts = {connection: 'Telegram connection', intake: 'Event intake', sources: 'Sources', media: 'Attachment queue'};
    const inState = states => Object.keys(parts).filter(name => states.includes(status.health?.[name]?.state)).map(name => tr(parts[name])).join(', ');
    const failing = inState(['failed', 'degraded']), unsure = inState(['unknown']);
    const calm = {working: 'Working', off: 'Off', running: 'In progress', configured: 'Configured'}[health];
    const rows = [
      [tr('Collection'), !health ? tr('Checking…') : failing ? tr('Needs attention') + ': ' + failing : calm ? tr(calm) : tr('Needs attention') + (unsure ? ': ' + unsure : '')],
      [tr('Accounts'), String((state.profiles || []).length || 1)],
      [tr('Saved records in this account'), (status.stats?.total || 0).toLocaleString(document.documentElement.lang||undefined)],
      [tr('Files waiting to download'), String(collector.media_pending || 0)],
    ];
    if (collector.disk_free_bytes != null) rows.push([tr('Free disk space'), humanSize(collector.disk_free_bytes)]);
    for (const [label, value] of rows) facts.append(node('dt', '', label), node('dd', '', value));
    box.append(facts);
    if (state.me?.admin) {
      const map = node('button', 'text-link', tr('Open the system map'));
      map.type = 'button';
      map.addEventListener('click', () => navigate('system-map'));
      box.append(map);
    }
    return box;
  }

  let expanded = false;
  function render() {
      const state = getState();
      if (!root) return;
      const next = state.status ? sessionKey() : null;
      if (session !== next) resetSession(next);
      if (!state.status) {root.replaceChildren(); return;}
      waiting = pressed;
      if (waiting) return;
      const focused = root.contains(document.activeElement) ? document.activeElement.dataset.overviewRetry || document.activeElement.dataset.overviewFocus : null;
      const control = !focused && root.contains(document.activeElement) && document.activeElement.matches('button, a[href], [tabindex]') ? focusMark(document.activeElement) : null;
      if (!document.hidden && state.view === 'start') loadResource('activity');
      if (!document.hidden && state.view === 'start') loadResource('live');
      if (!document.hidden && state.view === 'start') loadResource('changes');
      if (!document.hidden && state.view === 'start') loadResource('sources');
      if (!ticker) ticker = setInterval(tick, 1000);
      const profiles = (state.profiles && state.profiles.length) ? state.profiles.map(profile => profile.id === state.profile ? {...profile, collector: state.status.collector} : profile)
        : [{id: state.profile, label: tr('Main workspace'), collector: state.status.collector, health: state.status.health}];
      const accounts = node('section', 'home-card home-accounts');
      const heading = node('div', 'home-heading');
      heading.append(node('h2', '', tr('Accounts')), node('span', 'home-count', String(profiles.length)));
      const add = node('button', 'quiet', tr('Add account'));
      add.type = 'button';
      add.addEventListener('click', () => navigate('accounts'));
      if (profiles.some(profile => profile.collector?.has_session)) heading.append(add);
      accounts.append(heading);
      const grid = node('div', 'home-account-grid');
      for (const profile of profiles) grid.append(accountCard(profile, state));
      accounts.append(grid);
      const side = node('div', 'home-side');
      side.append(...[running(profiles), witnessesCard(), system(state)].filter(Boolean));
      const main = node('div', 'home-main');
      main.append(...[accounts, sourcesCard(), chatsCard(state), chart()].filter(Boolean));
      const layout = node('div', 'home-layout');
      layout.append(main, side);
      const more = node('button', 'secondary home-more', tr('Show more'));
      more.type = 'button'; more.setAttribute('aria-expanded', String(expanded));
      more.addEventListener('click', () => {expanded = true; root.classList.add('home-expanded'); more.setAttribute('aria-expanded', 'true');});
      root.classList.toggle('home-expanded', expanded);
      // One healthy account: its card only repeats the hero above, so the short view leaves it out.
      root.classList.toggle('home-single', profiles.length === 1 && !accounts.querySelector('.home-warning, .home-progress'));
      root.classList.toggle('home-fresh', profiles.length === 1 && !state.status.collector?.has_session && !recorded(state));
      root.classList.toggle('home-blank', root.classList.contains('home-fresh') && !publicChannels());
      root.replaceChildren(...[hero(state), summary(state), changesCard(state), courtLine(), layout, more].filter(Boolean));
      if (focused) {
        const button = root.querySelector('[data-overview-retry="' + focused + '"]');
        const target = button && !button.disabled ? button : root.querySelector(focused === 'activity' ? '.home-chart h2' : focused === 'sources' ? '.home-sources h2' : '.home-hero h2');
        if (target) {target.dataset.overviewFocus = focused; target.tabIndex = target.tagName === 'BUTTON' ? 0 : -1; target.focus({preventScroll: true});}
      } else if (control && document.activeElement === document.body) {
        const same = [...root.querySelectorAll(control.selector)].filter(item => focusLabel(item) === control.label);
        const target = same[control.index] || same[0];
        if (target && !target.disabled) target.focus({preventScroll: true});
      }
  }
  function focusLabel(element) {return (element.getAttribute('aria-label') || element.textContent || '').trim().slice(0, 120);}
  function focusMark(element) {
    const selector = element.tagName.toLowerCase() + (element.className ? '.' + [...element.classList].map(name => CSS.escape(name)).join('.') : '');
    const label = focusLabel(element);
    return {selector, label, index: [...root.querySelectorAll(selector)].filter(item => focusLabel(item) === label).indexOf(element)};
  }

  return {render};
}
