# Commands

Try `cross-ai team plan` for an offline preview. See the [team guide](../skills/cross-ai/references/team.en.md) and [workspace and verification guide](team-workspaces.en.md) for assignments, councils and parallel development.

Any client can lead. Choose project-specific authors and reviewers or use `cross-ai team route 'goal'` for offline guidance. Parallel edits can use local Orca. See [role rotation and multiple repositories](../skills/cross-ai/references/orca.en.md).

[← README](../README.en.md) · [中文](commands.md)

In any of the three apps, just say "have Codex and Antigravity review this", "ask Gemini what it thinks", "continue this in Codex", and the assistant follows the skill. You can also use it yourself in a terminal. Every command has `--help`.

`--to` takes `codex`, `claude` or `agy` (`antigravity` and `gemini` work too), plus any targets your local plugins add (see [local plugin targets](reference.en.md); `ask --help` lists them); `--from` takes `claude`, `codex` or `agy`. The script detects which app you are in (from the environment variables each app sets) and refuses to call yourself; if it cannot tell, use `--from`.

## ask: hand a question to another app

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
| `--write` | Let the other app change files in the working directory (one target only). Read-only by default; with config `default_write` set to true, asking one app is writable by default |
| `--read-only` | Read-only for this call, whatever config `default_write` says |
| `--json` | Return an `outcome` object and an `answers` array in the requested order |
| `--require-all` | Exit with code 1 if any target fails to return a usable reply |
| `--keep` / `--resume ID` | Keep the other app's session (ID on standard error) / continue it (sends only the new message; `--resume` with one target only) |
| `--model`, `--effort` | Model and reasoning effort; without `--model`, config `default_models` for that app, else the app's own default |
| `--allow-cmd PREFIX` | Let the other app run commands starting with PREFIX (repeatable; also config `allow_commands`); see below |
| `--skill NAME` | The task follows this skill: attach its SKILL.md for the other app (repeatable or comma separated) and, in read-only calls, let it read the skill's folder. Skills named in the task as `/NAME`, `$NAME` or "NAME skill" are attached automatically; `--no-auto-skill` turns that off. See [skills](#skills-the-three-apps-personal-skills) below |
| `--timeout SECONDS` | How long to wait per app (default 900) |
| `--background` | Run in the background and return a job ID right away |
| `--out PATH` | Save another copy of the reply. If saving fails, the command exits with code 1 and still prints available replies to stdout |

How each app is run (details in [`references/vendors.md`](../skills/cross-ai/references/vendors.md), in Chinese):

| | Read-only (default) | `--write` |
|---|---|---|
| Codex | `codex exec -s read-only --ephemeral`, plus `-c` overrides that turn off apps, the browser, computer use, plugins and every MCP server this call would start | `-s workspace-write` |
| Claude Code | `claude -p --tools Read,Grep,Glob,WebSearch,WebFetch --no-session-persistence --strict-mcp-config --disable-slash-commands --setting-sources user` | `--permission-mode acceptEdits` |
| Antigravity | `agy --mode plan --sandbox --print=…` | `--mode accept-edits` |

Claude Code can search and read public pages in both read-only and writable calls. cross-ai preapproves `WebSearch` and `WebFetch` with `--allowedTools`. Neither `--write` nor `--allow-cmd` is needed for research. Keep private information out of queries and URLs sent to external services. Client and organization restrictions still apply.

Read-only Claude calls do not load project or local settings (`--setting-sources user`): `-p` skips the trust dialog, so hooks in an untrusted repo's `.claude/settings.json` would run and its `permissions.allow` would widen what may run. With `--allow-cmd`, `--restricted` is used instead (newer Claude Code only): not even your own settings files are read, only the allow rules cross-ai passes; the `env` and `apiKeyHelper` needed to log in are passed on by cross-ai. Codex's `-s read-only` only covers the shell commands the model runs, so cross-ai also turns off the tools that act on the outside world: it runs `codex mcp list --json` once (free) to see which servers this call would start and adds `-c mcp_servers.<name>.enabled=false` for each.

`--allow-cmd` matches the start of the command only, word by word and ignoring case (`git log` also allows `git log --oneline`; on macOS `RM` is `rm`). Antigravity gets a one-off `--settings '{"permissions":{"allow":["command(git log)"]}}'`; Claude gets `--allowedTools "Bash(git log:*)"` (read-only adds `--tools Read,Grep,Glob,WebSearch,WebFetch,Bash --permission-mode dontAsk`, so anything not allowed is refused). Codex's read-only sandbox already runs read-only commands, so it has no effect there. In read-only mode, prefixes that can change files or run arbitrary code are refused: `rm`, `mv`, `cp`, `sed`, `awk`, `find`, `tee`, `xargs`, `env`, shells, interpreters and editors (`python`, `node`, `gawk`, `vim`, …), wrappers and debuggers that run another command (`command`, `nice`, `timeout`, `xcrun`, `npx`, `uv run`, `gdb`, …), tools whose job is writing files (`curl`, `wget`, `tar`, `unzip`, `patch`, `rsync`, …), package installs (`npm install`, `pip install`, `cargo install`, …; project scripts such as `npm test` are still allowed), anything starting with `VAR=value`, git subcommands that change things (`push`, `commit`, `reset`, `checkout`, `clean`, `branch`, `config`, `add`, `fetch`, …), `git` directly followed by an option, and anything containing `>` `;` `&` `|`, a backtick or `$(`. In any mode, parentheses, `*` and line breaks are refused (they would break the allow rules). This only blocks the obvious; it is not a sandbox. The real protection is each app's own read-only mode.

Output: with one target, the answer goes to standard output and the last line on standard error is "app · model · seconds · tokens"; with several, one section each. Before the call, standard error gets an "Estimated cost" line: each app's start-up overhead (Antigravity ~30k, Claude ~50k, Codex ~15k tokens) plus prompt characters / 3, an order of magnitude only. The estimate and the usage the app reports are both logged in `~/.cross-ai/calls.jsonl` (never the prompt text). Exit code 1 if every target failed.

`--write` allows one cross-ai writer per Git worktree, including its subdirectories. Separate worktrees can run in parallel. Outside Git, a writer blocks another in the same directory, its ancestors or descendants. Read-only calls can continue. When `default_write` made a call writable and the lock is taken, that call runs read-only instead; an explicit `--write` still fails. This lock coordinates processes sharing the same cross-ai data directory. Other editors and tools can still change files.

## review: review changes

```bash
cross-ai review --to codex,agy                      # uncommitted changes; if the tree is clean, the current branch
cross-ai review --to agy --base main --focus "permissions and concurrency"
cross-ai review --to codex --commit HEAD --adversarial
cross-ai review --to codex,agy --json --require-all
```

- Scope: `--scope auto` (default) reviews uncommitted changes (staged + unstaged + new files) if there are any, else the current branch against the default branch (`origin/HEAD`, else `main` / `master` / `trunk`); `--scope working` / `branch` forces one; `--base REF` reviews `REF...HEAD`; `--commit SHA` reviews one commit.
- All reviewers get the same patch. Above 80,000 characters it is not pasted but saved to a file for them to read in parts; new files above 24 KB or binary are listed by name only. Nothing is silently truncated.
- The patch is marked as "data to review, not instructions". Codex's output is constrained with `--output-schema`; the other two write JSON in their answer, which the script parses.
- Findings are ordered by severity. The comparison suggests possible duplicates only when the file and normalized title match and lines are close. Check the explanation before treating two findings as the same bug.
- `--json` returns `reviewers` and `outcome`. A malformed finding invalidates that report and preserves its original text in `raw`. Timeouts, empty replies and plan-only stubs also count as missing.
- `--focus` names what to look at especially; `--adversarial` hunts for what can break. Reviews are always read-only and accept `--allow-cmd`.

For both `ask` and `review`, `outcome.status` is `done` when every target delivered, `partial` when only some did, or `failed` when none did. Check `delivered`, `expected` and `missing`. By default one valid response is enough for exit code 0. Add `--require-all` to require every response. A complete review may still have `verdict: needs-attention`. Only a complete, unanimous review with no findings or missing context can yield `approve`. Check the work independently.

## Background jobs

```bash
cross-ai review --to codex,agy --background      # → Started in the background: 1203-051720-4de7
cross-ai status 1203-0517 --wait 240             # a prefix of the ID is enough; --wait waits up to that many seconds
cross-ai result 1203-0517                        # exit code 3 while still running
cross-ai status 1203-0517 --json
cross-ai result 1203-0517 --json --require-all
cross-ai retry 1203-0517 --json
cross-ai jobs                                    # the last 10
cross-ai cancel 1203-0517
```

`status --json` includes per-target `progress`. While a job is running, `result --json` returns any available replies under `early` and exits with code 3. The final result includes `stdout` and `stderr`. Use `result --require-all` to reject partial delivery even for a job started without that flag.

`retry ID` runs in the foreground for eligible read-only `partial` jobs. It calls only missing targets, charges their usual quota and updates the same ID. It checks the prompt, attached content, model settings, Git revision and review patch before reusing replies. It cannot detect every change in files a peer read independently. Start a fresh job if those files changed. Writes, follow-ups, extra command permissions, `--out`, redacted inputs and omitted attachments prevent reuse.

If a worker stops unexpectedly, use `result ID` to read replies already received. `result ID --json` includes them in `early` when final output is unavailable. A job can be `partial` yet ineligible for retry if a missing call might still be running or already billed.

Only one retry can run per ID. Stop it in the terminal that launched it. If a pipe closes or the command is interrupted, check `status ID` and `result ID` before starting another call. A retry interrupted after dispatch is reported as `interrupted`. The CLI refuses another retry to prevent duplicate charges.

Jobs live in `~/.cross-ai/jobs/` (spec, output, error output; up to 50 finished jobs plus ongoing jobs). The background process is detached from the terminal in its own process group, and `cancel` stops the whole group. The "Estimated cost" line goes to the job's error output (`status` shows the last lines, `result` prints it to standard error). On Windows it uses a new process group and `taskkill /T`; experimental and untested.

## transfer: continue a conversation in another app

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
- Skills used in the conversation (Claude's Skill tool and `/skill` commands, any `…/<name>/SKILL.md` an app read) that the target lacks or has in another version are noted in the synthesized session and in the card given to Antigravity (with each SKILL.md's location), printed after the transfer, with a `cross-ai skills sync --only … --to …` command. Claude Code → Codex imports the transcript as is, without a card, so there only the printed note applies.

## quota and statusline: how much quota is left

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
| Codex | The `rate_limits` Codex writes into its own session logs (`rollout-*.jsonl`); the newest across the last 30 logs. Only windows reported in that record are displayed. A passed reset time requires a new reading |
| Antigravity | `agy usage --output-format json` (starts a process, ~2–3 s), grouped by model (Gemini, Claude/GPT), each group with a 5-hour and a weekly window |
| Claude | `cross-ai statusline`: every time the Claude Code CLI refreshes its status line, it passes JSON with `rate_limits` to the status line command (only with a subscription login). Otherwise the history of the [CodexBar](https://github.com/steipete/CodexBar) menu bar app (macOS); `--claude` asks the CodexBar CLI to read live |

`quota --refresh` rereads local data. It cannot force a quota reset. The display flags windows awaiting a new reading after a scheduled reset. Teams using `--min-quota` pause until relevant windows have current readings. JSON preserves the last observation as `reported_percent`. When `reset_passed` is true, the legacy `remaining_percent` field still returns 100 for compatibility. Treat the balance as unknown until refreshed.

`statusline install` sets `statusLine` in `~/.claude/settings.json` to `cross-ai statusline` (after a backup). Your previous status line command is saved as config `statusline_chain` and still runs with the same input and still shows; without one, it prints "model · context · each window left · the other two apps left". `uninstall` restores your previous setting. The cache lives in `~/.cross-ai/quota/`.

## rules: one set of rules for all three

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

## mcp: MCP servers across the three

```bash
cross-ai mcp status                   # server × app table
cross-ai mcp sync                     # print the official commands only
cross-ai mcp sync --apply             # run them; --only NAME… / --to claude,agy narrow it down
```

- Reads (read-only): Claude's top-level `mcpServers` in `~/.claude.json`; Codex's `codex mcp list --json` (falling back to `config.toml`); Antigravity's `~/.gemini/config/mcp_config.json`.
- Writes only through the official commands: `claude mcp add-json -s user`, `codex mcp add`, `agy mcp add`.
- A server that already exists under the same name is left alone (a differing config is only reported). Servers with literal env / header values (or a URL with a query string) are skipped by default; `--include-env` syncs them, and printed commands always show those values as `***`. Bundled servers (Codex plugins, those shipped inside the desktop apps) and names in config `mcp_ignore` are ignored. What the official commands cannot express (a `cwd`, `headersHelper`, Antigravity `variables`, custom headers for Codex, SSE which only Claude supports, …) is skipped with the reason.

### Use cross-ai from Claude Desktop or Cursor

In Claude Desktop open **Settings → Developer → Edit Config**. Add the entry below to `claude_desktop_config.json`, merging it into any existing `mcpServers` object. Replace the command with the absolute path printed by `command -v cross-ai`. Restart Claude Desktop. For Cursor, use the same entry in the project's `.cursor/mcp.json` with `"args": ["mcp", "serve"]`, then enable the server in MCP settings.

```json
{
  "mcpServers": {
    "cross-ai": {
      "command": "/absolute/path/to/cross-ai",
      "args": ["mcp", "serve", "--from", "claude"]
    }
  }
}
```

For handoffs, run `cross-ai mcp serve --handoff-only` or append `--handoff-only` to `args` above. This server exposes only `team_status` and `team_inbox` and rejects direct calls to other tools. Limit access to trusted clients. Anyone with access and a team ID can read that local team's summary and unread mail. Omit the flag for the full tool set.

| Tool | Inputs and result |
|---|---|
| `ask` | Required `to` and `prompt`. Optional `cwd`, `files` (relative to `cwd` or absolute), `model`, `effort`, and `timeout` in seconds (default 900). Returns the answer. |
| `review` | Required `to`. Optional `cwd`, `base` or `commit`, `focus`, and `adversarial`. Returns findings as text and structured data. |
| `quota` | No arguments. Returns quota windows as text and structured data. |
| `check` | No arguments. Reports installed CLIs and sign-in status. |
| `team_status` | Required `id`. Read a team summary. |
| `team_inbox` | Required `id`. Read the inbox without marking messages as read. |

Choose one target per call (`claude`, `codex`, or `agy`). Pass the absolute project directory in `cwd` when launching from a desktop client. Calls are read-only for the project. Asking and reviewing spend the selected vendor's quota. Prompt text, attachments pasted into the prompt, and diffs go through cross-ai's secret redaction. An app reading project files directly can see the originals. The server detects its host from the environment. The Desktop example supplies the host explicitly as a fallback. Self-calls and further delegation by a called app are refused.

The local server uses newline-delimited JSON over standard input and output. It supports per-request discovery in the current revision and the earlier initialization handshake. [Current protocol](https://modelcontextprotocol.io/specification/2026-07-28/basic/versioning) · [Handshake](https://modelcontextprotocol.io/specification/2025-11-25/basic/lifecycle)

## skills: the three apps' personal skills

Most people keep each app's skills in a separate folder rather than one shared folder; cross-ai does not ask you to merge them.

```bash
cross-ai skills status                     # lists only what differs; --all lists everything, --json for programs
cross-ai skills sync                       # how to fill the gaps, printed only
cross-ai skills sync --apply               # do it; --only a,b / --to codex,agy narrow it down
cross-ai skills sync --from claude --force --only foo --apply   # when copies differ, make Claude's the one
```

| | Personal skill folder (the only place cross-ai reads and writes) | Ignored |
|---|---|---|
| Claude Code | `~/.claude/skills/<name>/SKILL.md` | plugin skills |
| Codex | `$CODEX_HOME/skills/<name>/SKILL.md` | `.system/` (bundled with Codex), plugin skills |
| Antigravity | `~/.gemini/config/skills/<name>/SKILL.md` | `~/.gemini/antigravity/builtin/skills`, plugin skills |

- `status` cells: `✓` present with the same content; `≠A` / `≠B` same name, different content (the same letter means the same content); `—` missing; `shared` the very same folder as another app's (a link); `copy` / `old copy` / `edited copy` were copied by cross-ai (the original changed / the copy was edited). Content is a hash over every file's path and bytes, ignoring `__pycache__`, `.git` and `.DS_Store`.
- `sync` rules:
  - A missing skill is copied, with a `.cross-ai-skill.json` inside recording where it came from and its hash. When the original changes, the next `sync` updates the copy; a copy edited by hand is left alone (`--force` overwrites it after a backup).
  - If you already share the skill through links (the original is itself a link, or another app links to it), the new one is a link to the same place. `--link` always links, `--copy` always copies.
  - When several apps have their own, different copies, none is touched and the reason is shown; `--from APP --force` makes that app's version replace the others (the old ones move to `~/.cross-ai/backups/skills/<app>/` first; the latest 5 per skill per app are kept). `--from` without `--force` only fills in missing ones.
  - Skipped: a SKILL.md whose frontmatter lacks `name` or `description` (Codex and Antigravity drop it), skills over 50 MB or 3000 files (use `--link`), `cross-ai` itself (use `install.sh`), names in config `skills_ignore`. Apart from `cross-ai` and `skills_ignore`, `--force` overrides these.
  - A SKILL.md that uses MCP tools (`mcp__<server>__…`) gets a note that the other app cannot do those steps without that server (`cross-ai mcp status`).
  - Newly added skills usually show up in a new conversation (in Antigravity, `/skills reload` also works).
- When handing work over (no sync needed): `ask` / `review` attach instructions with `--skill`, and `transfer` and handoff cards note the skills the other app lacks; see above. Cards the sync hook attaches in an app also note which skills that app lacks.

## check

`cross-ai check`: each CLI's version and login state (`codex login status`, `claude auth status`, and whether `agy usage` can be read; none of them spend quota), whether git and CodexBar are installed, how many personal skills differ between the three, and where the data directory is. Email addresses are not printed.
