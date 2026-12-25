# ADR-0008: One checks script for local and CI; guards for AI assistants

- **Status:** Accepted
- **Date:** 2026-12-25
- **Deciders:** Bakari Holmes

## Context

GitHub Actions ran one thing: the backend tests. Nothing checked lint, types, whether the frontend still builds, or whether a secret had been committed. And the limits AGENTS.md puts on AI assistants were only written down. Nothing stopped an assistant from merging a pull request, pushing to `main`, or printing `backend/.env`.

The repo is public, and pull requests can come from anyone. Whatever CI runs, it must be safe to run on code the maintainer hasn't read yet.

## Decision

1. **One script, `scripts/checks.sh`, used the same way locally and in CI.** It runs ruff, mypy, pytest, the frontend build, and a secret scan, all of them even when one fails, and ends with one line per check. CI jobs call it by check name, so there is no second list of commands to drift.
2. **Ruff lints; there is no formatter for now.** Running one would rewrite about 39 files, which buries history for no change in behaviour. Rules: `E`, `F`, `I`, `B`, `UP`, without `E501`.
3. **mypy on the application code** (`app/` and `main.py`), in non-strict mode, with the Pydantic plugin. Missing imports are ignored only for the named modules that ship no types.
4. **gitleaks for secrets**, over the git history and the working tree, always with `--redact`. A finding is reported by rule, file, line and commit; the secret itself is never printed. Locally it is skipped when gitleaks isn't installed; in CI that is a failure.
5. **CI holds no secrets and never makes a paid call.** Permissions are read-only, actions are pinned to commit SHAs, and the downloaded gitleaks binary is checked against its SHA-256. The script unsets the Anthropic and LangSmith variables before running anything.
6. **Claude Code settings deny the few actions that matter**, and a `PreToolUse` hook (`.claude/hooks/guard_bash.py`) reads each shell command for merging, pushing to `main`, and reading or overwriting `.env` files. The settings only deny; they allow nothing.
7. **The hook is a guard against mistakes, not a security boundary.** It reads command text, so a script, an alias, or a variable can get past it. Its docstring lists what it misses.

## Consequences

- "Done" has one meaning: `scripts/checks.sh` passes, on a laptop and on a pull request.
- Two development dependencies, ruff and mypy, in `backend/requirements-dev.txt`. The runtime list is unchanged. gitleaks is installed separately.
- Non-strict mypy misses what an unannotated function hides. Tightening it is a later decision.
- The hook will sometimes block a harmless command that mentions a guarded phrase in an unusual way. It says why, and the maintainer can run the command.
- The hook and settings cover Claude Code only. Other assistants have AGENTS.md. Nothing here protects `main` on GitHub's side; branch rules are not part of this decision.
