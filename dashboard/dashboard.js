'use strict';

const $ = id => document.getElementById(id);
const number = new Intl.NumberFormat();
let state;
let displayedRun;
let loading = false;
let noticeTimer;
let chartHours;
let focusedOverviewChannel = '';
const busyButtons = new WeakSet();

function node(tag, value, className) {
  const element = document.createElement(tag);
  if (value !== undefined) element.textContent = value;
  if (className) element.className = className;
  return element;
}

function link(label, href) {
  const element = node('a', label);
  element.href = href;
  return element;
}

async function api(path, method = 'GET', body) {
  const options = { method };
  if (body !== undefined) {
    options.headers = { 'Content-Type': 'application/json' };
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  if (!response.ok) {
    const result = await response.json().catch(() => ({}));
    throw new Error(result.error || `Dashboard request failed (${response.status}).`);
  }
  return response.json();
}

function notice(text, error = false) {
  clearTimeout(noticeTimer);
  $('notice').textContent = text;
  $('notice').classList.toggle('error', error);
  $('notice').hidden = !text;
  if (text && !error) noticeTimer = setTimeout(() => notice(''), 4500);
}

function calendarDate(timezone) {
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: timezone, year: 'numeric', month: '2-digit', day: '2-digit',
  }).formatToParts(new Date());
  const date = Object.fromEntries(parts.map(part => [part.type, part.value]));
  return `${date.year}-${date.month}-${date.day}`;
}

function formatDay(value) {
  return new Intl.DateTimeFormat(undefined, { dateStyle: 'long', timeZone: 'UTC' })
    .format(new Date(`${value}T00:00:00Z`));
}

function fillSettings(settings) {
  $('guild-id').value = settings.guild_id;
  $('channel-ids').value = settings.channel_ids.join('\n');
  $('timezone').value = settings.timezone;
  $('model').value = settings.model;
  $('daily-requests').value = settings.daily_requests;
  $('daily-tokens').value = settings.daily_tokens;
}

function readChannelInput() {
  return $('channel-ids').value.split(/[\s,]+/).filter(Boolean);
}

function renderState() {
  const { settings, usage, history } = state;
  const today = calendarDate(settings.timezone);
  $('today-label').textContent = formatDay(today);
  $('run-date').max = today;
  if (!$('run-date').value) $('run-date').value = today;
  $('request-meter').max = settings.daily_requests;
  $('request-meter').value = usage.requests;
  $('request-usage').textContent = `${number.format(usage.requests)} / ${number.format(settings.daily_requests)}`;
  $('token-meter').max = settings.daily_tokens;
  $('token-meter').value = usage.tokens;
  $('token-usage').textContent = `${number.format(usage.tokens)} / ${number.format(settings.daily_tokens)}`;
  $('budget-model').textContent = settings.model;
  const active = history.some(run => run.status === 'running') || state.discord.sending;
  $('start-run').disabled = active || busyButtons.has($('start-run'));
  $('resume-run').disabled = active || busyButtons.has($('resume-run'));
  $('regenerate-run').disabled = active || busyButtons.has($('regenerate-run'));
  const { page, run } = route();
  if (page === 'history') renderHistory(history);
  if (page === 'discord') renderOutbox(state);
  if (page === 'overview') {
    populateSelect($('overview-run'), history.map(item => ({ id: item.id, name: historyRunName(item) })), 'Select a saved run');
    const current = history.find(item => item.id === run) || history[0];
    if (current) $('overview-run').value = current.id;
    $('run-navigation').hidden = !current;
  }
}

function statusLabel(status) {
  return ({
    pending: 'Pending', archived: 'Messages saved', running: 'In progress', complete: 'Complete',
    failed: 'Failed', paused: 'Paused', partial: 'Partially complete', error: 'Needs attention',
  })[status] || status;
}

function renderRun(run) {
  const previous = displayedRun;
  displayedRun = run;
  if (!run) return;
  const channels = Object.values(run.channels);
  const counts = channels.map(channel => channel.stats).filter(Boolean);
  const completed = channels.filter(channel => channel.status === 'complete').length;
  $('run-date-label').textContent = `${formatDay(run.date)} · ${run.settings.timezone}`;
  $('view-history').href = `#history/${run.id}`;
  $('source-run-link').hidden = !run.source_run_id;
  if (run.source_run_id) $('source-run-link').href = `#overview/${run.source_run_id}`;
  $('run-status').hidden = false;
  $('run-state').textContent = statusLabel(run.status);
  $('run-progress').textContent = run.progress;
  $('pause-run').hidden = run.status !== 'running';
  $('resume-run').hidden = !['failed', 'partial', 'paused'].includes(run.status);
  $('regenerate-run').hidden = run.status === 'running' || !channels.some(channel => channel.archive);
  $('messages-total').textContent = counts.length ? number.format(counts.reduce((sum, item) => sum + item.message_count, 0)) : '—';
  $('people-total').textContent = counts.length ? number.format(new Set(counts.flatMap(item => item.participants.map(author => author.id))).size) : '—';
  $('channels-total').textContent = `${completed} / ${channels.length}`;
  $('channel-count').textContent = `${channels.length} selected`;
  $('activity-zone').textContent = run.settings.timezone;
  chartHours = counts.length ? Array.from({ length: 24 }, (_, i) => counts.reduce((sum, item) => sum + item.hourly_messages[i], 0)) : null;
  $('activity-empty').hidden = Boolean(chartHours);
  $('chart-wrap').hidden = !chartHours;
  drawChart();

  const previousPanels = new Map(Array.from($('channel-results').querySelectorAll('details'), detail => [detail.dataset.channel, detail.open]));
  disconnectTopicMaps($('channel-results'));
  $('channel-results').replaceChildren(...channels.map((channel, index) => {
    const open = previous?.id === run.id ? previousPanels.get(channel.id) : index === 0;
    return renderChannel(run, channel, open);
  }));
  focusOverviewChannel();
}

function focusOverviewChannel() {
  const { page, run, channel } = route();
  if (page !== 'overview' || !displayedRun || (run && run !== displayedRun.id)) return;
  const panels = [...$('channel-results').querySelectorAll('details.channel')];
  const target = panels.find(item => item.dataset.channel === channel);
  panels.forEach(item => item.classList.toggle('channel-focused', item === target));
  if (target) {
    target.open = true;
    if (focusedOverviewChannel !== `${displayedRun.id}/${channel}`) {
      requestAnimationFrame(() => target.scrollIntoView({ block: 'start' }));
    }
  }
  focusedOverviewChannel = target ? `${displayedRun.id}/${channel}` : '';
}

function renderChannel(run, channel, open) {
  const detail = node('details', undefined, 'card channel');
  detail.dataset.channel = channel.id;
  detail.open = Boolean(open);
  const header = node('summary', `# ${channel.name || channel.id}`);
  const messages = channel.stats ? ` · ${number.format(channel.stats.message_count)} messages` : '';
  header.append(node('span', statusLabel(channel.status) + messages));
  const body = node('div', undefined, 'channel-body');
  detail.append(header, body);
  if (channel.error) body.append(node('p', channel.error));
  const base = `/api/runs/${run.id}/${channel.id}`;
  const downloads = node('div', undefined, 'downloads');
  if (channel.archive) downloads.append(link('Messages JSON', `${base}/messages.json`));
  if (channel.summary) {
    downloads.append(link('Summary JSON', `${base}/summary.json`));
    if (run.settings.guild_id === state.settings.guild_id) {
      downloads.append(link('Share digest', `#discord/${run.id}/${channel.id}`));
    }
  }
  if (downloads.childNodes.length) body.append(downloads);
  if (channel.stats?.participants.length) {
    const contributors = channel.stats.participants.map(author => `${author.display_name} (${number.format(author.message_count)})`);
    const people = node('p', undefined, 'participants');
    people.append(node('strong', 'Channel participants '), document.createTextNode(contributors.join(', ')));
    body.append(people);
  }
  if (channel.summary) {
    if (channel.summary.topics.length) body.append(createTopicMap(channel.summary));
    else body.append(node('p', 'No substantive topics in the collected messages.'));
  }
  return detail;
}

function drawChart() {
  if (!chartHours || $('overview').hidden) return;
  const canvas = $('activity-chart');
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  if (!width || !height) return;
  const scale = window.devicePixelRatio || 1;
  canvas.width = width * scale;
  canvas.height = height * scale;
  const context = canvas.getContext('2d');
  context.scale(scale, scale);
  const max = Math.max(...chartHours, 1);
  const baseline = height - 23;
  const step = (width - 29) / 24;
  context.font = '11px Segoe UI, sans-serif';
  context.fillStyle = '#65647a';
  context.fillText(number.format(max), 0, 12);
  context.fillText('0', 0, baseline + 2);
  context.strokeStyle = '#e6e5ee';
  for (const y of [10, baseline]) {
    context.beginPath();
    context.moveTo(26, y);
    context.lineTo(width, y);
    context.stroke();
  }
  chartHours.forEach((value, hour) => {
    const x = 28 + hour * step;
    if (value) {
      const bar = Math.max(2, value / max * (baseline - 13));
      context.fillStyle = '#7968d0';
      context.fillRect(x, baseline - bar, Math.max(2, step - 3), bar);
    }
    if (hour % 4 === 0) {
      context.fillStyle = '#65647a';
      context.fillText(`${String(hour).padStart(2, '0')}:00`, x, height - 5);
    }
  });
  canvas.setAttribute('aria-label', 'Messages by hour. ' + chartHours.map((value, hour) => `${hour}:00, ${value}`).join('; '));
}

function route() {
  const [page, run, channel] = window.location.hash.slice(1).split('/');
  return { page: ['overview', 'history', 'discord', 'settings'].includes(page) ? page : 'overview', run, channel };
}

function showPage() {
  const { page } = route();
  if (page !== 'history') historyFocus = '';
  for (const section of document.querySelectorAll('.page')) section.hidden = section.id !== page;
  for (const item of document.querySelectorAll('nav a')) {
    if (item.dataset.page === page) item.setAttribute('aria-current', 'page');
    else item.removeAttribute('aria-current');
  }
  $('breadcrumb').textContent = page[0].toUpperCase() + page.slice(1);
  if (state) renderState();
  focusOverviewChannel();
  drawChart();
}

async function refresh() {
  if (loading) return;
  loading = true;
  try {
    const next = await api('/api/state');
    if (!state) fillSettings(next.settings);
    state = next;
    renderState();
    const { page, run } = route();
    const current = state.history.find(item => item.id === run) || state.history[0];
    if (page === 'overview' && current &&
        (current.id !== displayedRun?.id || current.updated_at !== displayedRun.updated_at)) {
      renderRun(await api(`/api/runs/${current.id}`));
    }
  } catch (error) {
    notice(error.message, true);
  } finally {
    loading = false;
  }
}

async function action(button, handler) {
  if (busyButtons.has(button)) return;
  busyButtons.add(button);
  button.disabled = true;
  notice('');
  try {
    await handler();
  } catch (error) {
    notice(error.message, true);
  } finally {
    busyButtons.delete(button);
    button.disabled = false;
    if (state) renderState();
  }
}

$('run-form').addEventListener('submit', event => {
  event.preventDefault();
  action($('start-run'), async () => {
    if (!state?.settings.guild_id) {
      window.location.hash = 'settings';
      notice('Save a Discord server and channel selection first.', true);
      return;
    }
    const run = await api('/api/runs', 'POST', { date: $('run-date').value });
    window.location.hash = `overview/${run.id}`;
    await refresh();
  });
});

$('resume-run').addEventListener('click', () => action($('resume-run'), async () => {
  await api(`/api/runs/${displayedRun.id}/resume`, 'POST');
  await refresh();
}));

$('pause-run').addEventListener('click', () => action($('pause-run'), async () => {
  await api(`/api/runs/${displayedRun.id}/pause`, 'POST');
  await refresh();
}));

$('regenerate-run').addEventListener('click', () => action($('regenerate-run'), async () => {
  const run = await api(`/api/runs/${displayedRun.id}/regenerate`, 'POST');
  window.location.hash = `overview/${run.id}`;
  await refresh();
}));

$('settings-form').addEventListener('submit', event => {
  event.preventDefault();
  action(event.submitter, async () => {
    const settings = await api('/api/settings', 'PUT', {
      guild_id: $('guild-id').value.trim(),
      channel_ids: readChannelInput(),
      timezone: $('timezone').value.trim(),
      model: $('model').value.trim(),
      daily_requests: Number($('daily-requests').value),
      daily_tokens: Number($('daily-tokens').value),
    });
    fillSettings(settings);
    $('run-date').value = calendarDate(settings.timezone);
    await refresh();
    notice('Settings saved.');
  });
});

$('discover').addEventListener('click', () => action($('discover'), async () => {
  const guild = $('guild-id').value.trim();
  const result = await api(`/api/channels?guild_id=${encodeURIComponent(guild)}`);
  const items = result.channels.map(channel => {
    const checkbox = node('input');
    checkbox.type = 'checkbox';
    checkbox.checked = readChannelInput().includes(channel.id);
    checkbox.addEventListener('change', () => {
      const ids = new Set(readChannelInput());
      if (checkbox.checked) ids.add(channel.id);
      else ids.delete(channel.id);
      $('channel-ids').value = [...ids].join('\n');
    });
    const label = node('label');
    label.append(checkbox, document.createTextNode(channel.name));
    return label;
  });
  $('discovered').replaceChildren(node('strong', result.guild), ...items);
  $('discovered').hidden = false;
}));

$('check-credentials').addEventListener('click', () => action($('check-credentials'), async () => {
  $('credential-results').replaceChildren(node('p', 'Checking Discord and Groq…'));
  try {
    const results = await api('/api/check', 'POST');
    const rows = Object.entries(results).map(([provider, result]) => {
      const row = node('p');
      row.append(node('strong', provider + ' · '), document.createTextNode(result.message));
      return row;
    });
    $('credential-results').replaceChildren(...rows);
  } catch (error) {
    $('credential-results').replaceChildren();
    throw error;
  }
}));

window.addEventListener('hashchange', () => { showPage(); refresh(); });
new ResizeObserver(drawChart).observe($('chart-wrap'));
initOutbox();
initHistory();
showPage();
refresh();
setInterval(refresh, 2000);
