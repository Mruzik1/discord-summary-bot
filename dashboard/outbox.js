'use strict';

let draftPreview;
let draftRevision = 0;
let draftRun;
let openedShare = '';
const sentParts = new Map();

function populateSelect(element, choices, placeholder) {
  const value = element.value;
  const signature = JSON.stringify(choices);
  if (element.dataset.choices === signature) return;
  element.dataset.choices = signature;
  const first = node('option', placeholder);
  first.value = '';
  element.replaceChildren(first, ...choices.map(choice => {
    const option = node('option', choice.name);
    option.value = choice.id;
    return option;
  }));
  element.value = choices.some(choice => choice.id === value) ? value : '';
}

function invalidatePreview() {
  draftPreview = undefined;
  draftRevision++;
  $('message-preview').hidden = true;
  $('send-receipt').replaceChildren();
  updateSendButton();
}

function changeComposeKind() {
  const digest = $('compose-kind').value === 'digest';
  $('message-fields').hidden = digest;
  $('digest-fields').hidden = !digest;
  invalidatePreview();
}

async function loadDigestChannels(runId, preferred) {
  draftRun = undefined;
  populateSelect($('digest-channel'), [], 'Select a digest channel');
  if (!runId) return;
  try {
    const run = await api(`/api/runs/${runId}`);
    if ($('digest-run').value !== runId) return;
    draftRun = run;
    const choices = Object.values(run.channels).filter(channel => channel.summary)
      .map(channel => ({ id: channel.id, name: `# ${channel.name || channel.id}` }));
    populateSelect($('digest-channel'), choices, 'Select a digest channel');
    if (choices.some(choice => choice.id === preferred)) $('digest-channel').value = preferred;
  } catch (error) {
    notice(error.message, true);
  }
}

function updateSendButton() {
  const button = $('send-message');
  const receipt = sentParts.get(Number($('preview-part').value));
  const account = state?.discord;
  const unavailable = !account || account.sending || account.traffic.reason ||
    state.history.some(run => run.status === 'running') ||
    Date.now() / 1000 < account.available_at || account.send_attempts >= account.send_limit;
  button.disabled = !draftPreview || Boolean(receipt) || Boolean(unavailable) || busyButtons.has(button);
}

function renderOutbox(state) {
  const { discord: account, history, settings } = state;
  const destinations = account.destinations.map(channel => ({ id: channel.id, name: `# ${channel.name || channel.id}` }));
  const runs = history.filter(run => run.guild_id === settings.guild_id && run.summaries > 0)
    .map(run => ({ id: run.id, name: `${formatDay(run.date)} · ${new Date(run.started_at).toLocaleTimeString()}` }));
  const oldDestination = $('destination').value;
  populateSelect($('destination'), destinations, 'Select a configured channel');
  if (oldDestination && !$('destination').value) invalidatePreview();
  populateSelect($('digest-run'), runs, 'Select a digest run');
  $('preview-message').disabled = !destinations.length || busyButtons.has($('preview-message'));
  $('discord-reads').textContent = number.format(account.traffic.reads);
  $('discord-pages').textContent = number.format(account.traffic.history_pages);
  $('discord-sent').textContent = number.format(account.sent_today);
  $('discord-attempts').textContent = `${account.send_attempts} / ${account.send_limit}`;
  $('discord-pace').textContent = `Discord requests are spaced by at least ${account.traffic.minimum_interval} seconds. Sends require a preview and are limited to one every 30 seconds.`;
  const wait = Math.ceil(account.available_at - Date.now() / 1000);
  const activity = account.traffic.reason || (account.sending ? 'Sending to Discord…'
    : history.some(run => run.status === 'running') ? 'Sending is paused while a digest runs.'
      : wait > 0 ? `Another message can be sent in about ${wait} seconds.`
        : account.send_attempts >= account.send_limit ? 'The send limit resets at midnight UTC.' : '');
  $('discord-hold').textContent = activity;
  $('discord-hold').hidden = !activity;
  const log = account.recent.map(event => {
    const row = node('div', undefined, 'dispatch-event');
    const title = node('div');
    const outcome = ({ sent: 'Sent', failed: 'Failed', pending: 'Awaiting confirmation', unconfirmed: 'Unconfirmed' })[event.status];
    title.append(node('strong', `${outcome} · ${event.kind === 'digest' ? 'Digest' : 'Message'}`),
      node('span', `# ${event.channel_name || event.destination} · ${new Date(event.at * 1000).toLocaleString()}`));
    row.append(title);
    const url = event.url ? topicSource({ url: event.url, author: 'Open' }, 0) : null;
    if (url) {
      url.textContent = 'Open in Discord';
      row.append(url);
    }
    return row;
  });
  $('send-activity').replaceChildren(...(log.length ? log : [node('p', 'No messages sent from this dashboard yet.', 'hint')]));
  updateSendButton();

  const routeInfo = route();
  const shared = routeInfo.run && routeInfo.channel ? `${routeInfo.run}/${routeInfo.channel}` : '';
  if (shared && shared !== openedShare && runs.some(run => run.id === routeInfo.run)) {
    openedShare = shared;
    $('compose-kind').value = 'digest';
    changeComposeKind();
    $('digest-run').value = routeInfo.run;
    if (destinations.some(channel => channel.id === routeInfo.channel)) $('destination').value = routeInfo.channel;
    loadDigestChannels(routeInfo.run, routeInfo.channel);
  }
  if (!shared) openedShare = '';
}

function showPreviewPart() {
  if (!draftPreview) return;
  const index = Number($('preview-part').value);
  const content = draftPreview.parts[index];
  if (content === undefined) return;
  const digest = draftPreview.kind === 'digest';
  renderDiscordPreview($('preview-content'), content, digest);
  $('preview-raw').textContent = content;
  $('preview-markdown').hidden = !digest;
  const chart = index === 0 ? draftPreview.image : null;
  $('preview-image').hidden = !chart;
  if (chart) {
    $('preview-image-file').src = chart;
    $('preview-image-file').alt = draftPreview.image_label || 'Channel activity chart';
  } else $('preview-image-file').removeAttribute('src');
  $('preview-size').textContent = `${number.format(content.length)} / 2,000 characters`;
  $('send-receipt').replaceChildren();
  const receipt = sentParts.get(index);
  if (receipt) {
    const destination = topicSource({ url: receipt.url, author: 'Open' }, 0);
    if (destination) {
      destination.textContent = 'Sent · Open in Discord';
      $('send-receipt').append(destination);
    }
  }
  updateSendButton();
}

function renderDiscordPreview(container, text, digest) {
  container.replaceChildren();
  if (!digest) {
    container.append(node('div', text, 'plain-preview'));
    return;
  }
  let list;
  for (const line of text.split('\n')) {
    if (line.startsWith('- ')) {
      if (!list) {
        list = node('ul');
        container.append(list);
      }
      const item = node('li');
      renderDiscordInline(item, line.slice(2));
      list.append(item);
      continue;
    }
    list = undefined;
    if (!line) continue;
    const heading = /^(###+|##|-#) (.+)$/.exec(line);
    const style = heading ? ({ '##': 'h3', '###': 'h4', '-#': 'small' })[heading[1]] : null;
    const block = node(style || 'p');
    renderDiscordInline(block, style ? heading[2] : line);
    container.append(block);
  }
}

function renderDiscordInline(container, text) {
  const syntax = /(?<!\\)\[((?:\\.|[^\[\]\\])+)\]\((https:\/\/discord\.com\/channels\/\d+\/\d+\/\d+)\)|(?<!\\)\*\*((?:\\.|[^*\\])+?)\*\*/g;
  const unescape = value => value.replace(/\\([\\*_~`|\[\]<>])/g, '$1');
  let offset = 0;
  for (const item of text.matchAll(syntax)) {
    container.append(document.createTextNode(unescape(text.slice(offset, item.index))));
    if (item[2]) {
      const reference = link(unescape(item[1]), item[2]);
      reference.target = '_blank';
      reference.rel = 'noopener noreferrer';
      container.append(reference);
    } else container.append(node('strong', unescape(item[3])));
    offset = item.index + item[0].length;
  }
  container.append(document.createTextNode(unescape(text.slice(offset))));
}

function initOutbox() {
  $('destination').addEventListener('change', invalidatePreview);
  $('compose-kind').addEventListener('change', changeComposeKind);
  $('message-text').addEventListener('input', invalidatePreview);
  $('digest-run').addEventListener('change', () => {
    invalidatePreview();
    loadDigestChannels($('digest-run').value);
  });
  $('digest-channel').addEventListener('change', invalidatePreview);
  $('include-activity-image').addEventListener('change', invalidatePreview);
  $('preview-part').addEventListener('change', showPreviewPart);
  $('compose-form').addEventListener('submit', event => {
    event.preventDefault();
    action($('preview-message'), async () => {
      const kind = $('compose-kind').value;
      const value = { kind, destination: $('destination').value };
      if (kind === 'message') value.text = $('message-text').value;
      else {
        value.run_id = draftRun?.id;
        value.channel_id = $('digest-channel').value;
        value.activity_image = $('include-activity-image').checked;
      }
      const version = draftRevision;
      const preview = await api('/api/discord/preview', 'POST', value);
      if (version !== draftRevision) return;
      draftPreview = preview;
      sentParts.clear();
      $('message-preview').hidden = false;
      $('preview-markdown').open = false;
      $('preview-part-row').hidden = preview.parts.length < 2;
      const destination = $('destination').selectedOptions[0]?.textContent || preview.destination;
      $('preview-title').textContent = `Preview for ${destination}`;
      populateSelect($('preview-part'), preview.parts.map((_, index) => ({
        id: String(index), name: `Part ${index + 1} of ${preview.parts.length}`,
      })), 'Select a part');
      $('preview-part').options[0].disabled = true;
      $('preview-part').value = '0';
      showPreviewPart();
    });
  });
  $('send-message').addEventListener('click', () => {
    if (!draftPreview) return;
    const id = draftPreview.id;
    const part = Number($('preview-part').value);
    action($('send-message'), async () => {
      try {
        const receipt = await api('/api/discord/send', 'POST', { id, part });
        if (draftPreview?.id === id) {
          sentParts.set(part, receipt);
          showPreviewPart();
        }
      } finally {
        await refresh();
      }
    });
  });
}
