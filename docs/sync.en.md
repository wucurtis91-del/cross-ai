# Conversation sync (`sync/ai_sync.py`)

[← README](../README.en.md) · [中文](sync.md)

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

When the hook provides a working directory or workspace URI, conversations in that directory come first, then others in the same Git worktree. Recent activity from other projects can fill the remaining slots. Only attached conversations and memories are marked as seen. Entries beyond the limit remain eligible for the next message.

Every trigger first runs an incremental sync of at most about 2 seconds: transcripts over 8 MB and `.zst` compressed ones are not read inside the hook but handed to a background `ai_sync.py once` and attached on the next trigger (so a conversation of several hundred MB does not slow the hook down). On a new message (Stop only syncs), the hook attaches the other two apps' new activity since the last time it attached something to this conversation (tracked per conversation and version, so activity a slow sync picked up late is still attached next time): up to 3 conversations (config `inject_max_items`), the first two as handoff cards (2500 characters together at most), the rest as a few summary lines (title, last messages, where the full transcript is); plus memories newly saved in those two apps (up to 3, one sentence each). The first trigger in a conversation looks back 30 minutes. Antigravity re-triggering within the same turn does not attach it twice (a turn is recognised by `lastUserInput`, stored only as a hash; after `Stop`, or when the same text comes again more than 10 minutes later, a new turn starts). Inside processes started by cross-ai (`CROSS_AI_DEPTH` ≥ 1) it does nothing. Hook errors (including config values of the wrong type) are only logged; the hook still prints the app's empty answer and never makes the app fail.

Two more notes may be attached: a ⚠ notice when one app's transcripts cannot be read (once a day per app), and a quota note when your app's tightest window is down to config `quota_warn_percent` (default 15) percent or less (with the reset time, what the other two have left, and a suggested `cross-ai transfer --to <the app with the most headroom>`; once per window until it resets; for Antigravity only the model group in config `agy_quota_group` counts, default Gemini). The quota note only reads the cache and starts no process; `watch` refreshes the cache every 10 minutes.

**Memories** are the long-term notes each app saves itself. Defaults: Claude `~/.claude/projects/*/memory/*.md` (except `MEMORY.md`), Codex `$CODEX_HOME/memories/**/*.md` (if that folder exists; except `raw_memories.md`), none for Antigravity; change them with config `memory_globs`. Only one sentence per memory is used (`description` from the YAML header, else the first line).

### One-way memory mirror

After switching apps, open `memory-mirror/INDEX.md` in the shared data directory to read the full notes. The mirror is off by default. Select sources in `$CROSS_AI_HOME/config.json` to enable it. This example mirrors Codex notes and Claude projects whose directory names start with `-work-` and do not contain `-private`.

```json
{
  "memory_mirror": {
    "sources": ["claude", "codex"],
    "claude_include": ["-work-*"],
    "claude_exclude": ["*-private*"],
    "destination": "memory-mirror"
  }
}
```

```bash
cross-ai sync memory --dry-run   # preview additions, updates, removals and skips, with reasons
cross-ai sync memory             # apply and verify existing copies
cross-ai sync status             # sources, destination and last indexed/skipped counts
```

- Choose `claude`, `codex`, or `agy` (also `antigravity`). Each uses its existing `memory_globs` and exclusions. Configure a memory glob for Antigravity first. Remove `memory_mirror` or empty `sources` to stop syncing and keep the existing mirror.
- Both Claude filters are optional. Case-sensitive globs match the project directory name above `memory`, with exclusions taking precedence. For a custom layout without a `memory` directory, the note's containing directory is the project. The destination defaults to `memory-mirror/` under the data directory. Relative destinations use that same base. Absolute paths also work.
- The index groups links by app and Claude project. Each link shows the note's `description` or first body line. Projects with the same name in different locations get separate folders and headings. Notes are copied byte for byte. If the existing secret detector flags the path or any part of the file, the whole note is skipped and the report gives the reason.
- Edit notes in the source app. When a source disappears, leaves the selection, or starts matching the secret detector, its clean managed copy is removed. A hand-edited copy stays on disk, is reported as skipped, and drops out of the index. Move it aside and run `cross-ai sync memory` to resume mirroring that note. Unmanaged files are preserved, including files with a matching name.
- Incremental sync checks selected source paths, modification times and sizes. Hooks hand changes to a background `once` run. The manual command checks the contents again. Copies, the index and `manifest.json` use atomic writes so another run can finish an interrupted update. The manifest records local source paths and SHA-256 hashes of sources and copies. Choose a separate destination if it already has its own `INDEX.md` or `manifest.json`.

**Digest files** (`--digest`, optional): if config `digest` is not set yet, it is set to `~/.claude/rules/cross-ai-recent.md` and `~/.gemini/config/rules/cross-ai-recent.md` (only for the apps that are installed). Every sync writes "the other two apps' recent conversations (up to 6) and new memories (up to 8)" in at most 6 KB; Antigravity's file starts with `trigger: always_on`. That way every conversation sees them, even without hooks. A file of the same name not written by cross-ai is never overwritten; `uninstall` deletes only files carrying cross-ai's marker.

**⚠ Health notices**: for each app, if the newest transcript above 1 KB with activity in the last 3 days fails to parse or export, parses to 0 turns (a conversation that was opened but has no messages yet does not count), or transcript files exist but no session can be listed, a ⚠ appears at the top of `RECENT.md` and in `status`, and the hook mentions it once a day. Usually that app changed its format in an update; updating cross-ai fixes it.

**Background service** (`--daemon`, optional; the hooks already sync):

- macOS: `~/Library/LaunchAgents/com.cross-ai.sync.plist`, loaded right away; log in `~/.cross-ai/sync/watch.log`.
- Linux: writes `~/.config/systemd/user/cross-ai-sync.service` and prints the command to enable it (`systemctl --user daemon-reload && systemctl --user enable --now cross-ai-sync.service`) for you to run.
- Windows: prints a `schtasks` suggestion only (experimental, untested).
- On macOS and Linux the service keeps the `PATH` you installed it with: launchd and systemd start with a short `PATH` that misses tools installed via Homebrew, conda and the like, such as `zstd` (needed for Codex's compressed old logs). If you move those tools later, run `install --daemon` again; on Linux, also run `systemctl --user daemon-reload && systemctl --user restart cross-ai-sync.service` so the running service picks up the new `PATH`.

**`--home PATH`**: for a data directory other than `~/.cross-ai`. It is written into the hook commands (`/usr/bin/env CROSS_AI_HOME=… python3 -I …/ai_sync.py hook …`, since hooks do not necessarily inherit your shell's environment) and into the background service. `uninstall` without `--home` finds this directory in the installed hook commands (passing the same one works too); `cross-ai statusline install` and `cross-ai check` follow it as well, and an already installed cross-ai status line is pointed at it by `install --home` (the hooks read the quota there). `--python PATH` picks the Python for hooks and the service (default: the one running install).

**For wrapper scripts**: `import ai_sync; ai_sync.hook_context(host, event, payload)` returns the text a hook would attach (without printing it); `host` is `claude` / `codex` / `agy`, `event` is `prompt` / `pre` / `stop`.
