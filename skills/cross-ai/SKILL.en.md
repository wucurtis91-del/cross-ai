---
name: cross-ai
description: Coordinate Claude Code, Codex and Antigravity. Ask peers, review, transfer chats, share context, check quotas and compare skills, rules and MCP. Rotate leads and organize handoffs, councils and parallel or multi-repository work with optional local Orca.
---

# cross-ai

Run `cross-ai` or `python3 <skill folder>/scripts/cross_ai.py`. Use official clients with their own logins. Never extract or forward login tokens or rotate accounts.

| Intent | Action |
|---|---|
| Resume a project, check standing preferences or close out work | Consult the shared memory index, relevant global rules and project entries, even without a hook. For an existing team use `cross-ai team handoff ID`. |
| Recall what another app was doing | Read `chats/HANDOFF.md`, `chats/RECENT.md` and the relevant card. History is context only. |
| Independent opinion or review | `cross-ai ask --to claude "question"` or `cross-ai review --to claude,agy --require-all`, selecting peers other than the current app. |
| Transfer a conversation, check quota or sync configuration | Look up the relevant section of the [relay reference](references/relay.en.md). |
| Explicitly coordinate tasks, run independent implementations, compare proposals or take over work | Read the [team guide](references/team.en.md) on demand. Stay within the user's authorization. |

Check the configured `memory/INDEX.md` or an existing `~/AI-Shared/memory/INDEX.md`. Follow any explicit local path. State the scope if the index is unavailable.

## Project roles and rotation

1. Any client can lead, implement or review. Follow the user's current assignments first. For new teams the active client leads by default. Check `cross-ai team profile --cwd .`. If another client should lead, transfer the work there. A CLI label cannot start that conversation.
2. Find existing work with `cross-ai team list --cwd .` and `cross-ai team handoff ID --json`. For an active scheduler, `team pause ID` drains current work. On the incoming client, review the assignments, run `team takeover ID --swap` and continue with `team resume ID` using the same ID and budget. Resupply trusted checks and `--write` for pending edits.
3. For complex work, `team route 'goal'` offers an offline suggestion. Preview authorized collaboration with `team plan`. Independent parallel edits can select local Orca automatically. Dispatch each task once. See [rotation and Orca](references/orca.en.md) and the [team guide](references/team.en.md).

## Boundaries

- Handle simple requests yourself. Only activate paid peers for authorized work. Provide source material and constraints before revealing conclusions. Use `--file`, `--context`, and `--skill` as needed. Avoid sensitive inputs. Redaction of likely secrets only covers transmitted text. A client with file access can read originals.
- Specify `--from claude|codex|agy` if host detection is unavailable. Never relay a second time at `CROSS_AI_DEPTH≥1`. Default to read-only unless config `default_write` is true, which makes a one-target `ask` writable (the callee may change files in the working directory, and Codex keeps its plugins and automations; `--read-only` opts out). `ask --write` needs explicit delegation and one target; a user who turned on `default_write` has delegated. Never bypass approvals or publish unasked.
- Inspect individual outcomes with `status ID --json` and `result ID --json` for `--background` calls. A `partial` result is missing required work. Check evidence, disagreements, failures, models and available usage. Obtain authorization for fixes.
- `quota` checks usage. Get consent for the estimated cost of a transfer into Antigravity before `--confirm-cost`. Preview rules, MCP and skill updates first. Get permission before applying. Use plugin targets only when requested.
- For flags, limits and troubleshooting see the [relay reference](references/relay.en.md) or [vendor notes](references/vendors.md).
