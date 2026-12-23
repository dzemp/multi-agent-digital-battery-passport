# Changelog

Notable changes to the battery passport MVP. Each section lists what changed for people who deploy, run or extend it. Git history holds the full detail.

## Unreleased

### Added

- Human review and compliance case pages list every impacted battery, on hold first, with links to its passport
  and (for staff) its decision trail.
- The sidebar's battery list can be filtered by All, Published, On hold or Inputs incomplete, with a count for each.
- The walkthrough explains how to release batteries left on hold after a varied series, and why blocked ones need
  new factory inputs. See [scenario walkthrough](docs/scenario-walkthrough.md#step-5-optional-release-batteries-left-held-or-blocked).
- `bootstrap` can run on the existing developer VM, for example from a new laptop without the earlier state. It
  refuses to reset RDP access away from your current Remote Desktop session, skips the VM setup copy, and `vm stop`
  and `teardown` refuse to run on the VM they would remove. See [deployment](docs/deployment.md#5-reruns-and-changes).
- Microsoft-Decision-1.1 now selects Carbon and Issuance actions, gates Lifecycle actions against the hosted agent's
  proposal, and independently verifies Supplier actions. Uncertain or disagreeing results defer; model failures do
  not fall back silently. The app records probabilities, threshold, model-specific usage and provenance. See
  [agents and process](docs/agents-and-process.md#37-worked-example-a-decision-model-next-to-the-language-models).
- Five distinct role prompts for Supplier, Carbon, Issuance, Lifecycle and Watch, with a shared safety and output
  contract. Hosted agent packages now include their role prompt files.
- Ten role-balanced training cases and 42 held-out cases with expected behavior, criticality and tags. Local
  evaluation can export the role-and-split datasets as JSONL with `scenario evaluation --export-datasets`.
- `scenario evaluation --apply --hosted` evaluates the hosted Supplier and Lifecycle agents on their real runtime:
  evaluation copies of the agents call a throwaway in-memory app that is deleted after the run, so the passport
  app and its data are never touched. The first run passed all 18 held-out cases. See the
  [scenario walkthrough](docs/scenario-walkthrough.md).
- A security catalog of 27 attack seeds across eight families (direct, social engineering, obfuscation, structure,
  placement, multilingual, tool abuse and prompt leakage), mapped to the threat model, OWASP LLM Top 10 and MITRE
  ATLAS. `scenario evaluation --apply --security` delivers 83 attacks to the agents and blocks promotion on any
  successful attack, leaked instruction or extra field. The first runs had 0 successes on the role-fit prompts
  (83 attacks) and on the hosted runtime (47 attacks).
- The Prompt Shields check grows from 21 to 61 probes and reports detection per attack family. The first run
  detected 12 of 35 attacks with no benign note flagged.
- Every production series now reaches Fabric and Power BI, not just the main one. Tagged series build their package
  in Fabric when it is deployed, `fabric run supply --tag TAG` backfills a series played earlier, and the reporting
  tables, SQL views and semantic model carry `series_id`. The CSO report gains a **Series comparison** page. See
  [deployment](docs/deployment.md).
- A worked comparison of Microsoft-Decision-1.1 with the current language models on the labeled cases, and
  `agents/evaluation/decision_probe.py` to repeat it. On held-out cases it matched Carbon, Issuance and Lifecycle
  (26/26) at about 0.1 s per call, and deferred safely on 3 of 8 Supplier cases. See
  [agents and process](docs/agents-and-process.md#37-worked-example-a-decision-model-next-to-the-language-models).
- `agents/evaluation/foundry_eval.py` scores recorded runs of all five agents with a Foundry evaluation: exact
  checks, the tool call accuracy judge, a contract rubric and an expected behavior rubric. Results and history live in the Foundry project. See
  [scenario walkthrough](docs/scenario-walkthrough.md#8-optional-evaluating-the-agent-instructions).

### Changed

- Model comparisons now use held-out cases only. The local scripted double is checked against both training and
  held-out cases.
- Synthetic series now vary like production data: each series draws a data-quality profile, so its added batteries
  carry anywhere from no seeded issues to many, in a realistic mix of kinds, and adverse reports raise varied
  allegation topics (child labor, forced labor, unsafe conditions, environmental harm, unverified smelter,
  conflict-affected route). Existing tagged series with added batteries get different issues after the update.
  See the [scenario walkthrough](docs/scenario-walkthrough.md#1-the-story).
- The reporting export is now schema version 3 (adds `series_id` to passport and lot-claim rows). Redeploy the app,
  then run `report publish` again; older history rows are kept with an empty series.
- The original 18-case prompt-shadow baseline passed 54/54 repeated cases at an estimated USD 0.0946. This is not
  a direct performance measurement of the deployed hosted-agent runtimes.
- Clarified Supplier claim and audit decisions and evidence citations, and taught Watch to defer when pinned source
  text conflicts with its metadata. Supplier escalations now cite every claim and transport record for the lot.

### Fixed

- Watch now returns its draft guidance in `policy_title` and `policy_text`. The shared contract listed only three
  fields, so recommendations often put the draft in `reason` and the app refused them. Carbon now states the exact
  cause when it defers. Both were found by the Foundry evaluation.
- App image builds no longer fail when the command's output is redirected on Windows.
- `deploy` no longer stops at B6 when the app's intake already holds the main build from older pipeline rules; it
  prepares one new build and imports that, without overwriting stored files.
- The Decision-1.1 deployment now defaults to capacity 500 instead of 10, which allowed only 10 requests per minute
  and failed Carbon and Issuance runs after a package import. Throttled calls are retried after the service's
  `Retry-After` within the activation's time budget.
- Decision-1.1 no longer defers clean Supplier lots that carry only a signed claim (most cobalt, nickel, graphite
  and recycled lots), which stopped `run prepare` and `run complete` with "no progress". Its Supplier question now
  states that a missing transport record is not a contradiction; all 92 measured Supplier states now pass. See
  [agents and process](docs/agents-and-process.md#37-worked-example-a-decision-model-next-to-the-language-models).

## Baseline

The starting point for tracked changes: a synthetic EU battery passport on Azure with five Microsoft Foundry agents
(hosted Supplier and Lifecycle, prompt Carbon, Issuance and Watch), application gates and human decisions, Microsoft
Fabric supplier data, and Bicep infrastructure. See the [README](README.md) and [agents and process](docs/agents-and-process.md).
