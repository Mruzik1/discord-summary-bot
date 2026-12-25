'use strict';

let historySignature;
let historyFocus = '';

function historyRunName(run) {
  const start = new Date(run.started_at).toLocaleTimeString(undefined, {
    timeZone: run.timezone, hour: 'numeric', minute: '2-digit',
  });
  return `${formatDay(run.date)} · ${start}${run.source_run_id ? ' · Regenerated' : ''}`;
}

function renderHistory(history) {
  const focused = route().run || '';
  if (focused && focused !== historyFocus) {
    $('history-search').value = '';
    $('history-status').value = '';
  }
  historyFocus = focused;
  const search = $('history-search').value.trim().toLocaleLowerCase();
  const status = $('history-status').value;
  const signature = JSON.stringify([search, status, focused, history.map(run => [run.id, run.updated_at])]);
  if (signature === historySignature) return;
  historySignature = signature;
  const filtered = history.filter(run => {
    const text = [run.date, formatDay(run.date), ...run.channels.map(channel => channel.name || channel.id)]
      .join(' ').toLocaleLowerCase();
    return (!status || run.status === status) && (!search || text.includes(search));
  });
  const latest = history[0];
  $('latest-overview').hidden = !latest;
  if (latest) $('latest-overview').href = `#overview/${latest.id}`;
  $('history-count').textContent = filtered.length === history.length
    ? `${number.format(history.length)} ${history.length === 1 ? 'run' : 'runs'}`
    : `${number.format(filtered.length)} of ${number.format(history.length)} runs`;
  $('history-empty').hidden = Boolean(filtered.length);
  $('history-empty').textContent = history.length ? 'No runs match these filters.' : 'Run a digest to start your history.';

  const expanded = new Set([...$('history-runs').querySelectorAll('details[open]')].map(item => item.dataset.run));
  const days = new Map();
  for (const run of filtered) {
    if (!days.has(run.date)) days.set(run.date, []);
    days.get(run.date).push(run);
  }
  const groups = [...days.entries()].sort(([first], [second]) => second.localeCompare(first)).map(([date, runs]) => {
    const section = node('section', undefined, 'history-day');
    const heading = node('div', undefined, 'history-day-heading');
    heading.append(node('h2', formatDay(date)), node('span', `${runs.length} ${runs.length === 1 ? 'run' : 'runs'}`));
    section.append(heading, ...runs.map(run => renderHistoryRun(run, expanded.has(run.id), focused === run.id)));
    return section;
  });
  $('history-runs').replaceChildren(...groups);
  if (focused && document.activeElement?.id !== 'history-search' && document.activeElement?.id !== 'history-status') {
    $('history-runs').querySelector('.history-focused')?.scrollIntoView({ block: 'nearest' });
  }
}

function renderHistoryRun(run, expanded, focused) {
  const card = node('article', undefined, 'card history-run');
  if (focused) card.classList.add('history-focused');
  const intro = node('div', undefined, 'history-run-intro');
  const title = node('div', undefined, 'history-run-title');
  title.append(node('h3', run.source_run_id ? 'Regenerated digest' : 'Discord collection'));
  const start = new Date(run.started_at).toLocaleString(undefined, {
    timeZone: run.timezone, month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit',
  });
  title.append(node('p', `Started ${start} · ${run.timezone}`));
  if (run.source_run_id) title.append(link('View source run', `#overview/${run.source_run_id}`));
  const actions = node('div', undefined, 'history-run-actions');
  actions.append(node('span', statusLabel(run.status), `status-pill status-${run.status}`));
  const open = link('Open overview', `#overview/${run.id}`);
  open.className = 'secondary';
  actions.append(open);
  intro.append(title, actions);

  const stats = node('dl', undefined, 'history-stats');
  for (const [label, value] of [
    ['Messages', run.messages == null ? '—' : number.format(run.messages)],
    ['Participants', run.participants == null ? '—' : number.format(run.participants)],
    ['Channels summarized', `${run.summaries} / ${run.channels.length}`],
  ]) {
    const field = node('div');
    field.append(node('dt', label), node('dd', value));
    stats.append(field);
  }
  const breakdown = node('details', undefined, 'history-channels');
  breakdown.dataset.run = run.id;
  breakdown.open = expanded || focused;
  breakdown.append(node('summary', 'Channel breakdown'));
  const list = node('ul');
  for (const channel of run.channels) {
    const item = node('li');
    const summary = channel.messages == null ? statusLabel(channel.status) :
      `${number.format(channel.messages)} messages${channel.topics == null ? '' : ` · ${number.format(channel.topics)} topics`}`;
    item.append(
      link(`# ${channel.name || channel.id}`, `#overview/${run.id}/${channel.id}`),
      node('span', summary),
    );
    list.append(item);
  }
  breakdown.append(list);
  if (['paused', 'running', 'partial', 'failed'].includes(run.status)) {
    card.append(intro, stats, node('p', run.progress, 'history-progress'), breakdown);
  } else card.append(intro, stats, breakdown);
  return card;
}

function initHistory() {
  $('history-search').addEventListener('input', () => { if (state) renderHistory(state.history); });
  $('history-status').addEventListener('change', () => { if (state) renderHistory(state.history); });
  $('overview-run').addEventListener('change', () => {
    if ($('overview-run').value) window.location.hash = `overview/${$('overview-run').value}`;
  });
}
