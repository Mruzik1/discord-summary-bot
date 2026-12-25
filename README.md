# Discord Digest

Discord Digest collects a calendar day's messages from selected channels on one server and produces a digest for each channel. Topics include the participating accounts' display names and links to the original Discord messages. The dashboard shows message counts, participants, hourly activity, Groq usage, and previous runs.

## Run locally

Install [uv](https://docs.astral.sh/uv/getting-started/installation/). Put the two credentials in a local `.env` using [.env.example](.env.example). The app accepts both UTF-8 and BOM-marked UTF-16 files.

```sh
uv sync --locked
uv run --locked python -m discord_summary --check-tokens
uv run --locked python -m discord_summary
```

Open [127.0.0.1:4317](http://127.0.0.1:4317). In **Settings**, enter the server ID and the selected channel IDs. **Find channels** can populate the picker after a successful Discord login. You can paste a specific thread ID into the channel list. Each selected channel or thread gets its own digest.

`DISCORD_TOKEN` is the user-account token used by `discord.py-self`. Discord [prohibits user-account automation](https://support.discord.com/hc/en-us/articles/115002192352-Automated-User-Accounts-Self-Bots). The account needs access to the selected channels and their message history. Restart the dashboard after editing `.env`.

## Digests and budgets

- **Run digest** defaults to today in the configured time zone. You can pick an earlier date. A run for today ends at the instant you start it. Run again for a later snapshot.
- Discord history is paginated across the entire selected window. Each archive is saved before summarization and includes text, author information, attachment metadata, and source URLs. Attached files are kept as metadata and links.
- Long conversations are split into bounded chunks. Groq extracts grounded topics from each chunk and combines related topics in bounded passes. The app resolves source links and participant names from archived Discord messages.
- The default model is `openai/gpt-oss-20b`. The app tracks its own usage across runs, reserves space for the next chunk against the daily budget, and uses Groq's retry delay on short rate limits. The budget counts requests and tokens used by this dashboard. Groq also applies its own account-wide limits.
- Use **Resume run** after a rate limit clears or a credential or permission is fixed. The app uses the original time window and reuses saved archives and completed chunks. The dashboard applies the current request and token budgets when you resume.

## Local data

- `data/settings.json` holds the dashboard settings.
- `data/runs/<run-id>/run.json` records each run's date, window, and progress.
- `data/runs/<run-id>/<channel-id>/messages.json` holds the channel archive.
- `data/runs/<run-id>/<channel-id>/summary.json` holds the digest with statistics, participants, and references.
- `data/cache/` and `data/usage/` hold resumable Groq results and usage records.

The dashboard binds to loopback. Summarization sends selected message text and textual attachment metadata to Groq. The project keeps `.env` and the entire `data/` directory out of version control.

```sh
uv run --locked python -m unittest discover -s tests -v
```
