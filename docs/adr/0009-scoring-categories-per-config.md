# ADR-0009: Each config sets its own scoring categories

- **Status:** Accepted
- **Date:** 2026-12-25
- **Deciders:** Bakari Holmes

## Context

Every option is scored on four categories: `scope_coverage`, `corporate_safety`, `modern_edge`, `storytelling_value`. They were written for brand names. A config about anything else, such as an internal decision in front of a review committee, still gets scored on "modern edge".

The four names are hardcoded in six places: the v1 critic prompt, the v1 critic node, the v1 scorecard schema, the A2A Critic's `VectorScores` model and its instructions, and the UI's scorecard table.

The composite score is not affected. It comes only from the persona ratings and their weights.

| Option | Why / why not |
|---|---|
| **Each config sets its own** | Fits any decision. Changes the contract between the orchestrator and the Critic |
| One general set for every config | Simpler, but naming results become less specific and stop being comparable with earlier runs |
| Leave the four as they are | No work, but the scores mislead for anything that isn't a name |

## Decision

1. **A new optional config field.** `SimulationConfig.scoring_categories` is a list of 1 to 6 items, each with an `id` (lowercase letters, digits and underscores, unique in the list), a `label` for people, and a `description` that tells the critic what a high score means. Leaving it out gives today's four with the same ids, so existing configs keep working.
2. **One definition.** The default four live in one place, beside `SimulationConfig`. The hardcoded copies go away; prompts, validation, the markdown table and the UI all read the config.
3. **v1 critic.** The prompt lists the config's categories and their descriptions. The `vectors` dictionary in the result keeps its name and shape, keyed by category id, so REST, WebSocket and `/mcp` clients don't break. New: the node checks that every option has a 1 to 10 score for every category and fails with a clear error if not.
4. **A2A Critic.** `CritiqueRequest` carries the categories. In the `Scorecard`, `vectors` changes from an object with four fixed fields to a list of `{category_id, score}`, the same form persona ratings already use, because the ids are no longer known in advance. `problems_against` also checks that the categories match the request exactly, so a missing or invented one goes back to the model as a retry, and the client checks again on receipt ([ADR-0006](0006-a2a-critic-boundary.md)).
5. **The contract version moves.** This breaks the scorecard's shape, so the Agent Card goes from `1.0.0` to `2.0.0`, and the client refuses a Critic with a different major version at discovery. Without that check, an old Critic would ignore the new categories and the client would pay for retries that can't succeed.
6. **Agents can set categories.** `run_focus_group` and the SDK orchestrator's `start_panel` accept them, and an empty list means the default four. No new tool, and no change to any allowlist.
7. **UI.** The scorecard table takes its column names from the config. The form gets an editor for categories, built like the persona editor.
8. **The shipped examples.** The naming example keeps the default. The decision-rehearsal example sets its own: feasibility, cost and payback, risk, and speed of impact.

## Consequences

- The orchestrator and the Critic have to be upgraded together. From 2.0.0 on, the orchestrator refuses a mismatched Critic at discovery with a message that says so. Older orchestrators don't check: against a 2.0.0 Critic they fail only after several paid attempts.
- Category scores can only be compared between runs that use the same categories. The composite is on the same 1 to 10 scale everywhere, but it is still only as comparable as the personas and weights behind it.
- Category text comes from the user and goes into the critic's prompt, the same as persona descriptions do today. In the A2A request it stays inside the tags that mark data, not instructions.
- Tests cover the default, a custom set, a missing category, an invented category, duplicate ids, and a version mismatch, all against fake models. The first run against the real model is done by hand.
