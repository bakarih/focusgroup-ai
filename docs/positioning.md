# Positioning brief

- **Status:** Draft for the maintainer's review. Nothing here is a decided direction yet.
- **Date:** 2026-12-05
- **Basis:** Desk research from public web sources. No user interviews. Several funding and pricing figures come from competitor or aggregator pages and are marked as such.

## One line

FocusGroup.AI is **decision rehearsal**: pressure-test a shortlist of names, messages, or proposals against the people who will judge it, before you spend real money or walk into the real meeting.

It is not a replacement for customer research, and it does not predict the market.

## The problem

Small teams make naming, messaging, and proposal decisions with no outside challenge. The usual alternatives are asking a few coworkers or going with gut feel. Real research is slow and priced for bigger budgets:

- An in-person focus group runs roughly $4,000–$12,000 per group, and other vendors quote $7,000–$20,000+.
- A 4–6 group project typically takes 3–6 weeks from approval to report.

These ranges come from research vendors, some of whom sell online or AI alternatives.

## Who it helps

| Use case | Who | What they get |
|---|---|---|
| Shortlist names, taglines, positioning | Founders, product marketers, small agencies | Ten options cut to three in minutes, with the reasoning for each |
| Rehearse an internal decision | Anyone pitching a leadership or review committee | The objections each role will raise, before the meeting |
| A focus group as an agent tool | Developers using Claude Code or Cursor | A callable critique step over MCP while drafting copy |

**Lead with the first row.** It matches the shipped example (brand names for a hiring suite) and the place sources agree synthetic personas work: early screening and narrowing options before human research.

**The second row looks like the gap.** Sales role-play tools simulate buying committees, but the search found nothing dedicated to internal decisions. That rests on one search. Treat it as a lead to test, not a finding.

## What the market looks like

- **The top end is crowded and expensive.** Aaru, Simile, and Evidenza are enterprise-only. Estimates run from $50,000 to $250,000+ a year. These estimates come from a competitor's comparison pages.
- **Incumbents are adding it cheaply.** Savanta launched Virtual Personas in March 2026 with a free tier.
- **Money is flowing to AI-moderated interviews with real people.** An aggregator lists Listen Labs ($69M Series B, January 2026) and Conveo ($50M Series A, September 2026). The synthetic-persona companies on the same list are seed stage. Unverified against company announcements.
- **Open source already has neighbours.** SynthPanel is MIT-licensed and ships an MCP server. Microsoft's TinyTroupe does multi-agent persona simulation.

## The accuracy problem, stated plainly

Pew Research Center's September 2026 test had a model play members of its own survey panel. The synthetic respondents did not match their human counterparts well and exaggerated differences between demographic groups. Commentary on the study adds that they expressed uncertainty far less often than people do.

What this means for positioning:

- Do not claim FocusGroup.AI predicts how a population will respond.
- Do claim what the sources converge on: it is useful for concept screening, message testing, and hypothesis generation, with human research reserved for final or high-risk decisions.
- Stakeholder rehearsal partly sidesteps the critique. The personas are roles with known incentives, and the value is the objections surfaced, not a percentage.

## Why someone would pick this one

| Differentiator | What backs it in this repo |
|---|---|
| **A debate, not a poll.** Personas argue with each other, and the user reads the reasoning. | The Planner-Executor-Critic graph and the persona subagents |
| **A decision record.** A defensible "why we picked this". | The Critic's typed `Scorecard`, composites computed in code, the audit log, the grounded-answer eval |
| **Honest about limits.** | This brief and the README's limitations section |
| **Self-hosted, your own key.** Unreleased names and strategy don't go to a research vendor. | Open source; each operator's own Anthropic key; tracing off by default |
| **Agent-callable.** | The `/mcp` server and the A2A Critic |

Prompts still go to the model provider. "Self-hosted" means no research vendor in the middle, not that nothing leaves the machine.

## What we don't know

- Whether any of these users want this. No one has been asked.
- Whether a debate produces better shortlists than independent persona answers. No comparison has been run.
- Whether the internal-decision gap is real or just under-searched.
- How results compare with a real panel on the same question.

## Cheapest next steps

1. Talk to 5–10 people in the first two rows. Ask how they made their last naming or pitch decision and what it cost them.
2. Run one real decision of their own through the tool and watch what they do with the output.
3. Add a rehearsal example config (a committee of roles reviewing a proposal) beside the naming example, to test the second use case.
4. For one past decision with a known outcome, check whether the tool's ranking agreed.

## Sources

- [Pew Research Center: how well synthetic samples replicate public opinion](https://www.pewresearch.org/data-labs/2026/09/30/how-well-synthetic-samples-replicate-public-opinion.md)
- [NewMarketPitch: AI-powered market research funding](https://newmarketpitch.com/blogs/news/ai-powered-market-research-funding-analysis) (aggregator)
- [Fish.Dog: synthetic research platforms market map](https://fishdog-landing.pages.dev/news/synthetic-research-platforms-the-2026-market-map) (competitor-authored)
- [Savanta Virtual Personas launch](https://tools.prnewswire.com/en-us/live/20823/release/20260325EN18467)
- [Greenbook: how to get real insights from synthetic personas](https://greenbook.org/insights/artificial-intelligence-and-machine-learning/how-to-get-real-insights-from-synthetic-personas)
- [The Decision Lab: synthetic focus groups](https://thedecisionlab.com/insights/technology/focus-simulated-the-promise-and-limitations-of-ai-market-research)
- [Drive Research: how much does a focus group cost](https://driveresearch.com/market-research-company-blog/how-much-does-a-focus-group-cost-focus-groups-syracuse-ny) (vendor)
- [Greenbook: online vs in-person focus groups](https://greenbook.org/insights/focus-groups/online-vs-in-person-focus-groups-which-delivers-the-best-value-for-your-research)
- [SynthPanel on GitHub](https://github.com/DataViking-Tech/SynthPanel)
- [TinyTroupe on GitHub](https://github.com/kingzeus/TinyTroupe) (a fork surfaced by the search; the project is Microsoft's)
- [Retorio: rehearsing enterprise deals with AI](https://www.retorio.com/blog/rehearsing-complex-enterprise-deals-with-ai-training) (vendor)
