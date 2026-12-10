# Install details and uninstall

[← README](../README.en.md) · [中文](install.md)

## Ways to install

```bash
./install.sh --lang en                        # English messages and the English skill
./install.sh --lang en --sync                 # plus conversation sync (each app's config is backed up first)
./install.sh --lang en --sync --daemon --digest  # sync + background service + digest files
```

## What the script does

- Links the skill into `~/.claude/skills/cross-ai`, `$CODEX_HOME/skills/cross-ai` (default `~/.codex`) and `~/.gemini/config/skills/cross-ai` (skipping apps that are not installed).
- Links the `cross-ai` command to `~/.local/bin/cross-ai` (and tells you if that is not on PATH).
- If one of these places already holds something cross-ai did not create (your own file or folder, or a link to somewhere else), it is skipped and left unchanged; links cross-ai created earlier are updated.
- `--lang en`: copies the skill folder to `~/.cross-ai/skill-en/cross-ai` (under `CROSS_AI_HOME` if set), renames `SKILL.en.md` to `SKILL.md` there, and links that copy instead; writes `"lang": "en"` to `config.json`. `--lang zh` switches back to Chinese (removes the copy, writes `"lang": "zh"`). Without `--lang`, the language from `CROSS_AI_LANG` or `config.json` is used. After updating cross-ai, run `./install.sh` again so the English copy is refreshed.
- Everything after `--sync` (other than `--lang`) is passed to `ai_sync.py install` (`--daemon`, `--digest`, `--home PATH`, `--python PATH`; see [Conversation sync](sync.en.md)). Options can come in any order; those options without `--sync` are an error.
- Finally runs `cross-ai check`.

After installing sync, Codex asks you to trust the new hooks once: type `/hooks` in the CLI, or Settings > Hooks in the app.

Uninstall: `python3 sync/ai_sync.py uninstall` (removes the hooks, background service and digest files), `cross-ai statusline uninstall`, `cross-ai rules remove`, then delete the links above.

Messages default to Chinese. `CROSS_AI_LANG=en` or `"lang": "en"` in `~/.cross-ai/config.json` makes the whole CLI English, including the prompts sent to the other apps.
