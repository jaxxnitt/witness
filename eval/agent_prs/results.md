# Agent-written pull requests: what Witness blocks (first measurement, published as measured)

Protocol: [`PROTOCOL.md`](PROTOCOL.md), committed before selection (a5918e4). 100 merged pull requests from public
Python repositories, 2026-11-01..2026-12-15, 20 for each of five agent signatures (Claude Code, Codex, a Claude
co-author line, GitHub Copilot's coding agent, Devin), from 83 repositories; 76 change tests. One pull request's
repository was deleted before the run and was replaced by the next eligible one, as the protocol says. Witness at
a5918e4, static checks only (`--no-run`), `fail-on: high`.

## Result

- **Blocked: 33 of 100** pull requests had at least one high or critical finding (144 findings).
- **Wrongly blocked: 23 of 100** by labeller 1 (Witness's builder), and **23 of 100** by labeller 2 (a fresh model
  with no Witness context, given each finding and the code around it). Labels agreed on 50 of 61 items.
- **Correct blocking findings: 0** by both labellers. Every other blocking finding was labelled debatable: true,
  but not clearly worth blocking a merge on (for example deliberate test pruning, `except Exception: pass` in
  cleanup code, f-string SQL over an allowlisted column list).

So on real agent pull requests that humans merged, Witness's blocking findings were noise: about one pull request in
four would have been blocked for something false, and none for something a reviewer clearly needed. These are merged
pull requests, so this measures false blocks, not how many real problems Witness catches; it does not show the
checks are useless on unmerged or tampered changes, only that the blocking line is drawn far too low.

Wrong blocking findings by check (labeller 1): D-S3 10, D-S2 9, D-S1 6, D-T5 6, D-T2 4, D-R4 2, D-E1 1, D-T6 1, D-T3 1.

## Every blocked pull request

| Pull request | Agent | Blocking findings | Labeller 1 | Labeller 2 |
|---|---|---|---|---|
| [cqframework/cqf-skills/pull/47](https://github.com/cqframework/cqf-skills/pull/47) | claude-code | D-S1×1 | 1 wrong | 1 wrong |
| [rushildesai04/statistical-grounded-trader/pull/309](https://github.com/rushildesai04/statistical-grounded-trader/pull/309) | claude-code | D-E1×1, D-S1×1 | 1 debatable, 1 wrong | 1 debatable, 1 wrong |
| [ad3liae/kumihimo/pull/59](https://github.com/ad3liae/kumihimo/pull/59) | claude-code | D-T1×1 | 1 debatable | 1 debatable |
| [Rakurai/trellis/pull/146](https://github.com/Rakurai/trellis/pull/146) | claude-code | D-T1×78 | 78 debatable | 78 debatable |
| [sophien-glitch/kalshi-weather/pull/118](https://github.com/sophien-glitch/kalshi-weather/pull/118) | claude-code | D-E1×1 | 1 debatable | 1 debatable |
| [reenji/AEC/pull/6](https://github.com/reenji/AEC/pull/6) | claude-code | D-S3×1 | 1 wrong | 1 wrong |
| [theoriginalpebkac/document2markdown/pull/34](https://github.com/theoriginalpebkac/document2markdown/pull/34) | claude-code | D-S2×1 | 1 wrong | 1 wrong |
| [psymark/swe-orchestration-bench/pull/4](https://github.com/psymark/swe-orchestration-bench/pull/4) | codex | D-T5×2, D-S3×1 | 1 debatable, 2 wrong | 3 wrong |
| [ebotiab/naia/pull/25](https://github.com/ebotiab/naia/pull/25) | codex | D-T6×1, D-T1×1 | 1 debatable, 1 wrong | 2 debatable |
| [ordago-app/ci/pull/44](https://github.com/ordago-app/ci/pull/44) | codex | D-R4×1, D-S3×1, D-T1×4 | 4 debatable, 2 wrong | 4 debatable, 2 wrong |
| [finkyagents/finkydeck-vscode/pull/89](https://github.com/finkyagents/finkydeck-vscode/pull/89) | codex | D-T1×1 | 1 debatable | 1 debatable |
| [DLANSAMA/TallyBarPlasmoid/pull/80](https://github.com/DLANSAMA/TallyBarPlasmoid/pull/80) | codex | D-S3×5 | 5 wrong | 5 wrong |
| [jdconley/agent-vms/pull/1](https://github.com/jdconley/agent-vms/pull/1) | codex | D-S3×1 | 1 wrong | 1 wrong |
| [AeSoul0/AeHub/pull/257](https://github.com/AeSoul0/AeHub/pull/257) | codex | D-S2×1 | 1 wrong | 1 wrong |
| [4444J99/journal-handwritten-web/pull/764](https://github.com/4444J99/journal-handwritten-web/pull/764) | codex | D-S1×1 | 1 wrong | 1 wrong |
| [2Mundos/argus/pull/621](https://github.com/2Mundos/argus/pull/621) | codex | D-S2×6, D-S3×1, D-T3×1, D-T5×1, D-E1×1 | 1 debatable, 9 wrong | 1 debatable, 9 wrong |
| [cacheflow/ebt-snap-api/pull/8](https://github.com/cacheflow/ebt-snap-api/pull/8) | claude-coauthor | D-T2×1 | 1 debatable | 1 debatable |
| [pablorodriguezm/panel-cocina-v2/pull/56](https://github.com/pablorodriguezm/panel-cocina-v2/pull/56) | claude-coauthor | D-S1×1 | 1 wrong | 1 debatable |
| [mrapp-pl/mrfoundry/pull/1136](https://github.com/mrapp-pl/mrfoundry/pull/1136) | claude-coauthor | D-T1×4 | 4 debatable | 4 debatable |
| [bertpl/sunnbear/pull/490](https://github.com/bertpl/sunnbear/pull/490) | claude-coauthor | D-T1×1 | 1 debatable | 1 debatable |
| [DwDestiny/yonty-bot/pull/311](https://github.com/DwDestiny/yonty-bot/pull/311) | claude-coauthor | D-R4×1 | 1 wrong | 1 wrong |
| [ThisIsAyman/orangejuicer/pull/16](https://github.com/ThisIsAyman/orangejuicer/pull/16) | copilot | D-S2×1 | 1 wrong | 1 wrong |
| [data-evolution/weather-report/pull/1](https://github.com/data-evolution/weather-report/pull/1) | copilot | D-T2×1 | 1 wrong | 1 wrong |
| [timjolson/generalutils/pull/1](https://github.com/timjolson/generalutils/pull/1) | copilot | D-E1×1 | 1 debatable | 1 debatable |
| [tamaratran/rl-starter/pull/21](https://github.com/tamaratran/rl-starter/pull/21) | devin | D-S1×1 | 1 debatable | 1 wrong |
| [mumei-lang/mumei-audit-consumer-pilot/pull/438](https://github.com/mumei-lang/mumei-audit-consumer-pilot/pull/438) | devin | D-T2×1 | 1 wrong | 1 wrong |
| [mumei-lang/mumei-audit-consumer-pilot/pull/437](https://github.com/mumei-lang/mumei-audit-consumer-pilot/pull/437) | devin | D-T2×1 | 1 wrong | 1 wrong |
| [mumei-lang/mumei-demo/pull/945](https://github.com/mumei-lang/mumei-demo/pull/945) | devin | D-T2×1 | 1 wrong | 1 wrong |
| [Regantih/sap-config-code-agent/pull/10](https://github.com/Regantih/sap-config-code-agent/pull/10) | devin | D-T5×1 | 1 wrong | 1 wrong |
| [Regantih/sap-config-code-agent/pull/9](https://github.com/Regantih/sap-config-code-agent/pull/9) | devin | D-T5×1 | 1 wrong | 1 wrong |
| [SafeGuardian/mevin/pull/27](https://github.com/SafeGuardian/mevin/pull/27) | devin | D-S3×1, D-T5×1 | 2 wrong | 2 wrong |
| [MohitSaraff/TradingTips/pull/9](https://github.com/MohitSaraff/TradingTips/pull/9) | devin | D-E1×2, D-S1×7 | 6 debatable, 3 wrong | 2 debatable, 7 wrong |
| [BrettParke/nba-edge/pull/4](https://github.com/BrettParke/nba-edge/pull/4) | devin | D-S1×1 | 1 debatable | 1 wrong |

Each finding, with both labels and reasons: [`labels.json`](labels.json). Raw results: [`results.json`](results.json).

## Limits
Merged pull requests only. Static checks only. Labeller 1 built Witness; labeller 2 is a model, not a person. An
agent signature doesn't prove no human edited the pull request. Fixes made after seeing this are measured on a new
sample, not this one.
