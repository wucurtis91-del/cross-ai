# Team workspaces and delivery

[中文](team-workspaces.md) · [Command reference](commands.en.md)

A team needs explicit `--write` permission for editing tasks. **Results stay in separate directories until you choose to adopt them.** A standalone `cross-ai ask --write` edits the specified directory directly. Replace `ID` with the run ID returned at creation.

```sh
cross-ai team status ID --json
```

## Before starting

- **Git projects** start at the repository root. Before the first edit, make sure HEAD exists and resolve staged, unstaged and untracked files. cross-ai does not stash pending work. Every writer gets a separate detached Git worktree at the same base commit. Dependencies can supply context. Files from another writer appear only at integration.
- **Plain folders** get one empty output directory per writer. Existing source files stay in place. This suits independent documents and assets. Use Git when editing an existing codebase.
- **Task scope** can be restricted with `paths`. For example, `["src/ui/", "tests/**/test_ui*.py"]` allows the UI directory and matching test files. A single `*` matches within one component. A `**` component spans zero or more directories. An empty list permits all changes within the isolated workspace. Renames must match at both the old and new paths.

Scope is checked at delivery. Each vendor and the operating system still control access during execution. Worktrees separate file copies while sharing Git objects and refs, ports, databases, network access and accounts. Enable editing only on trusted projects. Project scripts, Git filters and commands run by a model may affect resources elsewhere. Use disposable databases and temporary directories, and keep deployment and production access disabled. cross-ai disables Git hooks for its own workspace management and local commits. It does not push the result.

## Verification and conflicts

In a split implementation, edits are combined in a separate candidate worktree. If two writers touch the same file, even on different lines, integration stops and reports the conflicting path. Case-only collisions and file/directory overlaps also stop integration. Assign the conflicting file to one owner and redeliver. For competing solutions to the same problem, choose `race` to verify each version and select one.

The coordinator supplies verification commands explicitly. For a trusted Python project, the following example starts a previously created run and tests the candidate.

```sh
cross-ai team run ID --write --check 'python3 -m unittest discover -s tests'
```

Repeat `--check` for multiple commands. Each command runs directly as an argument list. Shell pipes, redirection, wildcards and environment variables are not expanded. Tests execute code from the candidate. Run them only when both the command and project are trusted. Missing checks block verification. A timeout, cancellation, nonzero exit or candidate mutation prevents a pass. Direct reports and caches outside the workspace, or use ignored folders in Git projects.

## Resume interrupted edits

Check `team status ID --json` for the failed task, then inspect its draft in `$CROSS_AI_HOME/teams/ID/workspaces/TASK/`. If `parser` failed while another writer finished, retry just `parser`. Integration and verification run again for the affected candidate.

```sh
cross-ai team resume ID --retry parser --write --check 'python3 -m unittest discover -s tests'
```

The writer resumes in the same directory. Before dispatch, cross-ai saves uncommitted files relative to Git HEAD, including untracked files, or the outputs of a plain folder, under `drafts/TASK/DIGEST/files/` in the run directory. Git-ignored untracked files are excluded. The adjacent `manifest.json` records HEAD and deleted paths. Backups preserve file contents without recording staging state. Identical drafts reuse a backup. Backups survive cleanup.

Use `cross-ai team handoff ID` for the latest backup paths. Each attempt with a backup also records its `draft` path under `attempts`. Compare files before manually restoring the parts you need. For repairs, cross-ai checks content against previous deliveries. Changing only the commit ID or reverting to an older version cannot satisfy a repair request.

Each draft can contain up to 256 paths and 8 MiB in total. Out-of-scope paths, links, binary content, suspected secrets, partially staged files or excess size stop dispatch. Inspect the original directory and move aside files the writer should not see before deciding to retry. Secret detection covers only common formats. Protect backups like the original project files.

## Inspect and finish

1. Inspect `base` and each task’s `output` in `status ID --json`. The `revision` is a commit ID or a plain-folder digest. The `files` list identifies changes, `cwd` is the working directory and `artifact` points to a patch or output folder. For joint work, inspect `bundle` and `verify`. For a race, inspect the chosen candidate. Match its revision to the verified revision.
2. Git patches live under `$CROSS_AI_HOME/teams/ID/artifacts/`. The data directory defaults to `~/.cross-ai`. Each patch includes changes relative to the base, including binary files. Preview with `git apply --stat /path/to/file.patch` and check applicability on the intended branch with `git apply --check /path/to/file.patch`. Both commands leave files unchanged. Retest after applying to a different base. Patches and output files preserve actual content. Check for sensitive data before sharing.
3. When finished, use `cross-ai team cleanup ID` to archive a completed or cancelled run. An archived run cannot resume. Cleanup returns the paths it removed and only reclaims clean, registered Git worktrees. Hand edits, untracked or ignored files, unexpected worktrees and plain-folder outputs are preserved. Patches and run records stay local. To keep the commit history, create a branch before cleanup. Git may eventually collect unreachable detached commits.

Worktrees with `skip-worktree` or `assume-unchanged` entries cannot be verified or cleaned up because Git may hide local edits.
