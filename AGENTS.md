# AGENTS.md

Rules for AI coding assistants (Claude Code, Copilot, Codex, and others) working in this repo.

## Two modes, kept separate

**Decisions are made by the maintainer (Bakari Holmes), in planning.** That covers architecture, framework choices, where agent boundaries sit, testing strategy, milestone scope, and documentation strategy. The decisions are recorded in [docs/adr/](docs/adr/README.md) and sequenced in [docs/roadmap.md](docs/roadmap.md).

**Implementation is AI-assisted.** Once a decision is made, AI help writes the code and tests that carry it out. It executes decided designs. It does not choose them.

If a new dependency, boundary, or other load-bearing choice comes up that no ADR covers, **stop and raise it for a planning decision.** Don't decide it inline.

## How work happens here

1. **Plan first.** A milestone starts from the roadmap and its ADR.
2. **Docs before code.** New components get an ADR (Status / Context / Decision / Consequences) and an entry in [docs/architecture.md](docs/architecture.md).
3. **TDD.** Write the failing test, watch it fail, then write the code that passes it.
4. **Zero-cost tests.** Every test runs against a fake LLM (`tests/conftest.py`, `tests/agent/fakes.py`, Pydantic AI's `TestModel`/`FunctionModel`). No test may need an API key or the network. Real model calls only happen in the smoke scripts under `backend/scripts/`, run by hand.
5. **Public docs only.** This repo holds what a user or contributor needs: README, architecture, ADRs, the feature roadmap, setup guides. Business, sales, and personal notes are kept elsewhere and never get committed here.

## Checks and limits for AI assistants

Why, and what the guards don't catch: [ADR-0008](docs/adr/0008-checks-and-guards.md).

- **Run `scripts/checks.sh` before saying work is done**, and report what failed or was skipped.
- **Backend coverage stays at 100%** of lines and branches ([ADR-0010](docs/adr/0010-coverage-gate.md)). Test what a caller can observe; don't write a test only to run a line. The one way out is `# pragma: no cover -- why` (or `no branch`), for code a test can't reach.
- **Never merge, push to `main`, or enable auto-merge.** Push a branch and open a pull request; the maintainer merges.
- **Never read `.env` files** (`.env.example` is fine).
- **Ask first:** changes to `.github/`, `.claude/`, `scripts/checks.sh`, `backend/pyproject.toml` or `docs/adr/` need the maintainer's explicit OK.

## Ground rules

- **Secrets never get committed.** Use `backend/.env` (gitignored).
- **Keep the existing paths working.** The LangGraph graph, the REST+WebSocket API, and the MCP server at `/mcp` are the reference implementation. New agent code lives beside them, not inside them.
- **Keep the README honest.** Only describe something as built once it is in this repo and tested.
- **Don't re-open decided architecture** without a planning conversation.
