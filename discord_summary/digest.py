import re
from datetime import datetime
from zoneinfo import ZoneInfo

import discord

from .language import TOPIC_SECTIONS, language_labels

MAX_MESSAGE_SIZE = 2000
MAX_DISCORD_REFERENCES = 6
DISCORD_URL = re.compile(r"https://discord\.com/channels/\d+/\d+/\d+")
MARKDOWN_LINK_CHARS = re.compile(r"([\[\]<>])")


def message_size(text):
    try:
        return len(text.encode("utf-16-le")) // 2
    except UnicodeEncodeError:
        raise ValueError("The message contains an invalid Unicode character.") from None


def markdown(text):
    plain = " ".join(text.split())
    return MARKDOWN_LINK_CHARS.sub(r"\\\1", discord.utils.escape_markdown(discord.utils.escape_mentions(plain)))


def digest_language(summary):
    languages = summary.get("languages", [])
    if len(languages) == 1:
        return languages[0]
    return "und" if languages or summary.get("summary_version", 0) >= 3 else "en"


def pack_blocks(blocks, maximum, separator):
    packed = []
    current = ""
    for block in blocks:
        joined = current + separator + block if current else block
        if current and message_size(joined) > maximum:
            packed.append(current)
            current = block
        else:
            current = joined
    if current:
        packed.append(current)
    return packed


def split_text(text, maximum):
    while message_size(text) > maximum:
        remaining = maximum
        end = 0
        while end < len(text):
            units = 2 if ord(text[end]) > 0xFFFF else 1
            if remaining < units:
                break
            remaining -= units
            end += 1
        window = text[:end]
        # Prefer a complete sentence near the limit, then a word boundary.
        sentence = max(window.rfind(mark) for mark in (". ", "! ", "? ", "。", "！", "？"))
        boundary = sentence + 1 if sentence > end * 0.6 else window.rfind(" ")
        if boundary > end * 0.5:
            end = boundary
        if text[end - 1] == "\\":
            end -= 1
        yield text[:end].rstrip()
        text = text[end:].lstrip()
    if text:
        yield text


def section_blocks(label, lines, maximum, bullet=False):
    prefix = f"**{label}**\n" if label else ""
    marker = "- " if bullet else ""
    size = maximum - message_size(prefix)
    rows = (marker + part for line in lines for part in split_text(line, size - len(marker)))
    return [prefix + page for page in pack_blocks(rows, size, "\n")]


def reference_link(reference, timezone):
    url = reference["url"]
    if not DISCORD_URL.fullmatch(url):
        return None
    try:
        stamp = datetime.fromisoformat(reference.get("created_at", "")).astimezone(timezone).strftime("%H:%M")
    except (ValueError, TypeError):
        stamp = ""
    author = markdown((reference.get("author") or "↗")[:75])
    return f"[{author}{f' · {stamp}' if stamp else ''}]({url})"


def topic_parts(topic, timezone, maximum, default_language):
    language = topic.get("language") or default_language
    labels = language_labels(language)
    title = markdown(topic["title"][:150])
    heading = f"### {title}"
    continuation = f"{heading} · {labels['continued']}"
    size = maximum - message_size(continuation) - 2
    blocks = section_blocks("", [markdown(topic["summary"])], size)
    for field in TOPIC_SECTIONS:
        lines = [markdown(item) for item in topic.get(field, [])]
        blocks.extend(section_blocks(labels[field], lines, size, bullet=True))
    people = [markdown((person.get("nickname") or person["display_name"])[:150]) for person in topic["participants"]]
    # Keep duplicate-name disambiguators from the resolved display name.
    for index, person in enumerate(topic["participants"]):
        if person.get("nickname") and person["display_name"].startswith(person["nickname"] + " (@"):
            people[index] = markdown(person["display_name"][:150])
    people_lines = [" · ".join(f"**{person}**" for person in people[index:index + 4])
                    for index in range(0, len(people), 4)]
    blocks.extend(section_blocks(labels["participants"], people_lines, size, bullet=True))
    refs = list(dict.fromkeys(link for ref in topic["references"] if (link := reference_link(ref, timezone))))
    if len(refs) > MAX_DISCORD_REFERENCES:
        indexes = [round(index * (len(refs) - 1) / (MAX_DISCORD_REFERENCES - 1))
                   for index in range(MAX_DISCORD_REFERENCES)]
        rows = [refs[index] for index in indexes]
        rows.append(labels["more_references"].format(count=len(refs) - len(indexes)))
    else:
        rows = refs
    blocks.extend(section_blocks(labels["references"], rows, size, bullet=True))
    return [
        f"{heading if index == 0 else continuation}\n\n{body}"
        for index, body in enumerate(pack_blocks(blocks, size, "\n\n"))
    ]


def digest_parts(summary):
    language = digest_language(summary)
    labels = language_labels(language)
    zone = ZoneInfo(summary.get("timezone", "UTC"))
    channel = markdown(summary["channel_name"][:100])
    header = f"## {labels['digest']} · #{channel}\n-# {summary['date']} · {zone.key}"
    budget = MAX_MESSAGE_SIZE - message_size(header) - 40
    topics = [part for topic in summary["topics"] for part in topic_parts(topic, zone, budget, language)]
    bodies = pack_blocks(topics or [labels["empty"]], budget, "\n\n")
    parts = []
    for index, body in enumerate(bodies, 1):
        part = "\n-# " + labels["part"].format(index=index, total=len(bodies)) if len(bodies) > 1 else ""
        parts.append(f"{header}{part}\n\n{body}")
    return parts
