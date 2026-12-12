# Working with cross-ai teams

Claude Code, Codex and Antigravity can all lead. The active client coordinates new teams by default. Use `cross-ai ask` for one request. See [project preferences, handoffs and local Orca](orca.en.md).

## Start with a preview

```sh
cross-ai team plan --from claude --to codex,agy 'Check error handling and identify missing tests'
cross-ai team create --from claude --to codex,agy --max-calls 2 'Check error handling and identify missing tests'
```

Both commands are offline. Only `create` saves the plan. Replace `ID` below with the ID from **create**. Check scope, materials and quota before starting. Calls use the accounts of the selected peers.

```sh
cross-ai team run ID --background
cross-ai team status ID --brief
cross-ai team handoff ID
cross-ai team inbox ID
```

Find runs with `team list --cwd .`. Inspect attempts, usage, checks and artifacts with `team status ID --json`. A `done` run can still have a `needs-attention` verdict. A `verified` verdict covers the checks you supplied. Inspect the reason for `partial` or `blocked`. For one-off calls, `ask` and `review` support `--json --require-all` and `cross-ai retry ID` can recover missing read-only replies if inputs match.

## Modes and limits

| Option | Behavior |
|---|---|
| `--mode auto` or `split` | Read-only split by phrases or role. Use a task file for dependencies. |
| `--mode review` | Independent reviews with separate results. |
| `--mode council` | Two distinct peers propose and rank separately. The first peer synthesizes disagreements. Five calls in total. Author masking is best effort. |
| `--mode build` | Separate writers, integration and verification. Add `--reviewer agy` for a review of the candidate. |
| `--mode race` | Verify candidates separately. Choose with `team select ID task1 --reason 'Fewer changes with the same coverage'` and resume. |

Defaults are `--parallel 2 --timeout 900 --seconds 3600` for concurrency, per-call seconds and cumulative run seconds. The hard dispatch cap `--max-calls` defaults to the number of model tasks. Allow extra calls when enabling `--retries 1` for transient read-only failures or `--fix-rounds 1` for an attributable check or review failure. Both default to zero. `--max-tokens` gates new calls using estimates and reported usage. Actual usage can exceed estimates. `--min-quota 20` requires a sufficient quota snapshot no older than 15 minutes. Refresh with `cross-ai quota --refresh`.

## Handoffs and decisions

- `team send ID --to task1 'More context'` leaves a message for the next dispatch or inbox check. It cannot interrupt a response already in progress.
- `team ask ID --sender task1 'Keep the old API?'` pauses for a decision. Use `team reply ID MESSAGE 'Keep it'` to answer. `team ack ID MESSAGE` only marks it read. If a new call needs additional budget, confirm it before `team resume ID --add-calls 1`.
- `team resume ID --retry task2 --to claude --add-calls 1` explicitly retries a task and invalidates dependent checks. `team assign ID task1 --to agy` reassigns unstarted work. `team takeover ID --swap` moves the incoming lead’s unsent assignments to the outgoing lead while retaining live Orca dispatches.
- `team cancel ID` requests cancellation. Save artifacts before `team cleanup ID` removes eligible clean worktrees after completion or cancellation. Local runs and messages default to `~/.cross-ai/teams/`. MCP tools `team_status` and `team_inbox` take `id` and never acknowledge messages.

## Parallel edits

Start at the root of a clean Git repository with a commit. Save the following file outside the repository as `../plan.json`. Use `needs` for dependencies and `kind` set to `gate` for a human decision via `team resolve ID TASK 'Decision'`. Dependencies provide textual context. Writers start from the same base and their files meet at integration.

```json
{
  "goal": "Return an empty list for empty input and keep existing behavior",
  "tasks": [
    {"id":"parser","owner":"claude","kind":"write","prompt":"Handle empty input","paths":["src/**"]},
    {"id":"tests","owner":"agy","kind":"write","prompt":"Cover empty and existing inputs","paths":["tests/**"]}
  ]
}
```

```sh
cross-ai team create --from codex --file ../plan.json --max-calls 4 --fix-rounds 1
cross-ai team run ID --write --check 'python3 -m unittest discover -s tests'
```

Only run with authorization and trusted projects and checks. Supply `--write` and `--check` again when resuming edits. Repeat `--check` for multiple commands. Checks run without shell expansion. Non-Git output directories start empty. Git worktrees separate files and share credentials, networking, databases, ports and Git refs. Path restrictions apply at collection. They cannot prevent external effects while a command runs. Conflicts stop integration. The scheduler never pushes or merges into the original project.

For the same verified commit already on GitHub, run `team ci ID --revision FULL_SHA --wait 120`. Add `--task parser` to route a confirmed failure when there are multiple possible authors. Review the failure before resuming edits and checks. Recheck each new revision.

## Recover after an interruption

1. Inspect `cross-ai team handoff ID` and `cross-ai team status ID --wait 30`. Drain a live scheduler with `team pause ID` before changing leads. Handoff lists unresolved questions even after acknowledgment. Use `team inbox ID --all` for the message text.
2. Check for live workers before resuming the entire workflow with `team resume ID`. Live relay workers prevent recovery. Orca reattaches to the original dispatch. Investigate missing receipts before retrying. A completed, persisted response for a matching read-only question, critique or synthesis can be recovered without another call. Inspect interrupted edits, formal reviews and verification steps separately. A missing receipt cannot establish whether the provider charged for a call.
3. Inspect the original workspace before retrying edits. Dispatch first backs up eligible unfinished work. Find its path with `team handoff ID`. A preflight rejection due to sensitive data, scope or backup limits costs no new call. Inspect `dispatched`, `model`, `tokens` and `counted_tokens` in the `attempts` returned by `team status ID --json`. Counted tokens can include estimates when reported usage is unavailable.
4. Runs with `--min-quota` wait for a fresh reading when a reset time passes. `quota --refresh` rereads available records. A new provider reading establishes the remaining balance.
5. Once remote checks are requested, pending or unknown CI results block completion. Recheck the same revision with the suggested `team ci` command. Resuming alone cannot confirm a remote check.
