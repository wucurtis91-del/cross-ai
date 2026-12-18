# Cross-AI

[中文](README.md) · [Install](#install) · [Team guide](skills/cross-ai/references/team.en.md) · [Orca community plugin](https://orca.dev/plugins/wucurtis91-del/cross-ai-handoff) · [![Tests](https://github.com/wucurtis91-del/cross-ai/actions/workflows/test.yml/badge.svg)](https://github.com/wucurtis91-del/cross-ai/actions/workflows/test.yml)

**Give Claude Code, Codex and Antigravity a shared task list.**

Let Claude coordinate, ask Codex to add pagination to a search API, and have Antigravity review the change. If you switch leads midway, the next agent can see who owns each task, which checks passed and what’s still open. Any of the three can lead, implement or review.

Cross-AI uses each provider's official CLI and your own login. Turn on [optional conversation sync](docs/sync.en.md) to bring recent context into the next app.

After installation, preview that assignment offline. This command makes no model calls and leaves your project files untouched.

```sh
cross-ai team plan --mode build --from claude --to codex --reviewer agy \
  'Add pagination to the search API'
```

![cross-ai demo: halfway through a change in Codex, you switch to Claude Code; the first message gets Codex's handoff card and a quota note attached by the hook; then the quota of all three, and the whole conversation moved to Codex](docs/demo/demo.en.gif)

<sub>The terminal output in the animation is what cross-ai really prints ([docs/demo/make_demo.py](docs/demo/make_demo.py) runs it against the test fakes in a temporary folder); the conversation and quota numbers are made up.</sub>

[Changelog](CHANGELOG.md) · [Workspaces and verification](docs/team-workspaces.en.md) · [Switching leads across repositories](skills/cross-ai/references/orca.en.md)

## Handing off work in Orca

Ask the incoming agent, “What’s done, and who’s waiting for my reply?” [Cross-AI Handoff](https://orca.dev/plugins/wucurtis91-del/cross-ai-handoff) is an optional Orca community plugin. It reads the Cross-AI team’s status and the coordinator’s unread messages. Reading leaves them unread. Use the [Cross-AI CLI](skills/cross-ai/references/orca.en.md) to change leads.

1. On the agent’s host, [install from the main branch](#install). Run `cross-ai mcp serve --help` and check for `--handoff-only`. The older `v0.2.1` tag lacks this option.
2. With Orca 1.4.276 or later, follow the [plugin installation guide](https://github.com/wucurtis91-del/cross-ai-handoff#install-in-orca) to review the command and permissions. Limit access to trusted agents because results can include project paths and message text.
3. Run `cross-ai team list --cwd . --json` in your project and give the agent an existing Cross-AI team ID. An Orca Run ID identifies a separate record.

Cross-AI can also use local Orca workspaces for parallel edits without this plugin. Orca has merged our [warning about switching runs](https://github.com/stablyai/orca/pull/65977) and [correction to the MCP plugin guide](https://github.com/stablyai/orca/pull/65980).

## What it does

**Calling each other** (the `cross-ai` command, plus a skill all three apps can read)

- `ask`: hand a question or a whole task to another app, or ask several the same question. Read-only by default; `--keep` / `--resume` to follow up.
- `review`: have one or several apps review git changes, ordered by severity with file and line; with several, a "comparison" too.
- `transfer`: move a whole conversation to any other of the three and continue there (all six directions).
- `--background` + `jobs` / `status` / `result` / `cancel`: run big jobs out of the way.
- `quota` + `statusline`: how much is left in every quota window of all three, when it resets, and which has the most headroom (no quota spent).
- `rules`: sync one master rules file into all three apps' global instructions.
- `mcp`: a table of which MCP servers each app has, and the official commands to fill the gaps.
- `skills`: the three apps do not need one shared skill folder: see which app has each skill and whether the contents match, and copy or link the missing ones; when handing work over (`ask --skill`, `transfer`, handoff cards), the instructions of skills the other app lacks go along.
- `check`: are the three installed and logged in.

**Conversation sync** (optional, `sync/ai_sync.py`)

- Incrementally exports all three apps' local transcripts to Markdown, extracts a handoff card per conversation (no model involved), and keeps the newest card of each app in `HANDOFF.md`.
- An opt-in one-way memory mirror lets you open full notes from the shared directory after switching apps. See the [sync guide](docs/sync.en.md).
- Through each vendor's hooks: when you switch to another app and send the first message, the other two apps' new activity (handoff cards, newly saved memories) is attached as background; when this app's quota is nearly used up, a note is added.
- Optional digest files go into the rules folders Claude Code / Antigravity read in every conversation.
- If one app's transcripts suddenly cannot be read (usually a format change in an update), you get a ⚠ notice instead of silent failure.

## Install

Requires Python 3.9+ (standard library only), git, and the CLIs you want to use ([Codex CLI](https://developers.openai.com/codex/cli), [Claude Code](https://claude.com/claude-code), [Antigravity CLI](https://antigravity.google/)), each logged in. macOS and Linux; Windows is experimental and untested.

```bash
git clone https://github.com/wucurtis91-del/cross-ai.git
cd cross-ai
./install.sh --lang en               # English messages and the English skill
./install.sh --lang en --sync        # plus conversation sync (each app's config is backed up first)
```

Messages default to Chinese; `--lang en` (or `CROSS_AI_LANG=en`) makes the whole CLI English, including the prompts sent to the other apps.
After installing sync, Codex asks you to trust the new hooks once: type `/hooks` in the CLI, or Settings > Hooks in the app.
What the install script does, the background service, and how to uninstall: [docs/install.en.md](docs/install.en.md).

## Common commands

In any of the three apps you can just say "have Codex and Antigravity review this", "ask Gemini what it thinks" or "continue this in Codex", and the assistant follows the skill. Or use it in a terminal:

```bash
cross-ai ask --to codex "Can this regex backtrack catastrophically?" --file src/parse.py
cross-ai ask --to codex,agy "SQLite or DuckDB for this?"   # ask several at once
cross-ai review --to codex,agy                # several apps review uncommitted changes, plus a comparison
cross-ai transfer --to codex                  # move this whole conversation to Codex
cross-ai quota                                # quota left in all three, without spending any
cross-ai mcp serve                            # serve read-only tools to MCP clients
cross-ai mcp serve --handoff-only             # expose only team status and unread mail
cross-ai check                                # are the three installed and logged in
```

Every command and option: [docs/commands.en.md](docs/commands.en.md).

## How it differs from similar projects

| | cross-ai | "Second opinion" plugins | Unified proxies / relays (CLIProxyAPI etc.) |
|---|---|---|---|
| All three call each other (any of them can call the other two) | ✓ | Mostly only outward from Claude | ✓, but you hand your login tokens to the proxy |
| Several reviewers at once + comparison | ✓ | Some | — |
| Conversation sync, background attached when switching | ✓ | — | — |
| Move a whole conversation to another app | ✓ (Claude Code → Codex through the official API; other directions synthesized) | Only Codex's official plugin (Claude Code → Codex) | — |
| Quota of all three, shared rules, MCP and skill comparison | ✓ | — | — |
| Login | Each official client's own login | Same | Extracts and forwards OAuth tokens, against several vendors' terms, risks account bans |

## Principles

- **Official CLIs and their own logins only**: login tokens are never read or forwarded; no proxies, no account rotation.
- **Read-only by default**. A single-target ask can edit files with `--write` or the `default_write` setting. Reviews are always read-only. Claude Code can search and read public web pages even in read-only mode.
- **Likely secrets are removed before anything is sent**: things that look like API keys or private keys in the question, attached files or patch become `[REDACTED]`.
- **An unfinished review is not a clean review**: timeouts, empty answers and plans-instead-of-answers are reported as "did not finish".
- **Your config is backed up before any change**, everything that can be previewed is previewed first, and hand edits are never overwritten.

All design choices and what it cannot do: [docs/reference.en.md](docs/reference.en.md).

## Documentation

| | |
|---|---|
| [Commands](docs/commands.en.md) | every option of ask, review, background jobs, transfer, quota, rules, mcp, skills, check |
| [Conversation sync](docs/sync.en.md) | exports, handoff cards, hooks, memories, digest files, ⚠ notices, background service |
| [Install details and uninstall](docs/install.en.md) | everything `install.sh` does, English mode, uninstalling |
| [Configuration, design choices, limits and tests](docs/reference.en.md) | `config.json`, environment variables, why it works this way, what it cannot do, running the tests |
| [Vendor CLI notes](skills/cross-ai/references/vendors.md) (Chinese) | each CLI's flags, transcript formats and known pitfalls |

## Acknowledgements

Ideas borrowed from openai/codex-plugin-cc, trailofbits/skills and padak/claude-code-kit; see [ACKNOWLEDGEMENTS.md](ACKNOWLEDGEMENTS.md). MIT licensed. Not affiliated with OpenAI, Anthropic or Google.
