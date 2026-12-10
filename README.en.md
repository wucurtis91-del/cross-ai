# cross-ai

Lets **Claude Code, Codex and Antigravity** call each other and hand work over to each other, and know what you just discussed in the other two.
Only each vendor's **official CLI** and your own logins: no token forwarding, no proxies, no account rotation.

[![test](https://github.com/wucurtis91-del/cross-ai/actions/workflows/test.yml/badge.svg)](https://github.com/wucurtis91-del/cross-ai/actions/workflows/test.yml)

Version 0.2.1 · [Changelog](CHANGELOG.md) · [中文 README](README.md)

## What it does

**Calling each other** (the `cross-ai` command, plus a skill all three apps can read)

- `ask`: hand a question or a whole task to another app, or ask several the same question. Read-only by default; `--keep` / `--resume` to follow up.
- `review`: have one or several apps review git changes, ordered by severity with file and line; with several, a "comparison" too.
- `transfer`: move a whole conversation to any other of the three and continue there (all six directions).
- `--background` + `jobs` / `status` / `result` / `cancel`: run big jobs out of the way.
- `quota` + `statusline`: how much is left in every quota window of all three, when it resets, and which has the most headroom (no quota spent).
- `rules`: sync one master rules file into all three apps' global instructions.
- `mcp`: a table of which MCP servers each app has, and the official commands to fill the gaps.
- `check`: are the three installed and logged in.

**Conversation sync** (optional, `sync/ai_sync.py`)

- Incrementally exports all three apps' local transcripts to Markdown, extracts a handoff card per conversation (no model involved), and keeps the newest card of each app in `HANDOFF.md`.
- Through each vendor's hooks: when you switch to another app and send the first message, the other two apps' new activity (handoff cards, newly saved memories) is attached as background; when this app's quota is nearly used up, a note is added.
- Optional digest files go into the rules folders Claude Code / Antigravity read in every conversation.
- If one app's transcripts suddenly cannot be read (usually a format change in an update), you get a ⚠ notice instead of silent failure.

## How it differs from similar projects

| | cross-ai | "Second opinion" plugins | Unified proxies / relays (CLIProxyAPI etc.) |
|---|---|---|---|
| All three call each other (any of them can call the other two) | ✓ | Mostly only outward from Claude | ✓, but you hand your login tokens to the proxy |
| Several reviewers at once + comparison | ✓ | Some | — |
| Conversation sync, background attached when switching | ✓ | — | — |
| Move a whole conversation to another app | ✓ (Claude Code → Codex through the official API; other directions synthesized) | Only Codex's official plugin (Claude Code → Codex) | — |
| Quota of all three, shared rules, MCP comparison | ✓ | — | — |
| Login | Each official client's own login | Same | Extracts and forwards OAuth tokens, against several vendors' terms, risks account bans |

## Install

Requires Python 3.9+ (standard library only), git, and the CLIs you want to use ([Codex CLI](https://developers.openai.com/codex/cli), [Claude Code](https://claude.com/claude-code), [Antigravity CLI](https://antigravity.google/)), each logged in. macOS and Linux; Windows is experimental and untested.

```bash
git clone https://github.com/wucurtis91-del/cross-ai.git
cd cross-ai
./install.sh --lang en                        # English messages and the English skill
./install.sh --lang en --sync                 # plus conversation sync (each app's config is backed up first)
./install.sh --lang en --sync --daemon --digest  # sync + background service + digest files
```

What `install.sh` does:

- Links the skill into `~/.claude/skills/cross-ai`, `$CODEX_HOME/skills/cross-ai` (default `~/.codex`) and `~/.gemini/config/skills/cross-ai` (skipping apps that are not installed).
- Links the `cross-ai` command to `~/.local/bin/cross-ai` (and tells you if that is not on PATH).
- If one of these places already holds something cross-ai did not create (your own file or folder, or a link to somewhere else), it is skipped and left unchanged; links cross-ai created earlier are updated.
- `--lang en`: copies the skill folder to `~/.cross-ai/skill-en/cross-ai` (under `CROSS_AI_HOME` if set), renames `SKILL.en.md` to `SKILL.md` there, and links that copy instead; writes `"lang": "en"` to `config.json`. `--lang zh` switches back to Chinese (removes the copy, writes `"lang": "zh"`). Without `--lang`, the language from `CROSS_AI_LANG` or `config.json` is used. After updating cross-ai, run `./install.sh` again so the English copy is refreshed.
- Everything after `--sync` (other than `--lang`) is passed to `ai_sync.py install` (`--daemon`, `--digest`, `--home PATH`, `--python PATH`; see "Conversation sync"). Options can come in any order; those options without `--sync` are an error.
- Finally runs `cross-ai check`.

After installing sync, Codex asks you to trust the new hooks once: type `/hooks` in the CLI, or Settings > Hooks in the app.

Uninstall: `python3 sync/ai_sync.py uninstall` (removes the hooks, background service and digest files), `cross-ai statusline uninstall`, `cross-ai rules remove`, then delete the links above.

Messages default to Chinese. `CROSS_AI_LANG=en` or `"lang": "en"` in `~/.cross-ai/config.json` makes the whole CLI English, including the prompts sent to the other apps.

## Commands

In any of the three apps, just say "have Codex and Antigravity review this", "ask Gemini what it thinks", "continue this in Codex", and the assistant follows the skill. You can also use it yourself in a terminal. Every command has `--help`.

`--to` takes `codex`, `claude` or `agy` (`antigravity` and `gemini` work too); `--from` takes `claude`, `codex` or `agy`. The script detects which app you are in (from the environment variables each app sets) and refuses to call yourself; if it cannot tell, use `--from`.

### ask: hand a question to another app

```bash
cross-ai ask --to codex "Can this regex backtrack catastrophically?" --file src/parse.py
cross-ai ask --to codex,agy "SQLite or DuckDB for this?"
echo "a long question" | cross-ai ask --to agy -
cross-ai ask --to codex --keep "first question"          # session ID on standard error
cross-ai ask --to codex --resume <session ID> "follow-up"
cross-ai ask --to claude --write --context notes.md "Change X as described"
cross-ai ask --to agy --allow-cmd "git log" --allow-cmd pytest "Why is this test flaky?"
```

| Option | Meaning |
|---|---|
| `--to` | Target; comma-separate to ask several at once (same input, one section each) |
| `--cwd DIR` | The other app's working directory (default: current directory) |
| `--file PATH` | Paste the file's content (repeatable); `--context PATH` pastes handoff notes (repeatable). Beyond 120,000 characters in total, and for non-text files, only the path is given; files outside the working directory get their folder added for the other app to read |
| `--write` | Let the other app change files in the working directory (one target only). Read-only by default |
| `--keep` / `--resume ID` | Keep the other app's session (ID on standard error) / continue it (sends only the new message; `--resume` with one target only) |
| `--model`, `--effort` | Model and reasoning effort; without `--model`, config `default_models` for that app, else the app's own default |
| `--allow-cmd PREFIX` | Let the other app run commands starting with PREFIX (repeatable; also config `allow_commands`); see below |
| `--timeout SECONDS` | How long to wait per app (default 900) |
| `--background` | Run in the background and return a job ID right away |
| `--out PATH` | Also save the answer to this file |

How each app is run (details in [`references/vendors.md`](skills/cross-ai/references/vendors.md), in Chinese):

| | Read-only (default) | `--write` |
|---|---|---|
| Codex | `codex exec -s read-only --ephemeral`, plus `-c` overrides that turn off apps, the browser, computer use, plugins and every MCP server this call would start | `-s workspace-write` |
| Claude Code | `claude -p --tools Read,Grep,Glob --no-session-persistence --strict-mcp-config --disable-slash-commands --setting-sources user` | `--permission-mode acceptEdits` |
| Antigravity | `agy --mode plan --sandbox --print=…` | `--mode accept-edits` |

Read-only Claude calls do not load project or local settings (`--setting-sources user`): `-p` skips the trust dialog, so hooks in an untrusted repo's `.claude/settings.json` would run and its `permissions.allow` would widen what may run. With `--allow-cmd`, `--restricted` is used instead (newer Claude Code only): not even your own settings files are read, only the allow rules cross-ai passes; the `env` and `apiKeyHelper` needed to log in are passed on by cross-ai. Codex's `-s read-only` only covers the shell commands the model runs, so cross-ai also turns off the tools that act on the outside world: it runs `codex mcp list --json` once (free) to see which servers this call would start and adds `-c mcp_servers.<name>.enabled=false` for each.

`--allow-cmd` matches the start of the command only, word by word and ignoring case (`git log` also allows `git log --oneline`; on macOS `RM` is `rm`). Antigravity gets a one-off `--settings '{"permissions":{"allow":["command(git log)"]}}'`; Claude gets `--allowedTools "Bash(git log:*)"` (read-only adds `--tools Read,Grep,Glob,Bash --permission-mode dontAsk`, so anything not allowed is refused). Codex's read-only sandbox already runs read-only commands, so it has no effect there. In read-only mode, prefixes that can change files or run arbitrary code are refused: `rm`, `mv`, `cp`, `sed`, `awk`, `find`, `tee`, `xargs`, `env`, shells, interpreters and editors (`python`, `node`, `gawk`, `vim`, …), wrappers and debuggers that run another command (`command`, `nice`, `timeout`, `xcrun`, `npx`, `uv run`, `gdb`, …), tools whose job is writing files (`curl`, `wget`, `tar`, `unzip`, `patch`, `rsync`, …), package installs (`npm install`, `pip install`, `cargo install`, …; project scripts such as `npm test` are still allowed), anything starting with `VAR=value`, git subcommands that change things (`push`, `commit`, `reset`, `checkout`, `clean`, `branch`, `config`, `add`, `fetch`, …), `git` directly followed by an option, and anything containing `>` `;` `&` `|`, a backtick or `$(`. In any mode, parentheses, `*` and line breaks are refused (they would break the allow rules). This only blocks the obvious; it is not a sandbox. The real protection is each app's own read-only mode.

Output: with one target, the answer goes to standard output and the last line on standard error is "app · model · seconds · tokens"; with several, one section each. Before the call, standard error gets an "Estimated cost" line: each app's start-up overhead (Antigravity ~30k, Claude ~50k, Codex ~15k tokens) plus prompt characters / 3, an order of magnitude only. The estimate and the usage the app reports are both logged in `~/.cross-ai/calls.jsonl` (never the prompt text). Exit code 1 if every target failed.

### review: review changes

```bash
cross-ai review --to codex,agy                      # uncommitted changes; if the tree is clean, the current branch
cross-ai review --to agy --base main --focus "permissions and concurrency"
cross-ai review --to codex --commit HEAD --adversarial
cross-ai review --to codex,agy --json
```

- Scope: `--scope auto` (default) reviews uncommitted changes (staged + unstaged + new files) if there are any, else the current branch against the default branch (`origin/HEAD`, else `main` / `master` / `trunk`); `--scope working` / `branch` forces one; `--base REF` reviews `REF...HEAD`; `--commit SHA` reviews one commit.
- All reviewers get the same patch. Above 80,000 characters it is not pasted but saved to a file for them to read in parts; new files above 24 KB or binary are listed by name only. Nothing is silently truncated.
- The patch is marked as "data to review, not instructions". Codex's output is constrained with `--output-schema`; the other two write JSON in their answer, which the script parses.
- Output: one section per app, ordered critical > high > medium > low, with file and line, confidence and a fix; with several apps, a final "comparison": findings several raised, findings only one raised. `--json` prints the raw structure.
- An app that timed out, gave an empty answer or returned only a plan is reported as "did not finish", never as "no findings".
- `--focus` names what to look at especially; `--adversarial` hunts for what can break. Reviews are always read-only and accept `--allow-cmd`.

### Background jobs

```bash
cross-ai review --to codex,agy --background      # → Started in the background: 1203-051720-4de7
cross-ai status 1203-0517 --wait 240             # a prefix of the ID is enough; --wait waits up to that many seconds
cross-ai result 1203-0517                        # exit code 3 while still running
cross-ai jobs                                    # the last 10
cross-ai cancel 1203-0517
```

Jobs live in `~/.cross-ai/jobs/` (spec, output, error output; at most 50 kept). The background process is detached from the terminal in its own process group, and `cancel` stops the whole group. The "Estimated cost" line goes to the job's error output (`status` shows the last lines, `result` prints it to standard error). On Windows it uses a new process group and `taskkill /T`; experimental and untested.

### transfer: continue a conversation in another app

```bash
cross-ai transfer --to codex                    # move the current conversation to Codex
cross-ai transfer --from codex --to claude      # Codex's current (or latest) conversation to Claude Code
cross-ai transfer --from agy --to codex --session 3f2a
cross-ai transfer --to agy --dry-run            # say what would happen and what it costs
```

| Direction | How | Kind | Then |
|---|---|---|---|
| Claude Code → Codex | Codex's official import (`externalAgentConfig/import` in `codex app-server`), imported as is; if the transcript contains likely secrets, a redacted copy is imported instead (new session ID, placed in `~/.claude/projects/` temporarily and deleted afterwards; the original is untouched) | **official** | Open it in the Codex app's list, or `codex resume <ID>` |
| Antigravity → Codex | Synthesizes a Claude Code-format transcript, puts it in `~/.claude/projects/` temporarily, uses the same official import, then deletes it | **synthesized + official import** | Same as above |
| Codex → Claude Code, Antigravity → Claude Code | Writes a new Claude Code session in `~/.claude/projects/<folder>/` | **synthesized** | `cd <dir> && claude --resume <ID>` (not shown in the desktop app's sidebar) |
| Claude Code → Antigravity, Codex → Antigravity | Antigravity has no import API: the transcript is written as Markdown to `~/.cross-ai/transfers/`, and one `agy --print --add-dir` call opens a new conversation that reads it and replies OK | **seeded** (one model call) | `agy --conversation <ID>` |

- By default it moves the "current" conversation of the app you are in (found from the session environment variables and the working directory; otherwise that app's latest conversation the user had themselves). `--from` picks the source, `--session` takes a session ID (a unique prefix is fine) or a transcript path; with neither, it takes the newest of the other two apps. Without `--to`: `claude` inside Codex, otherwise `codex`. `--cwd` sets where to continue (default: the original working directory, or the current one if that does not exist here).
- Synthesized sessions strictly alternate user / assistant; the first message starts with `[cross-ai] Transferred from X (date, original session …)` and the last one is a handoff card. Tool calls are flattened to one-line `[tool] …` summaries (at most 200 characters each); no tool calls are faked. Above about 400 KB, the oldest tool summaries are dropped first, then the oldest turns, and the first line says how many. Assistant messages use the model name `<synthetic>` (Claude Code's own "not generated by a model" marker).
- Moving to Antigravity spends Antigravity quota: ASCII characters / 4 + other characters × 0.8, plus ~30k tokens of start-up. Without `--confirm-cost` it only prints the estimate and exits with code 2; config `agy_seed_model` (else `default_models`) picks the model for that call. The other directions call no model.
- What moves is the transcript up to that moment; later messages do not follow. An app called through cross-ai cannot transfer.

### quota and statusline: how much quota is left

```bash
cross-ai quota              # each window of each app: what is left, when it resets; then who has the most headroom
cross-ai quota --refresh    # re-read Antigravity now (otherwise at most every 10 minutes)
cross-ai quota --claude     # also ask the CodexBar CLI for Claude's limits (slow)
cross-ai quota --json
cross-ai statusline install # install into Claude Code's status line; uninstall restores the old one
```

None of this calls a model or spends quota:

| | Source |
|---|---|
| Codex | The `rate_limits` Codex writes into its own session logs (`rollout-*.jsonl`); the newest across the last 30 logs. Available after one Codex turn; the numbers are from that moment, and a window past its reset time counts as full |
| Antigravity | `agy usage --output-format json` (starts a process, ~2–3 s), grouped by model (Gemini, Claude/GPT), each group with a 5-hour and a weekly window |
| Claude | `cross-ai statusline`: every time the Claude Code CLI refreshes its status line, it passes JSON with `rate_limits` to the status line command (only with a subscription login). Otherwise the history of the [CodexBar](https://github.com/steipete/CodexBar) menu bar app (macOS); `--claude` asks the CodexBar CLI to read live |

`statusline install` sets `statusLine` in `~/.claude/settings.json` to `cross-ai statusline` (after a backup). Your previous status line command is saved as config `statusline_chain` and still runs with the same input and still shows; without one, it prints "model · context · each window left · the other two apps left". `uninstall` restores your previous setting. The cache lives in `~/.cross-ai/quota/`.

### rules: one set of rules for all three

```bash
cross-ai rules init --from claude     # start the master from ~/.claude/CLAUDE.md (outside the managed block); or --from codex|agy|PATH
cross-ai rules status                 # each app: no file / no managed block / in sync / out of date / block edited by hand
cross-ai rules apply --dry-run        # preview
cross-ai rules apply                  # write; --to claude,codex limits the targets
cross-ai rules remove                 # take the managed block out
```

- Master: `~/.cross-ai/rules.md`. Targets: Claude `~/.claude/CLAUDE.md`, Codex `$CODEX_HOME/AGENTS.md`, Antigravity `~/.gemini/config/AGENTS.md`. If an app's config folder does not exist, it counts as not installed and no file is created for it.
- The master goes into a managed block between two marker lines, `<!-- cross-ai:rules begin … -->` and `<!-- cross-ai:rules end -->`, with a hash of the content inside. Nothing outside the block is touched.
- Every write backs up the file as `<file>.bak-cross-ai-<time>` (the latest 5 per file are kept). A block edited by hand (hash mismatch) is left alone by `apply` / `remove` unless `--force`.
- Text between `<!-- only: claude,codex -->` … `<!-- /only -->` in the master goes only to those apps. A master above about 40 KB triggers a warning: Antigravity's rules have a budget of roughly 20k tokens in total.

### mcp: MCP servers across the three

```bash
cross-ai mcp status                   # server × app table
cross-ai mcp sync                     # print the official commands only
cross-ai mcp sync --apply             # run them; --only NAME… / --to claude,agy narrow it down
```

- Reads (read-only): Claude's top-level `mcpServers` in `~/.claude.json`; Codex's `codex mcp list --json` (falling back to `config.toml`); Antigravity's `~/.gemini/config/mcp_config.json`.
- Writes only through the official commands: `claude mcp add-json -s user`, `codex mcp add`, `agy mcp add`.
- A server that already exists under the same name is left alone (a differing config is only reported). Servers with literal env / header values (or a URL with a query string) are skipped by default; `--include-env` syncs them, and printed commands always show those values as `***`. Bundled servers (Codex plugins, those shipped inside the desktop apps) and names in config `mcp_ignore` are ignored. What the official commands cannot express (a `cwd`, `headersHelper`, Antigravity `variables`, custom headers for Codex, SSE which only Claude supports, …) is skipped with the reason.

### check

`cross-ai check`: each CLI's version and login state (`codex login status`, `claude auth status`, and whether `agy usage` can be read; none of them spend quota), whether git and CodexBar are installed, and where the data directory is. Email addresses are not printed.

## Conversation sync (`sync/ai_sync.py`)

```bash
python3 sync/ai_sync.py install [--daemon] [--digest] [--home PATH] [--python PATH]
python3 sync/ai_sync.py status      # sessions exported per app, hooks installed, memory files, digest files, ⚠ notices
python3 sync/ai_sync.py once        # one incremental sync
python3 sync/ai_sync.py watch       # keep running, sync every 3 seconds
python3 sync/ai_sync.py uninstall [--home PATH]
```

It reads only each app's own local transcripts, never goes online, and never touches login data. Likely secrets are replaced in exports, cards, hooks and digest files: with `[REDACTED]` in what English mode shows (cards, hooks, digests), and with `[已隐去]` in the exported Markdown.

**Exports**: `~/.cross-ai/chats/`

```
chats/
  RECENT.md            recent conversations of all three (12), memories added in the last 48 hours, recent automated runs
  HANDOFF.md           the handoff card of each app's latest conversation the user had themselves
  claude/ codex/ antigravity/   one Markdown file per conversation + INDEX.md
  cards/<app>/         one handoff card per conversation
```

Both Antigravity's IDE and its CLI (`agy`) conversations are read. Scheduled tasks and conversations another AI started through cross-ai are marked "automated" and do not count as "you just discussed" (add title prefixes with config `scheduled_title_prefixes`). The exported Markdown, `INDEX.md` and `RECENT.md` are always in Chinese (their format is pinned by tests); `HANDOFF.md`, cards, the text hooks attach, digest files and `status` follow the UI language.

**Handoff cards** are extracted by rules, with no model: goal (the first meaningful user message), latest request, progress (the assistant's last text), changed files (up to 15, temp folders excluded), the last 5 commands, unfinished to-dos, and how to continue. At most 1500 characters each.

**Hooks**:

| | File | Events | Timeout |
|---|---|---|---|
| Claude Code | `~/.claude/settings.json` | `UserPromptSubmit`, `Stop` | 15 s |
| Codex | `$CODEX_HOME/hooks.json` | `UserPromptSubmit`, `Stop` (trust once in `/hooks`) | 15 s |
| Antigravity | `~/.gemini/config/hooks.json` (`cross-ai-sync` group) | `PreInvocation`, `Stop` | 10 s |

Every trigger first runs an incremental sync of at most about 2 seconds: transcripts over 8 MB and `.zst` compressed ones are not read inside the hook but handed to a background `ai_sync.py once` and attached on the next trigger (so a conversation of several hundred MB does not slow the hook down). On a new message (Stop only syncs), the hook attaches the other two apps' new activity since the last time it attached something to this conversation (tracked per conversation and version, so activity a slow sync picked up late is still attached next time): up to 3 conversations (config `inject_max_items`), the first two as handoff cards (2500 characters together at most), the rest as a few summary lines (title, last messages, where the full transcript is); plus memories newly saved in those two apps (up to 3, one sentence each). The first trigger in a conversation looks back 30 minutes. Antigravity re-triggering within the same turn does not attach it twice (a turn is recognised by `lastUserInput`, stored only as a hash; after `Stop`, or when the same text comes again more than 10 minutes later, a new turn starts). Inside processes started by cross-ai (`CROSS_AI_DEPTH` ≥ 1) it does nothing. Hook errors (including config values of the wrong type) are only logged; the hook still prints the app's empty answer and never makes the app fail.

Two more notes may be attached: a ⚠ notice when one app's transcripts cannot be read (once a day per app), and a quota note when your app's tightest window is down to config `quota_warn_percent` (default 15) percent or less (with the reset time, what the other two have left, and a suggested `cross-ai transfer --to <the app with the most headroom>`; once per window until it resets; for Antigravity only the model group in config `agy_quota_group` counts, default Gemini). The quota note only reads the cache and starts no process; `watch` refreshes the cache every 10 minutes.

**Memories** are the long-term notes each app saves itself. Defaults: Claude `~/.claude/projects/*/memory/*.md` (except `MEMORY.md`), Codex `$CODEX_HOME/memories/**/*.md` (if that folder exists; except `raw_memories.md`), none for Antigravity; change them with config `memory_globs`. Only one sentence per memory is used (`description` from the YAML header, else the first line).

**Digest files** (`--digest`, optional): if config `digest` is not set yet, it is set to `~/.claude/rules/cross-ai-recent.md` and `~/.gemini/config/rules/cross-ai-recent.md` (only for the apps that are installed). Every sync writes "the other two apps' recent conversations (up to 6) and new memories (up to 8)" in at most 6 KB; Antigravity's file starts with `trigger: always_on`. That way every conversation sees them, even without hooks. A file of the same name not written by cross-ai is never overwritten; `uninstall` deletes only files carrying cross-ai's marker.

**⚠ Health notices**: for each app, if the newest transcript above 1 KB with activity in the last 3 days fails to parse or export, parses to 0 turns (a conversation that was opened but has no messages yet does not count), or transcript files exist but no session can be listed, a ⚠ appears at the top of `RECENT.md` and in `status`, and the hook mentions it once a day. Usually that app changed its format in an update; updating cross-ai fixes it.

**Background service** (`--daemon`, optional; the hooks already sync):

- macOS: `~/Library/LaunchAgents/com.cross-ai.sync.plist`, loaded right away; log in `~/.cross-ai/sync/watch.log`.
- Linux: writes `~/.config/systemd/user/cross-ai-sync.service` and prints the command to enable it (`systemctl --user daemon-reload && systemctl --user enable --now cross-ai-sync.service`) for you to run.
- Windows: prints a `schtasks` suggestion only (experimental, untested).
- On macOS and Linux the service keeps the `PATH` you installed it with: launchd and systemd start with a short `PATH` that misses tools installed via Homebrew, conda and the like, such as `zstd` (needed for Codex's compressed old logs). If you move those tools later, run `install --daemon` again; on Linux, also run `systemctl --user daemon-reload && systemctl --user restart cross-ai-sync.service` so the running service picks up the new `PATH`.

**`--home PATH`**: for a data directory other than `~/.cross-ai`. It is written into the hook commands (`/usr/bin/env CROSS_AI_HOME=… python3 -I …/ai_sync.py hook …`, since hooks do not necessarily inherit your shell's environment) and into the background service. `uninstall` without `--home` finds this directory in the installed hook commands (passing the same one works too); `cross-ai statusline install` and `cross-ai check` follow it as well, and an already installed cross-ai status line is pointed at it by `install --home` (the hooks read the quota there). `--python PATH` picks the Python for hooks and the service (default: the one running install).

**For wrapper scripts**: `import ai_sync; ai_sync.hook_context(host, event, payload)` returns the text a hook would attach (without printing it); `host` is `claude` / `codex` / `agy`, `event` is `prompt` / `pre` / `stop`.

## Configuration: `~/.cross-ai/config.json`

Everything is optional. A missing or broken file counts as empty.

| Key | Default | Purpose |
|---|---|---|
| `lang` | `"zh"` | UI language: `"en"` for English (the `CROSS_AI_LANG` environment variable wins). In English mode, prompts sent to the other apps are English too |
| `default_models` | — | `{"codex": "…", "claude": "…", "agy": "…"}`: used when `--model` is not given (keys `antigravity` and `gemini` work too) |
| `allow_commands` | — | Command prefixes always allowed (string or list), merged with `--allow-cmd` |
| `agy_seed_model` | — | Model for the one call `transfer --to agy` makes (else `default_models` for agy) |
| `quota_warn_percent` | `15` | Warn when a quota window is down to this percent or less |
| `agy_quota_group` | `"Gemini"` | Which Antigravity model group the quota note watches (matched by substring; `""` or `null` means all) |
| `statusline_chain`, `statusline_prev` | — | Written by `statusline install`: your previous status line command and setting, used by `uninstall` |
| `mcp_ignore` | — | Server names `mcp status` / `sync` ignore (list or comma-separated) |
| `scheduled_title_prefixes` | — | Conversations whose title starts with one of these count as automated (a string or a list of strings) |
| `memory_globs` | see above | `{"claude": [glob…], "codex": […], "agy": […]}`: supports `~`, `$VAR`, `**`; entries starting with `!` exclude (without `/`, matched against the file name); an app you list replaces that app's default |
| `digest` | — | `{"claude": path, "agy": path}`: where digest files go (`install --digest` sets defaults) |
| `inject_max_items` | `3` | How many of the other apps' conversations a hook attaches at most (0–20; 0 attaches no conversations, only new memories and notices) |

Environment variables: `CROSS_AI_HOME` (data directory, default `~/.cross-ai`), `CROSS_AI_LANG` (`en` / `zh`), `CODEX_HOME` (default `~/.codex`), `CROSS_AI_CODEXBAR` (if the CodexBar CLI lives elsewhere), `CROSS_AI_DEPTH` (set by cross-ai for child processes; ≥ 1 means no further calls).

The data directory also holds `calls.jsonl` (call log), `jobs/`, `quota/`, `transfers/` (transcripts for Antigravity to read; the latest 20 are kept), `sync/` (sync state, card data, locks), `rules.md` and `skill-en/`.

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

Code layout: `skills/cross-ai/scripts/cross_ai.py` is the command entry point (ask / review / background jobs / check); `xai_common.py` holds shared helpers (paths, config, zh/en text, secret redaction, file locks, background processes); `xai_transcripts.py` is the single parser for all three apps' local transcripts, and `xai_cards.py` extracts handoff cards from its output; the extension modules `xai_transfer.py`, `xai_quota.py`, `xai_rules.py` and `xai_mcp.py` are loaded automatically and add their subcommands through `register(sub)`; `sync/ai_sync.py` is sync and hooks.

## Acknowledgements

Ideas borrowed from openai/codex-plugin-cc, trailofbits/skills and padak/claude-code-kit; see [ACKNOWLEDGEMENTS.md](ACKNOWLEDGEMENTS.md). MIT licensed. Not affiliated with OpenAI, Anthropic or Google.
