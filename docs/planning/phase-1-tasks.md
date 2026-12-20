# Phase 1 — task list and acceptance criteria

**Date:** 2026-12-19 · **Status:** authorized · **Branch:** `engineering-delivery-intelligence`

Phase 1 is the MVP: a briefing worth reading at 08:00. It ends with a report and a stop;
Phase 2 begins on explicit approval.

**Objective.** Turn the persisted release graph into an answer to seven questions — what
we committed to, how it is progressing, what changed since a baseline, what threatens
delivery, what is blocked, where attention is needed, and how much of that we can
actually see.

Phase 0 established the facts. Phase 1 is the first phase permitted to draw conclusions
from them, and every conclusion must carry its evidence and its confidence.

---

## Rules that bind every task

Phase 0's seven rules carry forward unchanged. Five more apply here because Phase 1 is
the first phase that asserts anything:

1. **A conclusion states its evidence.** Every finding names the rows it was derived
   from, its provenance and its confidence. A prose-derived dependency and a declared
   link are not the same claim and never render alike.
2. **Insufficient history is an output, not a suppression.** A rule that needs more
   collections than exist reports `insufficient-history` and says how many it needs.
   Hiding it would hide that the question is not yet answerable.
3. **A failed or partial collection never resolves a finding and never retires scope.**
   Resolution is detected by observed absence, and an unobserved subject is
   `unobservable`, not resolved.
4. **Aggregate only, never individual.** No per-person throughput, no commit counts, no
   lines of code, and no capacity or utilization inferred from assigned issue counts.
   Unassigned work is a data-quality signal and nothing more. A rule that violates this
   is rejected at load, not in review.
5. **No forecast.** No projected dates, no velocity extrapolation, no burn-down, no
   partial credit. Phase 1 reports what has happened and what is true now.

---

## Tasks

### P1-1 — Hierarchical progress rollups

Count-based progress from the release root to the leaves, over the graph already stored.

**Acceptance criteria**

- Aggregation runs over the full hierarchy — release → Jira epic → child → GitHub epic →
  sub-issue — and the buckets sum to the total **at every level**. A property test
  asserts the reconciliation, not one example.
- The three-state `ratio()` from `jgr/metrics.py` is preserved exactly:
  `UNKNOWN` / `OBSERVED` / `NOT_APPLICABLE`, each with its reason.
- Every percentage is rendered with its denominator and its declared methodology.
  Methodology is `count-based`; estimate-based reports **unavailable**, never `0`.
- Completion states stay distinct: `completed`, `not-planned`, `no-reason-recorded`,
  `open`, `reopened`, `unreadable`. Closing as not planned is not completion.
- An unreachable subtree moves its items into `unknown` and the totals still reconcile.
- A work-type dimension is derived from configured labels, issue type and repository.
  An item matching no rule is `unclassified`, never silently bucketed.

### P1-2 — Change detection against a named baseline

**Acceptance criteria**

- Baselines are named and selectable: previous run, yesterday, 7 days, a pinned date,
  first observation of the release. An unavailable baseline is named as unavailable.
- **With one run only, the report says there is no baseline yet** rather than presenting
  the whole release as new.
- Change kinds are typed and distinct: `added`, `removed`, `content-changed`,
  `status-changed`, `reassigned`, `reprioritized`, `fix-version-changed`,
  `parent-changed`, `reopened`, `access-lost`, `access-restored`.
- **An item leaving the release is scope change, never completion.** Asserted directly.
- An item that became unreadable between runs is `access-lost`, not `removed`.
- A materiality threshold comes from config; immaterial changes are counted but do not
  drive notification.
- The baseline run's completeness is carried into the comparison: a diff against a
  partial baseline says so.

### P1-3 — Deterministic rule engine, basic rules only

Rules declared in configuration and evaluated as predicates over the store. Adding a rule
is a config change, not a code change.

*Qualified during implementation.* A rule names a **predicate the package implements**
and supplies its parameters; it is not an expression language. Retuning, scoping,
disabling and duplicating a rule are configuration changes, which is the part of the
criterion that matters operationally. Asking a question of a new *shape* is a predicate
and its test. The alternative — a JSON expression language — is code in a costume:
unreviewed, untested, and able to express exactly the claims the vocabulary in
`edi/model.py` exists to keep out. A rule that cannot fire is worse than no rule, so an
unknown predicate is refused at load rather than silently never matching.

**Acceptance criteria**

- A rule schema with id, category, severity, confidence basis, predicate, owner and
  recommended action. **A rule missing an owner or an action is rejected at load.**
- A `rules_version` is stamped on every finding; changing a rule invalidates affected
  findings rather than silently reinterpreting them.
- The prohibited-rule guard rejects, at load, any rule deriving capacity, utilization,
  individual performance, commit counts or lines of code.
- The starting rule set is authored in config and covers: upstream milestone due after
  the release milestone; committed epic with no upstream mapping *and* no observable
  execution; work item with no assignee; committed item with no estimate; two status
  fields disagreeing; item open and unchanged for N days; item added to or removed from
  the release since baseline.
- **Missing estimates remain planning confidence, not schedule risk.** **Zero merged PRs
  is reported as an execution signal, not asserted as a risk.**
- Every history-dependent rule reports `insufficient-history` with the number of
  collections it needs, until it has them.

### P1-4 — Finding lifecycle

**Acceptance criteria**

- Identity is `sha256(rule_id + subject_id + variant)`; `risk_finding` (identity) is
  separate from `risk_observation` (per-run sighting). *Amended during P1-3:* the variant
  was added because one rule legitimately reports several flavours of its condition in a
  single run — one hit per access state, per gap reason, per contradicted child — and
  without it they collapse onto one identity and all but one is lost.
- Re-running produces **no duplicate finding** and an increased duration open.
- States: `open`, `acknowledged`, `resolved`, `reopened`, `unobservable`. A resolved
  finding that recurs reuses its original id and records the reopen.
- Resolution is detected by **observed** absence. A finding whose subject was unreachable
  this run becomes `unobservable` and keeps its duration; it is never resolved.
- A `failed` run resolves nothing at all. Asserted directly.

*Decided during implementation.*

- **A reopened finding restarts its duration and keeps its `first_run_id`.** The two
  columns answer different questions: `first_run_id` is the run that opened the finding
  the first time ever, `opened_at` is the start of the current spell. P1-6 ranks by
  severity × duration open, and a problem fixed in March that recurred in November has
  not been open since March.
- **A rule redefined since the last run restarts its findings' durations too**, for the
  same reason and without forking the identity. The finding id survives — same subject,
  same question — but "open for 40 days" must not be a claim about a rule that did not
  exist for 39 of them. This is what "changing a rule invalidates affected findings"
  (P1-3) amounts to for a finding that is still being detected.
- **A finding about an item removed from the release can never resolve.** Its subject
  stops being readable, so the third resolution condition fails and it parks at
  `unobservable` indefinitely. This is correct — scope removal is not completion, the
  same refusal `edi/compare.py` makes about `removed` — but such findings accumulate,
  and P1-6's ranking has to account for them rather than letting a long-parked finding
  outrank a live one on duration alone.
- **`acknowledged` is unreachable in this build.** There is no `edi acknowledge` verb.
  The transition is implemented so that when one is added, the next morning's collection
  cannot silently revert a finding somebody has accepted and put it back at the top of
  the briefing.
- **One shared evaluation, in `edi/assess.py`.** `edi collect` advances the lifecycle and
  `edi report` renders; both need the same answer to "what did this run find", and two
  independent evaluations of one run is a way for the stored state and the printed page
  to disagree. `report` reads the lifecycle and never moves it, so rendering a run twice
  cannot age a finding, and rendering an older run shows that run's durations.

### P1-5 — Observable blockers

What is blocked, on what, and how confident we are. Transitive chains and cross-team
attribution are Phase 2.

**Acceptance criteria**

- Dependency edges are normalized from three sources with distinct provenance: declared
  Jira issue links, GitHub body references, and free-text blocked fields.
- Confidence follows provenance. **A prose-derived dependency is never presented with the
  same confidence as a declared link**, and the report distinguishes *declared blocked*
  from *mentioned as blocked*.
- An unresolvable dependency target is recorded with the raw reference and marked
  unresolved, not dropped.
- No blocker is inferred from a title. The Phase 0 ban on fuzzy matching holds.

*Decided during implementation.*

- **One finding per blocked item, not per blockage.** Three blockers on one epic is one
  thing for somebody to deal with; three findings would outrank a worse problem by
  arithmetic alone once P1-6 ranks them. The finding names every reference it is waiting
  on, and its variant is the *strongest* provenance behind the blockage — an item with a
  declared link and a prose mention is a declared blockage.
- **Confidence is mapped by variant as a basis, not a level.** A rule's new
  `confidenceByVariant` names an entry in `catalog.CONFIDENCE_BASIS` — the one table
  translating "what this rests on" into "how much to believe it" — rather than naming a
  level directly, which would let configuration claim high confidence for an observed
  absence. Both variant maps are now validated at load time; before this, a typo in
  `severityByVariant` fell through to the rule default silently.
- **An all-unknown blockage gets a different sentence.** An item waiting only on things
  this run could not read is reported as *may be blocked by N item(s) this run could not
  read*, never as waiting on unfinished work. The second is a claim about work nobody
  looked at.
- **`tally.item_label` is the single naming rule** — a Jira key, or `repo#number` — and
  the predicate delegates to it, because an item that prints two ways across a report
  reads as two items. `rules.Context.blockers` is the same `tally.blockers` call the
  report renders from, so a rule cannot disagree with the blockers section about what is
  waiting.
- **`tally.blockers` exports `byItem` as well as `items`.** The per-item CSV needs a
  `blocked_by` cell for contributing work too — a blank cell reads as "nothing is in the
  way" — while the prose lists stay direct-scope only. `render.cross_check` compares the
  two against each other rather than counting twice.

### P1-6 — Management focus areas

A view over the findings table, not a subsystem.

**Acceptance criteria**

- Top N findings ranked by severity × duration open, each with why it matters and the
  next step.
- Each is tagged **decision** (the director must choose) or **task** (a team already owns
  it). The distinction is explicit, not implied by wording.
- When nothing material changed, the briefing is still written and says so.
- **Focus areas live in the database and the report and never become Jira issues.** Hard
  constraint 1 holds; no code path reaches a Jira write.

*Decided during implementation.*

- **Nothing is stored.** The criterion says focus areas live in the database; what lives
  there is the findings they rank. A second stored copy is a thing that can disagree with
  the findings it came from, and it would be the copy somebody quotes. `focus.build`
  derives the list from `report["findings"]` and `lifecycle.carried` every time, and
  `cross_check` proves no area names a finding the report does not already contain.
- **Severity × *band*, not × days.** A continuous product lets a trivial finding nobody
  closed outrank a critical one detected this morning. Four bands (<7, 7, 14, 28 days) at
  ×1–×4 against severities that double: age can lift a finding past the severity below it
  and never past two. `severityWeight`, `ageFactor` and `ageBand` are all on the entry, so
  `cross_check` re-derives the weight rather than trusting it.
- **A parked finding is pinned to the lowest band**, which is what P1-4 flagged: findings
  about items removed from the release can never resolve, and on duration alone they would
  own the top of the list. It is still listed — dropping it is how a collection failure
  reads as a quiet week — and it loses a tie to a live finding.
- **The decision/task tag is a declared, validated rule field**, resolved from the current
  rule set at render time rather than frozen onto the finding. Retagging a rule retags its
  open findings. Omitted means `task`, the quieter of the two; a misspelling is refused at
  load with its JSON path rather than defaulting silently; every shipped rule declares its
  own, enforced by a test.
- **`reporting.focusAreas` is a limit, not a threshold.** Zero is legitimate and the
  section still reports how many findings were ranked. The three ways the list can be
  empty get three different sentences, because only one of them is good news.

### P1-7 — The daily briefing

**Acceptance criteria**

- Markdown and HTML from one tally, cross-checked by the extended `render.cross_check`.
  A disagreement fails the run; it is not a warning.
- Sections in a fixed order, with observable progress, change, risk, blockers, focus and
  data confidence kept separate. **No composite score.**
- An executive summary with a word budget, where every claim traces to a stored row.
- JSON and CSV exports with a documented schema.
- Files written `0600`; reports carry issue titles.
- **The briefing is complete and useful with no assessor configured** — nothing in
  Phase 1 calls a model.

*Decided during implementation.*

- **The briefing is a projection of the report, not a second read of the store.**
  `briefing.build` takes an assembled report and reads numbers out of it; it has no
  database handle and performs no arithmetic. That is what makes "from one tally"
  structural rather than a thing to be careful about, and it is also why the briefing
  needs no assessor: there is nothing in it to infer.
- **A claim reads its numbers through its own source path.** Each summary claim carries a
  dotted path — `tally.blockers`, `rules.counts` — and `_at` resolves it as the sentence
  is written, so a renamed block fails the build with the path in the message instead of
  reaching the page. The summary is built before the sections for the same reason: the
  failure should name the claim, not whichever section happened to read that block first.
- **The budget drops whole claims and names them.** Six candidate claims in priority
  order, cut at 120 words, with everything after the first that does not fit reported by
  key in the note and in every format. A truncated sentence is a truncated number.
- **A section has lines or one sentence saying why not — never neither.** `_section`
  raises rather than returning a heading with nothing under it, because a blank section
  reads as good news. This is what makes "nothing material changed" a written statement
  in both the summary and section 2 rather than an absence, and it keeps *nothing is
  compared* (no baseline) distinct from *nothing moved*.
- **Four formats, its own `cross_check`.** The briefing's text is built once as data and
  the renderers only lay it out, so the check can assert every claim and every line
  verbatim in both prose formats, the JSON equal to the structure the others came from,
  and one CSV row per line in order. `assemble.write_rendered` is now shared, so the
  briefing cannot be written with different permissions than the report.
- **`edi brief` writes `<run-id>-briefing.*` beside the report** and exits on the
  collection's completeness exactly as `edi report` does. A briefing from a partial run
  leads with that fact and is still worth reading; a scheduled job still needs the code.

### P1-8 — Store and schema changes

**Acceptance criteria**

- Schema version 2 with a tested migration from version 1 that preserves every existing
  row.
- New tables for findings, observations and dependency edges, each with the vocabulary
  constraints the Phase 0 tables use.
- A version-1 database opened by this build migrates; a version-3 database is refused
  rather than misread.

*Decided during implementation.*

- **Most of this task was done by P1-3 and P1-5 as they needed it**, which is the right
  order — a schema change made ahead of the code that writes to it is a guess. `risk_finding`,
  `risk_observation`, `dependency` and `dependency_observation` arrived with the lifecycle
  and the blocker work; `SCHEMA_VERSION` is 2, `_v1_to_v2` adds the six raw columns the
  rollup reads and carries the v1 `finding` table across into `risk_finding`, and a
  database at a version this build does not understand raises `SchemaTooNew` rather than
  reading newer rows with older assumptions.
- **The gap was the vocabulary checks, and it was on the sighting.** The finding row
  checked its state, severity and category; its `confidence` and the whole
  `risk_observation` row went in unchecked. That is the quietest failure available here:
  a misspelled `unobservable` stores, counts, and is skipped by every reader looking for
  a known state — so a parked finding reads as a resolved one, which is the exact
  substitution P1-4 exists to prevent. Both are `_checked` now, with tests.
- **The checks live in the writer, not in `CHECK` constraints.** The Phase 0 tables do
  the same. A `CHECK` would have to repeat each vocabulary in SQL, and the copy in the
  schema of a database written last month is the one that cannot be updated when
  `edi/model.py` changes. The one `CHECK` in the DDL — an `upstream_mapping` is never an
  inference — is there because it is a hard constraint rather than a vocabulary.

---

## Definition of done for Phase 1

- `python3 -m unittest discover -s tests` passes, all 464 existing tests included.
- New tests cover every acceptance criterion above, offline, against synthetic fixtures.
- Two collections against fixtures produce a briefing with a real baseline comparison;
  one collection produces a briefing that says there is no baseline yet.
- A live run has been attempted if an authorized credential exists; if not, that is
  stated plainly rather than implied.
- The end-of-phase report is delivered: implementation summary; files added and modified;
  architectural decisions; test results; demonstrated CLI usage; sample briefing; live
  validation results or their absence; known limitations; remaining blockers; recommended
  Phase 2 sequence.

**Then stop.**

---

## Carried-over blockers

Neither blocks Phase 1 development, which proceeds against synthetic fixtures per the
standing instruction that credential provisioning must not block the core components.
Both block the *first live run*.

| | Needs |
| --- | --- |
| A Jira credential on this machine | A conscious acceptance, or a provisioned read-only service account |
| The real seed JQL for the target release | Actual projects, fix version, dependency labels, and whether contributing work carries the fix version |
