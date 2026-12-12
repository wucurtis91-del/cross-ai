# Rotating leads and local Orca

## Choose roles first

Claude Code (`claude`), Codex (`codex`) and Antigravity (`agy`) can each coordinate, implement or review. The active client leads a new team by default. Use `--from` to plan for a named lead and continue in that client. A handoff shares task records on the same machine and Cross-AI data directory. Logins, permissions and full chats stay with each client.

| Work | Approach |
|---|---|
| Small edits | Handle in the current client |
| Advice or independent review | `cross-ai ask` or `cross-ai review` |
| Read-only split, council, single author or sequential edits in one repo | Cross-AI's built-in relay |
| Independent parallel edits or multiple repositories | Local Orca can run the writers. Cross-AI tracks assignments, budgets, questions, checks and review |

`cross-ai team route 'Implement the API and UI in parallel'` gives offline guidance. `team plan` and `team create` also make zero model calls. The default `--mode auto` remains read-only. For edits, select `--mode build`, `--mode race` or explicit `write` tasks and inspect scope, permissions and budget first. With `--parallel 1` automatic selection uses the relay. Use one dispatcher for each assignment.

## Optional project preferences

Run in the project root. `--save` replaces preferences for this project under `profiles/` in the local data directory. The repository stays untouched.

```sh
cross-ai team profile --save --from claude --to codex,agy,claude --reviewer agy --backend auto
cross-ai team profile
cross-ai team plan --mode build 'Support empty parser input'
```

A profile's `--from` only applies when the current client is unknown. The roster omits the active lead. Here, Claude leads with Codex writing and Antigravity reviewing. When Codex leads, Claude writes. When Antigravity leads, it drops out of the reviewer slot. A saved reviewer applies only to default `build` rosters. Explicit `--to`, `--reviewer`, task files and `--backend` take priority. `cross-ai team profile --clear` resets defaults for future plans.

## Hand off a run

1. Use `cross-ai team list --cwd .` to find the ID returned by `team create`. Check `cross-ai team handoff ID --json` for goals, owners, open questions, revisions and remaining budget.
2. For a running scheduler use `cross-ai team pause ID` to drain current assignments, then `cross-ai team status ID --wait 30`. A live scheduler keeps its lease. After an interruption check which workers are still live.
3. In the incoming client, run `cross-ai team takeover ID --swap`. Add e.g. `--from claude` if detection is unavailable. Unsent assignments owned by the new lead move to the previous lead. Vendor-specific model options are cleared. Completed work retains attribution. Existing Orca dispatches continue under their original IDs. Omitting `--swap` requires resolving conflicts with `team assign` first.
4. Inspect `cross-ai team inbox ID --all` and answer questions with `cross-ai team reply ID MESSAGE 'answer'`. Resume forwards an Orca answer to the original dispatch. A new read-only exchange may need additional budget. Treat prior check commands as hints and revalidate before explicitly supplying them. Use `team run` for a new plan or `team resume` for an existing run.

```sh
cross-ai team resume ID --write --check 'python3 -m unittest discover -s tests'
cross-ai team status ID --json
```

## One team across two repositories

Keep `../plan.json` outside the checkouts. The current project is `main`. Explicit CLI bindings select additional roots. Plans contain data only.

```json
{
  "goal": "Keep empty-list responses and the client display consistent",
  "tasks": [
    {"id":"api","owner":"codex","kind":"write","prompt":"Adjust empty responses","paths":["src/**"]},
    {"id":"ui","owner":"agy","repo":"web","kind":"write","prompt":"Render empty lists","paths":["src/**"]}
  ]
}
```

```sh
cross-ai team doctor --cwd .
cross-ai team doctor --cwd ../web
cross-ai team plan --from claude --file ../plan.json --repo web=../web
cross-ai team create --from claude --file ../plan.json --repo web=../web --fix-rounds 1 --max-calls 3
cross-ai team run ID --write --check 'python3 -m unittest discover -s tests' --check-in 'web=npm test'
```

Supply trusted project-specific checks on every run. Use `{repo:main}` and `{repo:web}` in check arguments to reference integrated candidates. Checks wait for all bundles. A targeted repair reopens the responsible assignment and invalidates joint verification. `verified` covers the supplied checks only. Worktrees isolate files but share system privileges, Git references and network access. Inspect patches before merging or publishing.

## Availability and recovery

- `team doctor --json` checks the local runtime and registered workspace. Check agent logins and quota separately. Open the local Orca workspace and register the roots you intend to use. On macOS the CLI is discovered in user and system Applications folders. `CROSS_AI_ORCA` accepts an absolute CLI path. The adapter targets local Orca only.
- `--backend auto` can select the relay before launch if preflight fails. The reason is recorded. `--backend orca` requires Orca and `--backend relay` pins the native relay. Pick explicitly when permission settings matter. Orca uses its own agent and approval settings.
- Track dispatches with `team status ID --json` and `team handoff ID --json`. Newly created worktrees may take time to index. After a dropped receipt, resume the same run without `--retry`. Ambiguity blocks new dispatch. Check the original run in Orca. A rejected repair message can reopen the same checkout for the same writer only after Orca confirms zero effects. Token accounting uses estimates when provider reports are missing.
- `team cancel ID` targets this run. Save needed artifacts before `team cleanup ID` releases eligible workers, closes the dedicated controller and removes clean managed worktrees. Dirty folders and local records remain. See the [team guide](team.en.md).
