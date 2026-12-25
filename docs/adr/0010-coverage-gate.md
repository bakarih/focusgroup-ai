# ADR-0010: The backend tests fail below 100% coverage

- **Status:** Accepted
- **Date:** 2026-12-25
- **Deciders:** Bakari Holmes

## Context

The backend had 447 tests and no measure of what they missed. Measured for the first time, they ran 92% of the code. What was left was mostly error handling, the MCP server's own tools, and the web API. One module and three helper functions were used by nothing, and were deleted.

GitHub has a coverage rule of its own for branches. It was tried and removed: it refuses every direct push to a branch it covers, so an open pull request can't be updated.

## Decision

1. **The test run is the gate.** `scripts/checks.sh pytest` measures coverage and fails under 100%, for lines and for branches. It is the same locally and in CI ([ADR-0008](0008-checks-and-guards.md)), with no outside coverage service. Plain `pytest` doesn't measure, so the edit-and-test loop stays quick.
2. **All of `backend/app` and `backend/main.py` counts.** A file that no test loads counts as 0%, not as absent. Code that a test runs in a second Python process counts too.
3. **A line may be left out only with a reason,** written next to it: `# pragma: no cover -- why`, or `# pragma: no branch -- why`. A pragma without a reason skips nothing. Two things are left out without one, because there is nothing in them to run: `if TYPE_CHECKING:` blocks, and a Protocol method whose whole body is `...`. The pragma is for code that can't run in a test without a real model or network, or that guards against something that can't happen.
4. **Coverage follows from testing behaviour.** Tests assert what a caller can observe. Code isn't reshaped, and tests aren't written without assertions, to reach the number.
5. **100%, not a lower number.** A lower threshold hides which line is untested. At 100% the check names the line.

## Consequences

- One more development dependency, `pytest-cov` (with `coverage`), in `backend/requirements-dev.txt`. The runtime list is unchanged.
- A new line without a test fails the check, including in a pull request from a contributor.
- Coverage shows that a line ran, not that it is right. Review still has to judge the tests.
- **Not covered:** the frontend, which has no tests yet; the paid scripts under `backend/scripts/`; and the guard hook in `.claude/hooks/`, which has its own tests but isn't measured.
- A failing check doesn't stop a merge by itself. That takes a rule on `main` requiring the checks to pass, which is a separate setting on GitHub.
