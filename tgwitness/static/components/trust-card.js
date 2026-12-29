let serial = 0, running = null;
const number = value => Number(value || 0).toLocaleString(document.documentElement.lang || undefined);
function ago(tr, iso) {
  const seconds = Math.max(0, Math.round((Date.now() - Date.parse(iso)) / 1000));
  if (!Number.isFinite(seconds)) return '—';
  if (seconds < 60) return tr('{n} s ago', {n: seconds});
  if (seconds < 3600) return tr('{n} min ago', {n: Math.floor(seconds / 60)});
  if (seconds < 172800) return tr('{n} h ago', {n: Math.floor(seconds / 3600)});
  return tr('{n} days ago', {n: Math.floor(seconds / 86400)});
}

export function integrityState(tr, formatTime, integrity, records) {
  const checked = integrity?.events, full = integrity?.full_checked_at || integrity?.checked_at;
  if (integrity?.state === 'failed')
    return {state: 'fail', text: tr('Journal failed its integrity check') + ' · ' + tr('Detected {time}', {time: formatTime(integrity.detected_at)})};
  if (integrity?.state !== 'ok' || !Number.isInteger(checked) || !Number.isInteger(records) || !Number.isFinite(Date.parse(full)))
    return {state: 'none', text: tr('Not checked yet.')};
  if (checked >= records)
    return {state: 'ok', text: tr('All {n} records match their hashes and signatures.', {n: number(checked)}) + ' ' + tr('Full check {time}', {time: formatTime(full)})};
  return {state: 'warn', text: tr('Checked {checked} of {total}', {checked: number(checked), total: number(records)}) + ' · '
    + tr('last full check {time}', {time: ago(tr, full)})};
}

export function createTrustCard({tr, node, json, busy, toast, formatTime, openJournal, canStamp}) {
  const COURT_MISSING = {
    disabled: () => tr('independent timestamps are turned off'),
    no_authority: () => tr('no timestamp authority is set'),
    none: () => tr('a validated timestamp from a third party'),
    stale: () => tr('a recent answer from the timestamp authority'),
    empty: () => tr('saved records'),
  };
  const progressText = (state, records) => state ? tr('Checked {checked} of {total}', {checked: number(state.checked), total: number(state.total ?? records)}) : '';
  const paint = () => {
    for (const element of document.querySelectorAll('[data-trust-progress]')) element.textContent = progressText(running);
    for (const button of document.querySelectorAll('[data-trust-check]')) {button.disabled = !!running; button.setAttribute('aria-busy', String(!!running));}
  };
  let open = false;
  return function trustCard(live, refresh) {
    const c = live?.court_readiness, trust = live?.trust;
    if (!c || !trust) return null;
    const box = node('section', 'home-trust');

    const head = node('div', 'home-trust-head'), title = node('h2', '', tr('What this journal proves'));
    title.id = 'trust-title-' + (++serial);
    const check = node('button', 'secondary', tr('Check now'));
    check.type = 'button'; check.dataset.trustCheck = '';
    check.disabled = !!(running || trust.check); check.setAttribute('aria-busy', String(!!(running || trust.check)));
    check.addEventListener('click', async () => {
      if (running) return;
      running = {checked: 0, total: c.records};
      paint();
      const timer = setInterval(async () => {
        try {
          const state = await json('verify');
          if (running && state?.running) {running = {checked: state.running.checked, total: state.running.total ?? running.total}; paint();}
        } catch {}
      }, 500);
      try { await json('verify', {}); } catch (error) { toast(error.message, true); }
      finally { clearInterval(timer); running = null; paint(); }
      await refresh();
    });
    box.setAttribute('aria-labelledby', title.id);
    head.append(title, check);
    const rows = node('dl', 'home-trust-rows'), brief = node('summary', 'home-trust-brief'), more = node('details');
    more.open = open; more.addEventListener('toggle', () => {open = more.open;});
    const marks = {ok: '✓', warn: '!', fail: '✕', none: '—'};
    const row = (state, label, ...content) => {
      const term = node('dt'), mark = node('span', 'home-trust-mark', marks[state]);
      mark.setAttribute('aria-hidden', 'true');
      term.dataset.state = state;
      term.append(mark, node('span', '', label));
      const short = node('span', 'home-trust-chip');
      short.dataset.state = state; short.append(mark.cloneNode(true), node('span', '', label)); brief.append(short);
      const detail = node('dd');
      detail.append(...content.filter(Boolean));
      rows.append(term, detail);
    };
    const integrity = trust.integrity, status = integrityState(tr, formatTime, integrity, c.records);
    const progress = node('small', 'home-note', progressText(running || trust.check, c.records));
    progress.dataset.trustProgress = ''; progress.setAttribute('role', 'status');
    row(status.state, tr('Integrity'), node('span', '', status.text),
      status.state !== 'fail' && integrity?.previous_failure ? node('small', 'home-note', tr('Failed on {time}; the record stays in the signed journal.', {time: formatTime(integrity.previous_failure)})) : null, progress);
    const copy = node('button', 'text-link', tr('Copy'));
    copy.type = 'button';
    copy.addEventListener('click', () => window.TgWitnessDialogs.copyText(trust.fingerprint, tr('Signing key fingerprint')));
    row('none', tr('Signing key'), node('span', '', tr('Fingerprint {fingerprint}. The recipient compares it through a separate channel; without that the signature shows only which key signed.',
      {fingerprint: (trust.fingerprint || '').match(/.{1,4}/g)?.join(' ') || '—'})), copy);
    const items = (c.missing || []).map(key => (COURT_MISSING[key] || (() => key))(c)).join('; ');
    const stamps = live.timestamps, next = stamps?.next_at ? Math.ceil((Date.parse(stamps.next_at) - Date.now()) / 60000) : NaN;
    const facts = [...(c.stamped_through && c.stamped_at ? [tr('Last timestamp: {time}', {time: formatTime(c.stamped_at)}),
      tr('covers records 1–{n}', {n: number(c.stamped_through)})] : []), ...(next > 0 ? [tr('next in ~{n} min', {n: next})] : [])];
    const stamp = stamps && canStamp?.() ? node('button', 'text-link', tr('Timestamp now')) : null;
    if (stamp) { stamp.type = 'button'; stamp.addEventListener('click', () => busy(stamp, async () => {
      await json('evidence/anchor', {});
      toast(tr('An independent timestamp was requested. Results appear in a minute.'));
      await refresh();
    })); }
    const timeline = facts.length || stamp ? node('small', 'home-note', facts.join(' · ') + (facts.length && stamp ? ' · ' : '')) : null;
    if (timeline && stamp) timeline.append(stamp);
    if (c.ready)
      row('ok', tr('External time'), node('span', '', tr('RFC 3161 covers {through} of {total} records · answer {time}',
        {through: number(c.stamped_through), total: number(c.records), time: formatTime(c.stamped_at)})), timeline);
    else
      row(c.missing?.includes('empty') ? 'none' : 'warn', tr('External time'), node('span', '', tr('Missing: {items}', {items})), timeline);
    if (!trust.gaps_24h)
      row('ok', tr('Completeness'), node('span', '', tr('No observation gaps in the last 24 hours.')));
    else {
      const show = trust.last_gap && openJournal ? node('button', 'text-link', tr('Show in the journal')) : null;
      if (show) { show.type = 'button'; show.addEventListener('click', () => openJournal(trust.last_gap.kind)); }
      row('warn', tr('Completeness'), node('span', '', tr('Observation gaps in the last 24 hours: {n}. Last one {time}.',
        {n: number(trust.gaps_24h), time: trust.last_gap ? formatTime(trust.last_gap.at) : '—'})), show);
    }
    brief.append(node('span', 'home-trust-more', tr('Details')));
    more.append(brief, rows, node('small', 'home-note', tr('The recipient must also confirm the signing key fingerprint received separately and run verify.py with --tsa-ca and the timestamp authority’s root certificate.')));
    box.append(head, more);
    return box;
  };
}
