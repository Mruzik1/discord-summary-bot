# Discord Digest

Discord Digest is a local dashboard for archiving a day of Discord messages and turning them into source-linked, per-channel digests. Each topic keeps the language of its discussion and identifies participants by their server nicknames. The dashboard provides an interactive topic map, run history, and a preview-first Discord composer.

## Run locally

Install [uv](https://docs.astral.sh/uv/getting-started/installation/). The project uses Python 3.12 or later and includes a dependency lockfile.

```sh
git clone https://github.com/Mruzik1/discord-summary-bot.git
cd discord-summary-bot
uv sync --locked
```

Copy `.env.example` to `.env` and fill in the credentials. Use `Copy-Item .env.example .env` in PowerShell or `cp .env.example .env` in a POSIX shell.

| Variable | Purpose | Default |
|---|---|---|
| `DISCORD_TOKEN` | Discord user-account credential for `discord.py-self` | Required |
| `GROQ_TOKEN` | Groq key with access to the configured model | Required |
| `PORT` | Local HTTP port | `4317` |

Discord requires an application bot account for permitted automation. This project uses `discord.py-self` and a user credential, which Discord prohibits for automation. The account needs permission to view and read the selected channels, plus permission to send messages and attach files for those actions. [Discord’s automation policy](https://support.discord.com/hc/en-us/articles/115002192352-Automated-User-Accounts-Self-Bots)

```sh
uv run --locked python -m discord_summary --check-tokens
uv run --locked python -m discord_summary
```

Open [127.0.0.1:4317](http://127.0.0.1:4317), or use the port from `.env`. The app supports UTF-8 and BOM-marked UTF-16 `.env` files. Restart the dashboard after editing credentials.

## Use the dashboard

1. In **Settings**, enter the server ID and save the channels to collect. **Find channels** lists supported channels. You can paste a specific thread ID into the channel list. Discord’s Developer Mode enables **Copy ID**.
2. Set the time zone, Groq model, and daily request and token budgets. The defaults are `Europe/Bratislava` and `openai/gpt-oss-20b`.
3. In **Overview**, select a date and choose **Run digest**. A run for today captures messages through the instant it starts. Earlier dates cover the full local calendar day. Use **Pause** and **Resume run** to continue the same window.
4. Open a channel summary and select a topic or participant in its map. Topic details contain decisions, next steps, open questions, and links to source messages. Related-topic indicators come from shared participants, overlapping citations, or replies connecting cited messages.
5. In **History**, filter by date, channel name, or status. Open the full run or a specific channel in Overview. **Regenerate from archive** creates a new run from saved messages and links back to the source run. The two versions remain available in History.
6. In **Discord**, choose a configured destination and compose a message or select a saved digest. Use **Preview message** to check the formatting and sources. Send each previewed part individually. For a digest, **Attach a channel activity chart to the first message** adds an optional PNG of the channel totals and hourly activity.

## Architecture

```mermaid
flowchart LR
    Browser["Browser dashboard"] --> API["aiohttp loopback API"]
    API --> Jobs["Run manager"]
    API --> Outbox["Preview and outbox"]
    Jobs --> Traffic["Paced Discord REST"]
    Outbox --> Traffic
    Traffic --> Discord["Discord"]
    Jobs --> Archive["Message pages and archives"]
    Archive --> Digest["Chunk, extract, merge, resolve"]
    Digest --> Groq["Groq"]
    Digest --> Results["Digest and source links"]
    Results --> API
    Results --> Outbox
    Outbox --> Image["Optional PNG"]
```

| Module | Responsibility |
|---|---|
| `discord_summary/config.py` | Environment, settings validation, and local-day boundaries |
| `discord_summary/server.py` | Loopback HTTP routes, dashboard assets, and download endpoints |
| `discord_summary/jobs.py` | Run lifecycle, archive checkpoints, regeneration, and history |
| `discord_summary/providers.py` and `traffic.py` | Discord and Groq clients, rate limits, and usage accounting |
| `discord_summary/summarize.py` and `language.py` | Bounded transcripts, topic extraction and merging, nickname and reference resolution |
| `discord_summary/digest.py`, `activity_image.py`, and `outbox.py` | Discord Markdown, semantic pagination, optional PNG, previews, and send receipts |
| `dashboard/` | Browser views, charts, topic maps, and compose controls |

### Collection and summarization

The run manager computes a fixed time window in the selected time zone and checks that every channel belongs to the configured server. Discord history pages are saved as checkpoints so a paused or interrupted run can resume. Each complete channel archive contains the captured text, author information, source links, and attachment metadata.

The summarizer sends bounded transcript batches to Groq with the archived nicknames and exact attribution tags. Groq selects each topic’s original language and returns sections and source references. Related topics merge only within the same language. The application resolves nicknames and URLs from the archive and keeps a cache keyed by model, prompt, and input. Attachment information is stored as metadata and URLs. The dashboard uploads a generated PNG only after you confirm its send.

Discord REST operations run sequentially with at least 2.5 seconds between requests. The client handles ordinary rate limits and pauses on longer limits or account verification. The local Groq budget resets at midnight UTC and applies to this dashboard’s requests. Groq also applies its own account limits.

### Sending

Digest parts use Discord headings and lists with labeled jump links. Each posted topic shows up to six representative links, with the full set of saved references in Overview and the summary JSON. Pagination keeps complete topics together when they fit and repeats the topic heading when a continuation is needed. The composer renders this format and exposes the raw Markdown for review. The optional PNG is generated locally from the selected digest’s hourly message counts.

Sends require a preview, a configured destination, and an individual click for each part. Mention notifications are suppressed. The dashboard allows one attempt every 30 seconds and 20 attempts per UTC day. If a send is unconfirmed, check Discord before trying again.

## Data and diagnostics

| Location | Contents |
|---|---|
| `data/settings.json` | Server, channels, time zone, Groq model, and budgets |
| `data/runs/<run-id>/run.json` | Run date and window, status, channel statistics, and source-run relationship |
| `data/runs/<run-id>/<channel-id>/collection/` | Temporary history pages during collection |
| `data/runs/<run-id>/<channel-id>/messages.json` | Completed channel archive |
| `data/runs/<run-id>/<channel-id>/summary.json` | Topics, languages, nicknames, source links, and statistics |
| `data/cache/` and `data/usage/` | Reusable Groq results and usage by UTC day |
| `data/discord/` | Discord request counts, cooldowns, and send receipts |

The dashboard binds to loopback and keeps `.env` and `data/` out of Git. Older digests remain readable. Regenerate an older run to apply the current prompts, language metadata, and attribution format.

- If Discord authentication fails, update `.env` and rerun `--check-tokens`.
- If a channel is missing, verify account access and add its channel or thread ID manually.
- If Groq pauses a run, check the selected model and daily budget, then resume after the applicable limit resets.

Run the local test suite with the same locked environment.

```sh
uv run --locked python -m unittest discover -s tests -v
```
