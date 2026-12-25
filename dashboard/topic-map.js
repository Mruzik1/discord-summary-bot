'use strict';

const topicDrawings = new WeakMap();
const topicObserver = new ResizeObserver(entries => {
  for (const entry of entries) topicDrawings.get(entry.target)?.();
});
const TOPICS_PER_PAGE = 8;
const PEOPLE_PER_MAP = 14;

function disconnectTopicMaps(container) {
  for (const graph of container.querySelectorAll('.topic-graph')) topicObserver.unobserve(graph);
}

function topicSource(reference, position, timezone) {
  if (!/^https:\/\/discord\.com\/channels\/\d+\/\d+\/\d+$/.test(reference.url)) return null;
  const stamp = new Date(reference.created_at);
  const time = timezone && Number.isFinite(stamp.getTime()) ? stamp.toLocaleTimeString(undefined, {
    timeZone: timezone, hour: '2-digit', minute: '2-digit',
  }) : '';
  const source = link(time ? `${reference.author} · ${time}` : `[${position + 1}] ${reference.author}`, reference.url);
  source.target = '_blank';
  source.rel = 'noopener noreferrer';
  return source;
}

function drawTopicLinks(graph, canvas, topicNodes, peopleNodes, topics, active, personFilter) {
  const bounds = graph.getBoundingClientRect();
  if (!bounds.width || !bounds.height) return;
  const scale = window.devicePixelRatio || 1;
  canvas.width = Math.ceil(bounds.width * scale);
  canvas.height = Math.ceil(bounds.height * scale);
  const context = canvas.getContext('2d');
  context.scale(scale, scale);
  const paths = [];
  for (const topic of topics) {
    const start = topicNodes.get(topic.key).getBoundingClientRect();
    for (const person of topic.participants) {
      const peer = peopleNodes.get(person.id);
      if (!peer) continue;
      const end = peer.getBoundingClientRect();
      paths.push({
        x1: start.right - bounds.left, y1: start.top + start.height / 2 - bounds.top,
        x2: end.left - bounds.left, y2: end.top + end.height / 2 - bounds.top,
        active: topic.key === active && (!personFilter || person.id === personFilter),
      });
    }
  }
  paths.sort((first, second) => Number(first.active) - Number(second.active));
  for (const path of paths) {
    const middle = (path.x1 + path.x2) / 2;
    context.beginPath();
    context.moveTo(path.x1, path.y1);
    context.bezierCurveTo(middle, path.y1, middle, path.y2, path.x2, path.y2);
    context.strokeStyle = path.active ? '#6d52ca' : '#dcd6f0';
    context.lineWidth = path.active ? 2 : 1;
    context.stroke();
  }
}

function createTopicMap(summary) {
  const topics = summary.topics.map((topic, index) => ({
    ...topic, key: topic.id || `topic-${index + 1}`,
    people: new Set(topic.participants.map(person => person.id)),
    sources: new Set(topic.references.map(ref => ref.id)),
  }));
  const component = node('section', undefined, 'topic-workspace');
  const heading = node('div', undefined, 'map-heading');
  heading.append(node('h3', 'Topic map'), node('span', `${number.format(topics.length)} topics`));
  const frame = node('div', undefined, 'map-frame');
  const map = node('div', undefined, 'map-panel');
  const labels = node('div', undefined, 'map-labels');
  labels.append(node('span', 'Topics'), node('span', 'Participants'));
  const graph = node('div', undefined, 'topic-graph');
  const canvas = node('canvas', undefined, 'topic-edges');
  canvas.setAttribute('aria-hidden', 'true');
  const topicColumn = node('div', undefined, 'map-topics');
  const peopleColumn = node('div', undefined, 'map-people');
  graph.append(canvas, topicColumn, peopleColumn);
  const controls = node('div', undefined, 'map-controls');
  const detail = node('div', undefined, 'selected-topic');
  map.append(labels, graph, controls);
  frame.append(map, detail);
  component.append(heading, frame);

  let selected = topics[0];
  let personFilter = '';
  let page = 0;
  const redraw = (focusKey) => {
    const filtered = personFilter ? topics.filter(topic => topic.people.has(personFilter)) : topics;
    const visible = filtered.slice(page * TOPICS_PER_PAGE, (page + 1) * TOPICS_PER_PAGE);
    const people = new Map();
    for (const topic of visible) {
      for (const person of topic.participants) {
        const row = people.get(person.id) || { ...person, count: 0 };
        row.count++;
        people.set(person.id, row);
      }
    }
    const ordered = [...people.values()].sort((first, second) =>
      Number(second.id === personFilter) - Number(first.id === personFilter) ||
      Number(selected.people.has(second.id)) - Number(selected.people.has(first.id)) ||
      second.count - first.count || first.display_name.localeCompare(second.display_name)
    );
    const topicNodes = new Map(visible.map(topic => {
      const button = node('button', topic.title, 'map-node topic-node');
      button.type = 'button';
      button.setAttribute('aria-pressed', String(topic.key === selected.key));
      button.addEventListener('click', () => selectTopic(topic));
      return [topic.key, button];
    }));
    const peopleNodes = new Map(ordered.slice(0, PEOPLE_PER_MAP).map(person => {
      const button = node('button', undefined, 'map-node person-node');
      const avatar = node('span', Array.from(person.display_name.trim())[0]?.toUpperCase() || '•', 'person-initial');
      avatar.setAttribute('aria-hidden', 'true');
      button.type = 'button';
      button.append(avatar, node('span', person.display_name));
      button.title = person.display_name;
      button.setAttribute('aria-pressed', String(person.id === personFilter));
      button.classList.toggle('linked', selected.people.has(person.id));
      button.addEventListener('click', () => {
        personFilter = personFilter === person.id ? '' : person.id;
        if (personFilter && !selected.people.has(personFilter)) selected = topics.find(topic => topic.people.has(personFilter));
        const current = personFilter ? topics.filter(topic => topic.people.has(personFilter)) : topics;
        page = Math.floor(current.indexOf(selected) / TOPICS_PER_PAGE);
        redraw(person.id);
      });
      return [person.id, button];
    }));
    topicColumn.replaceChildren(...topicNodes.values());
    peopleColumn.replaceChildren(...peopleNodes.values());
    if (ordered.length > PEOPLE_PER_MAP) peopleColumn.append(node('span', `+${ordered.length - PEOPLE_PER_MAP} in topic details`, 'map-more'));
    const draw = () => drawTopicLinks(graph, canvas, topicNodes, peopleNodes, visible, selected.key, personFilter);
    topicDrawings.set(graph, draw);
    requestAnimationFrame(draw);

    const previous = node('button', '‹', 'secondary compact');
    previous.type = 'button';
    previous.setAttribute('aria-label', 'Previous topics');
    previous.disabled = page === 0;
    previous.addEventListener('click', () => movePage(page - 1));
    const next = node('button', '›', 'secondary compact');
    next.type = 'button';
    next.setAttribute('aria-label', 'Next topics');
    next.disabled = (page + 1) * TOPICS_PER_PAGE >= filtered.length;
    next.addEventListener('click', () => movePage(page + 1));
    controls.replaceChildren(previous, node('span', `${page * TOPICS_PER_PAGE + 1}–${page * TOPICS_PER_PAGE + visible.length} of ${filtered.length}`), next);
    if (personFilter) {
      const clear = node('button', 'Clear participant filter', 'map-clear');
      clear.type = 'button';
      clear.addEventListener('click', () => {
        personFilter = '';
        selectTopic(selected);
      });
      controls.append(clear);
    }
    renderTopicDetails(detail, selected, topics, selectTopic, summary.timezone);
    (topicNodes.get(focusKey) || peopleNodes.get(focusKey))?.focus({ preventScroll: true });

    function movePage(index) {
      page = index;
      selected = filtered[page * TOPICS_PER_PAGE];
      redraw(selected.key);
    }
  };

  function selectTopic(topic) {
    if (personFilter && !topic.people.has(personFilter)) personFilter = '';
    selected = topic;
    const filtered = personFilter ? topics.filter(item => item.people.has(personFilter)) : topics;
    page = Math.floor(filtered.indexOf(topic) / TOPICS_PER_PAGE);
    redraw(topic.key);
  }

  topicObserver.observe(graph);
  redraw();
  return component;
}

function renderTopicDetails(container, topic, topics, selectTopic, timezone) {
  const title = node('h3', topic.title);
  const facts = node('div', undefined, 'topic-facts');
  for (const [field, label] of [['decisions', 'Decisions'], ['next_steps', 'Next steps'], ['open_questions', 'Open questions']]) {
    if (!topic[field]?.length) continue;
    const block = node('section');
    const items = node('ul');
    items.append(...topic[field].map(item => node('li', item)));
    block.append(node('h4', topic.labels?.[field] || label), items);
    facts.append(block);
  }
  const people = node('div', undefined, 'topic-people');
  people.append(...topic.participants.map(person => node('span', person.display_name)));
  const sources = node('div', undefined, 'references topic-sources');
  sources.append(...topic.references.map((reference, position) => topicSource(reference, position, timezone)).filter(Boolean));
  const related = topics.filter(item => item !== topic).map(item => {
    const shared = item.participants.filter(person => topic.people.has(person.id)).length;
    const source = item.references.some(ref => topic.sources.has(ref.id) || topic.sources.has(ref.reply_to)) ||
      topic.references.some(ref => item.sources.has(ref.reply_to));
    return { item, shared, source };
  }).filter(item => item.shared || item.source)
    .sort((first, second) => Number(second.source) - Number(first.source) || second.shared - first.shared);

  container.replaceChildren(title, node('p', topic.summary, 'topic-narrative'), facts);
  if (people.childNodes.length) container.append(node('h4', topic.labels?.participants || 'Participants'), people);
  if (sources.childNodes.length) container.append(node('h4', topic.labels?.references || 'Message references'), sources);
  if (related.length) {
    const ties = node('div', undefined, 'topic-ties');
    for (const { item, shared, source } of related) {
      const button = node('button', undefined, 'topic-tie');
      button.type = 'button';
      const reason = source ? 'Linked sources' : `${shared} shared ${shared === 1 ? 'participant' : 'participants'}`;
      button.append(node('strong', item.title), node('span', reason));
      button.addEventListener('click', () => selectTopic(item));
      ties.append(button);
    }
    container.append(node('h4', 'Related topics'), ties);
  }
}
