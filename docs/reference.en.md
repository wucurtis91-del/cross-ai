# Configuration, design choices, limits and tests

[← README](../README.en.md) · [中文](reference.md)

## Configuration: `~/.cross-ai/config.json`

Everything is optional. A missing or broken file counts as empty.

| Key | Default | Purpose |
|---|---|---|
| `lang` | `"zh"` | UI language: `"en"` for English (the `CROSS_AI_LANG` environment variable wins). In English mode, prompts sent to the other apps are English too |
| `default_models` | — | `{"codex": "…", "claude": "…", "agy": "…"}`: used when `--model` is not given (keys `antigravity` and `gemini` work too) |
| `allow_commands` | — | Command prefixes always allowed (string or list), merged with `--allow-cmd` |
| `default_write` | `false` | `true`: a one-target `ask` is writable by default, like `--write` (the other app may change files in the working directory, and Codex keeps its plugins, apps, automations and MCP servers). Several targets at once, `review`, team dispatches and the MCP `ask` stay read-only; `--read-only` opts out once; if another writer holds the workspace, the call runs read-only |
| `agy_seed_model` | — | Model for the one call `transfer --to agy` makes (else `default_models` for agy) |
| `quota_warn_percent` | `15` | Warn when a quota window is down to this percent or less |
| `agy_quota_group` | `"Gemini"` | Which Antigravity model group the quota note watches (matched by substring; `""` or `null` means all) |
| `statusline_chain`, `statusline_prev` | — | Written by `statusline install`: your previous status line command and setting, used by `uninstall` |
| `mcp_ignore` | — | Server names `mcp status` / `sync` ignore (list or comma-separated) |
| `skills_ignore` | — | Skill names `skills sync` ignores (string or list; `*` wildcards allowed) |
| `scheduled_title_prefixes` | — | Conversations whose title starts with one of these count as automated (a string or a list of strings) |
| `memory_globs` | see Memories in [Conversation sync](sync.en.md) | `{"claude": [glob…], "codex": […], "agy": […]}`: supports `~`, `$VAR`, `**`; entries starting with `!` exclude (without `/`, matched against the file name); an app you list replaces that app's default |
| `digest` | — | `{"claude": path, "agy": path}`: where digest files go (`install --digest` sets defaults) |
| `inject_max_items` | `3` | How many of the other apps' conversations a hook attaches at most (0–20; 0 attaches no conversations, only new memories and notices) |

Environment variables: `CROSS_AI_HOME` (data directory, default `~/.cross-ai`), `CROSS_AI_LANG` (`en` / `zh`), `CODEX_HOME` (default `~/.codex`), `CROSS_AI_CODEXBAR` (if the CodexBar CLI lives elsewhere), `CROSS_AI_DEPTH` (set by cross-ai for child processes; ≥ 1 means no further calls).

The data directory also holds `calls.jsonl` (call log), `jobs/`, `quota/`, `transfers/` (transcripts for Antigravity to read; the latest 20 are kept), `sync/` (sync state, card data, locks), `rules.md`, `skill-en/` `backups/skills/` (skills replaced by `skills sync`) and `plugins/` (local plugin targets, below) and `speed/` (per-session output speed for QuotaIsland, kept one day).

## Local plugin targets: `~/.cross-ai/plugins/*.py`

A `--to` target only for your own machine (say, a model running locally) goes in a plugin file in the data dir's `plugins/` folder, with no change to the repository. On every start cross-ai loads the `*.py` files there in file-name order (files starting with `_` or `.` are skipped); a plugin that is broken, lacks a field or reuses an existing name is skipped with a note and does not affect the rest.

Plugin targets are always treated as **models without tools**: `ask` / `review` only; they cannot read files, run commands or keep sessions. So `--write` and `--resume` are errors and `--keep` / `--allow-cmd` have no effect; the prompt starts with a line saying it has no tools and must answer from the pasted text; `--file` / `--context` inputs that were not pasted are listed on standard error; for review the diff must be pasted in whole, and over 80k characters it is not sent (an error if it is the only reviewer, a "not completed" section next to the others). `transfer`, `quota`, `rules` and `mcp` do not know plugin targets.

Each file defines a `TARGET`:

```python
def run(prompt, opts):          # opts has model, effort, timeout, cwd, ... (model comes from default_models if --model is not given)
    ...
    return {"ok": True, "answer": "the answer", "model": "model name", "tokens": 123}
    # failure: {"ok": False, "error": "reason for people", "incomplete": "short reason it did not finish (optional)"}

TARGET = {
    "key": "mymodel",                     # the --to name: starts with a lowercase letter; letters, digits, - and _
    "name": "My model",                   # display name
    "run": run,
    "aliases": ["mm"],                    # optional: other names --to accepts
    "help": ("中文说明", "English help"), # optional: shown in the --to help
    "free": True,                         # optional: the cost line says "free"
    "cost_base": 0,                       # optional: start-up overhead in tokens, for the estimate
    "check": lambda: "running",           # optional: its line in cross-ai check
}
```

An exception from `run` becomes that target's failure instead of crashing the call; likely secrets in answers and errors are redacted as usual. Config `default_models` also accepts plugin names and aliases. Plugins are plain Python code: like `config.json`, only put there what you wrote and trust.

## Design choices

- **Only official CLIs and their own logins**: no reading or forwarding of login tokens, no proxies, no account rotation. Not the vendors' MCP servers either: they change faster than the CLIs, and plugins built on them have broken on every start before.
- **Read-only by default**: the other app may change files only with an explicit `--write`, and only one target at a time; reviews are always read-only.
- **Likely secrets are removed before sending**: anything in the question, pasted files and patches that looks like an API key or private key becomes `[REDACTED]` (`[已隐去]` in Chinese mode). The other app still sees the originals if it reads files in the working directory itself.
- **Unfinished ≠ no problems**: timeouts, empty answers and plan-only replies are reported as "did not finish". Exit code 0 is not enough.
- **No loops**: an app called through cross-ai cannot call a third one (`CROSS_AI_DEPTH`), and hooks inject nothing in such child processes.
- **Do not lead with your own conclusion**: the skill tells the assistant to give only the question and raw material, so the other app does not just agree.
- **Handoff cards are extracted by rules**: no model call, so hooks stay fast and free and cannot invent things that are not in the transcript.
- **Back up before changing user config**, dry run or print-only wherever possible, and never overwrite hand edits.
- **Hooks must never drag the host app down**: timeouts and errors are silent; if the lock is taken, that round is skipped; backfilling cards for many old sessions spends at most 1.5 s per run.
- **Python standard library only**, from 3.9 up.

## What it cannot do, and why

- **Only Claude Code → Codex has an official whole-conversation handoff API.** Other directions are synthesized: tool calls shrink to one-line summaries, and very long transcripts lose their oldest parts. Antigravity has no import API at all, so the only way in is one model call that reads the transcript (hence `--confirm-cost`).
- **Sync and `transfer` depend on each app's local transcript format**, which is not a public API and can change in an update. When reading fails you get a ⚠ notice, and cross-ai needs an update.
- **Antigravity cannot run terminal commands under `--print` by default**; when it tries, the answer often comes back empty. Only the prefixes in `--allow-cmd` can be allowed. Complex verification is better given to Codex or Claude.
- **Claude's quota can only come from the status line**: cross-ai does not touch login tokens, and Claude Code has no free quota command a script can call (`/usage` is only in the UI). So `statusline` must be installed, and it only updates when the Claude Code CLI refreshes its status line (the desktop app does not); or use CodexBar. Codex's numbers are from the last time Codex was used.
- **Synthesized Claude Code sessions do not show up in the desktop app's sidebar**; open them with `claude --resume`.
- **`--allow-cmd` is not a sandbox**: it only blocks prefixes that obviously change files (`git log --output=FILE` can still write, for example); the real protection is each app's own read-only mode.
- **Hooks attach summaries, not full transcripts**; the full text is in `chats/`.
- **"Skills used" comes from traces in the transcript**: Claude's Skill tool and `/skill` commands, and any `…/<name>/SKILL.md` that was read. A model following a skill from memory without reading it is not detected; project skills (`.claude/skills`, `.agents/skills`) are outside `skills status` / `sync`. Plugin skills are named differently in each app (Claude says "plugin:name"), so they are not matched up.
- **In English mode the exported Markdown is still Chinese** (its format is pinned by tests, including the markers `[已隐去]`, `[粘贴内容]` and `[附件：…]`; cards, hooks, digests and `transfer` switch them to English), and `references/vendors.md` exists only in Chinese.
- **Windows is untested**: the background job and `--daemon` code follow the documentation only.
- If you also have a script that copies `CLAUDE.md` to the other apps, `rules status` reports the copied block as "edited by hand": use one or the other.

## Testing

```bash
python3 -m unittest discover -s tests -v
```

- Tests use the fake `codex` / `claude` / `agy` in `tests/fake_bin` and a temporary HOME: no real quota, no changes to your config.
- `tests/golden/` holds the Markdown v0.1 exported from the same fake transcripts; it guarantees parser changes keep exports byte-identical (regenerate with `python3 tests/sync_fixtures.py regen` only when you mean to change the export format).
- `tests/test_lang.py` runs the main commands in English mode and checks there is no Chinese in standard output, standard error, prompts sent to the other apps, hook text or digest files.

Code layout: `skills/cross-ai/scripts/cross_ai.py` is the command entry point (ask / review / background jobs / check); `xai_common.py` holds shared helpers (paths, config, zh/en text, secret redaction, file locks, background processes); `xai_transcripts.py` is the single parser for all three apps' local transcripts, and `xai_cards.py` extracts handoff cards from its output; the extension modules `xai_transfer.py`, `xai_quota.py`, `xai_rules.py`, `xai_mcp.py` and `xai_skills.py` are loaded automatically and add their subcommands through `register(sub)`; `sync/ai_sync.py` is sync and hooks.
