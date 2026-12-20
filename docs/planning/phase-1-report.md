# Phase 1 — completion report

**Date:** 2026-12-19 · **Branch:** `engineering-delivery-intelligence` · **Status:** complete, committed and pushed to the branch; not merged

Phase 1 is done against every acceptance criterion in `phase-1-tasks.md`. The eight tasks
are implemented, tested offline against synthetic fixtures, and committed as eight signed
commits on the branch. Nothing is merged to `main`, no job is scheduled, and **no run has
been made against a real Jira or a real GitHub** — see §7, which is the one part of the
definition of done that could not be met.

Phase 2 has not been started and is not authorized.

---

## 1. Implementation summary

Phase 0 established what is true. Phase 1 is the first phase permitted to draw conclusions
from it, and the whole of this phase is about making each conclusion carry its evidence,
its confidence, and an honest account of what it could not see.

```
edi validate --config <file>    # check a release config; writes nothing
edi collect  --config <file>    # one run, persisted atomically, lifecycle advanced
edi report   --config <file>    # the full report, four formats from one tally
edi brief    --config <file>    # the same run in six sections and a word budget   (new)
edi runs     --config <file>    # what has been collected, and how completely
```

| Task | Delivered |
| --- | --- |
| P1-1 Hierarchical rollups | `edi/report/rollup.py` — release → epic → child → upstream, buckets reconciling at every level, `unknown` absorbing unreachable subtrees, estimate-based progress **unavailable** rather than `0` |
| P1-2 Change detection | `edi/compare.py` — named baselines, eleven typed change kinds, `removed` never read as completion, `access-lost` never read as `removed`, a partial baseline declared in the diff |
| P1-3 Rule engine | `edi/rules/` — twelve shipped rules over twelve named predicates, schema-validated at load, owner and action mandatory, prohibited-rule guard, `unobservable` and `insufficient-history` reported by name |
| P1-4 Finding lifecycle | `edi/lifecycle.py` + `edi/assess.py` — identity across runs, five states, resolution only when the run was entitled to conclude it |
| P1-5 Observable blockers | `edi/depend.py` — three provenances on one confidence ladder, declared blocked kept distinct from mentioned as blocked, unresolved targets retained |
| P1-6 Management focus | `edi/report/focus.py` — severity × age band, decision/task declared per rule, parked findings pinned low, nothing stored |
| P1-7 Daily briefing | `edi/report/briefing.py` + `edi brief` — six sections, a 120-word summary, four cross-checked formats |
| P1-8 Store and schema | `edi/store/` — schema version 2, tested v1 migration, four new tables, vocabulary checks on every value that arrives as data |

### The four decisions that carry the most weight

**A rule is a named predicate plus parameters, not an expression language.** Retuning a
threshold, scoping a rule to one project, disabling it or duplicating it are configuration
changes. Asking a question of a new *shape* is a predicate and its test. The alternative —
a JSON expression language — is code in a costume: unreviewed, untested, and able to
express exactly the claims the vocabulary in `edi/model.py` exists to keep out. An unknown
predicate is refused at load, because a rule that silently never matches reads exactly
like a rule that passed.

**A finding resolves only when the run was entitled to conclude it.** Complete collection,
rule actually evaluated, subject actually readable. Anything less is `unobservable`, which
keeps the duration and keeps the finding on the books. This is the single rule that stops
a failed collection from reading as a good week, and it is enforced in `edi/lifecycle.py`
rather than described in prose.

**The briefing is a projection of the report, not a second read of the store.**
`briefing.build` takes an assembled report and reads numbers out of it; it holds no
database handle and does no arithmetic of its own. That is what makes "every format from
one tally" structural rather than a thing to be careful about — and it is why nothing in
Phase 1 needs a model, because there is nothing left in the briefing to infer.

**Three sections, no score.** Observable progress, delivery risk and data confidence stay
separate in every format, and a test scans all four renderings for the phrases that would
indicate otherwise. A composite number would be the one thing anybody quotes, and it would
average a 403 together with a slipped epic.

---

## 2. Files added and modified

### Added — package (3,853 lines)

```
edi/compare.py                                        399
edi/depend.py                                         404
edi/lifecycle.py                                      339
edi/assess.py                                          81
edi/rules/__init__.py  catalog.py  engine.py  predicates.py   55 / 429 / 210 / 526
edi/rules/default_rules.json                          195
edi/report/rollup.py                                  443
edi/report/focus.py                                   179
edi/report/briefing.py                                593
```

### Added — tests and fixtures (3,867 lines)

```
tests/test_edi_rules.py        809      tests/test_edi_depend.py      703
tests/test_edi_lifecycle.py    606      tests/test_edi_compare.py     519
tests/test_edi_rollup.py       414      tests/test_edi_briefing.py    333
tests/test_edi_focus.py        308      tests/schema_v1.py            175
```

### Modified

`edi/model.py` (the Phase 1 vocabularies), `edi/store/schema.py` and `edi/store/db.py`
(schema v2, four tables, the migration), `edi/collect.py`, `edi/traverse.py`,
`edi/evidence.py`, `edi/config.py`, `edi/errors.py`, `edi/sources/github.py`, `edi/_jgr.py`,
`edi/cli.py`, the five modules under `edi/report/`, `tests/fakejira.py`,
`tests/make_edi_sample.py`, `tests/test_edi_store.py`, `tests/test_edi_report.py`,
`tests/test_edi_cli.py`, `examples/edi-sample-report.md`, plus `CLAUDE.md` and
`docs/edi-operations.md`.

New: `examples/edi-sample-briefing.md`, `docs/planning/phase-1-tasks.md`, this report.

Across the eight commits: **28 package files changed, +6,129 / −388**, and **13 test files
changed, +4,331 / −31**. No new dependency, no new credential, no build step.

---

## 3. Architectural decisions

Recorded per task under *Decided during implementation* in `phase-1-tasks.md`. The ones
that would be expensive to reverse later:

| | Decision |
| --- | --- |
| Rules | A declarative registry of named predicates; a predicate names a **variant** and never picks a severity, so severity and confidence basis live entirely in configuration |
| Findings | Identity is `sha256(rule_id + subject_id + variant)`; the variant is in the hash because one rule legitimately reports several flavours in one run |
| Durations | A reopened finding, and a finding whose rule was redefined, restart their duration and keep their first run id |
| Blockers | One finding per blocked item, not per blockage, so three blockers do not outrank a worse problem by arithmetic |
| Confidence | Mapped from a **basis** (what the claim rests on), never named directly by configuration |
| Focus | Derived every time, never stored; severity × age *band*, so age lifts a finding past one severity and never two |
| Attention | `decision` / `task` is a declared, validated rule field resolved at render time, never guessed from the wording of a title |
| Briefing | A projection of the report; each claim carries the dotted source path it reads through, so a renamed block fails the build instead of reaching the page |
| Assessment | One shared evaluation in `edi/assess.py`, so the stored lifecycle and the printed page cannot disagree about what a run found |
| Storage | Vocabulary checks live in the writer, not in SQL `CHECK` constraints — a copy of a vocabulary frozen into an old database is the copy that cannot be updated |

---

## 4. Test results

```
$ python3 -m unittest discover -s tests
Ran 777 tests in 88.0s
OK
```

| Suite | Tests | |
| --- | --- | --- |
| Pre-existing skill tests | 192 | unchanged |
| `test_edi_sources` | 73 | |
| `test_edi_graph` | 51 | |
| `test_edi_store` | 80 | +11 |
| `test_edi_report` | 55 | +6 |
| `test_edi_cli` | 34 | +4 |
| `test_edi_rules` | 75 | new |
| `test_edi_depend` | 68 | new |
| `test_edi_lifecycle` | 40 | new |
| `test_edi_compare` | 40 | new |
| `test_edi_rollup` | 30 | new |
| `test_edi_briefing` | 21 | new |
| `test_edi_focus` | 18 | new |
| **Total** | **777** | **+313 over Phase 0's 464** |

Every test runs offline against synthetic fixtures, through the same three fakes Phase 0
established. Every key, org, repository and person in a committed fixture is invented.

Tests that exist because a constraint does:

- `test_a_failed_run_resolves_nothing_at_all`, `test_a_partial_run_resolves_nothing_at_all`
  and `test_absence_resolves_only_when_the_run_was_entitled_to_look`
- `test_scope_leaving_is_never_reported_as_completion`
- `test_an_item_that_went_unreadable_is_access_lost_not_removed`
- `test_a_prose_blockage_is_never_the_same_claim_as_a_declared_one`
- `test_an_unknown_predicate_is_an_error_and_not_a_rule_that_never_fires`
- `test_a_rule_deriving_capacity_is_refused` and
  `test_a_rule_measuring_an_individual_is_refused`
- `test_a_misspelled_observation_state_is_refused_not_stored`
- `test_there_is_no_composite_score_in_any_format`
- `test_a_claim_whose_source_is_missing_is_refused_at_build`
- `test_the_briefing_never_reaches_jira`
- `test_no_fuzzy_matching_exists_in_the_package` — still scanning, now over four more
  modules

### What regenerating the sample found this phase

Phase 0 recorded that rendering a realistic release finds interactions a fixture suite
does not. It held again: building the sample briefing surfaced that a claim could read a
report block directly and crash with a `KeyError` before its own source check ran, which
would have made a renamed block fail in whichever section happened to touch it first
rather than at the claim that named it. The fix is structural — every claim now obtains
its values *through* `_at(report, source)`, and the summary is built before the sections.

---

## 5. Demonstrated CLI usage

Against a database seeded from the committed synthetic world — two collections, a day
apart. No credential was used and no network call was made.

```
$ python3 -m edi runs --config config/releases/example-3.7.json --db …/delivery.db
run                          started                completeness  observed  unreachable  gaps
run-20261219T090000Z-demo    2026-12-19T09:00:00Z   partial             14            0     1
run-20261218T090000Z-demo    2026-12-18T09:00:00Z   partial             14            0     1
→ exit 0
```

```
$ python3 -m edi brief --config … --db …/delivery.db --out …/reports
csv       …/reports/run-20261219T090000Z-demo-briefing.csv
html      …/reports/run-20261219T090000Z-demo-briefing.html
json      …/reports/run-20261219T090000Z-demo-briefing.json
markdown  …/reports/run-20261219T090000Z-demo-briefing.md
→ exit 1
```

Exit `1` is the collection's completeness, not a failure of the command: the run was
partial, so a scheduled job can tell a floor from a total without parsing the output. Both
commands write one set of files per run id:

```
-rw-------  run-20261219T090000Z-demo.md .html .json .csv
-rw-------  run-20261219T090000Z-demo-briefing.md .html .json .csv
```

The second collection has a baseline and says what moved:

> 4 material change(s) since the baseline, of 5 recorded.

The first stored run has none, and says that instead:

> Nothing is compared: there is no baseline run to compare against, so no change is
> claimed either way.

That pair is the definition-of-done item about one collection versus two, demonstrated
through the CLI rather than only in tests.

---

## 6. Sample briefing

`examples/edi-sample-briefing.md`, generated by `python3 tests/make_edi_sample.py` from
the same synthetic run as `examples/edi-sample-report.md`, so the two cannot disagree
about a number. Six sections, in this order, always:

```
## In brief                        6 claims, 93 words against a budget of 120
## 1. What the data shows          progress, count-based, with denominators
## 2. What changed                 typed changes against a named baseline
## 3. What is at risk              findings, with rules that could not run named
## 4. What is blocked              declared vs mentioned, kept apart
## 5. Where to look first          ranked findings, each tagged decision or task
## 6. How much of this to believe  freshness, gaps, lifecycle, unobservable rules
```

Four lines from it worth reading as a statement of what this phase built:

> This run was partial: 1 gap(s), 0 item(s) unreachable. Counts below are a floor, not a
> total.

> Not assessed — seen at the baseline, not observed by this run, and not reported as
> removed: RHOAIENG-1280.

> RHOAIENG-1260 is mentioned as blocked by jira:PLATFORM-999 (unresolved — not collected
> by this run) — unknown, target status unknown, low confidence from jira-text.

> merged-upstream-work: unobservable — pull requests are not collected by this build, so
> no count of merged work exists. A zero here would be an artefact of the collector, not
> an observation about the release.

---

## 7. Live validation

**None was performed, and none could be.** There is no Jira credential on this machine and
one has not been requested, per the standing instruction not to provision credentials
without approval. Every number in this report, in both samples and in all 777 tests comes
from synthetic fixtures.

What that leaves unverified, stated plainly rather than implied:

- **Field mapping against a real Jira.** Status categories, the story-point custom field
  id, issue-link type names, remote-link shapes and the dependency-label convention are
  modelled on the real system's documented shapes but have never been read from it. The
  first live run should be expected to need config adjustment, not to produce a clean
  report.
- **Rule thresholds.** Fourteen days of staleness, the materiality threshold, the
  focus-area limit and the severity assignments are plausible defaults, not calibrated
  ones. They are configuration, so calibration is a config change.
- **Scale.** The traversal ceilings have been exercised against fixtures of a few dozen
  nodes, not against a release of several hundred issues across multiple projects. Nothing
  here is known to be slow; nothing here is known to be fast either.
- **Permissions in practice.** EDI refuses to write by its own code. Whether the
  credential it is eventually given is *also* read-only is a separate guarantee that has
  not been obtained.

---

## 8. Known limitations

1. **The Jira client speaks Cloud only.** Every path is `/rest/api/3/…` and search uses
   Cloud's token-paginated `/rest/api/3/search/jql`. A Data Center or Server site serves
   `/rest/api/2/` with `startAt` pagination, so a run against one collects nothing and
   exits `3` — correct behaviour about a system it cannot read, but not a live test.
   Adding the dialect is contained: the path prefix, the pagination form, and fake
   transport coverage for both. Nothing downstream is affected, because `collect._text`
   already reads a plain-string description as well as a Cloud ADF tree. Documented in
   `docs/edi-operations.md` §2, and a prerequisite to the calibration run in §10 if the
   target site turns out to be Data Center.
2. **No pull requests or CI.** EDI collects issues and sub-issues. `merged-upstream-work`
   is therefore permanently `unobservable` in this build, and says so by name rather than
   reporting zero merged PRs. Execution evidence is issue-level only.
3. **`acknowledged` is unreachable.** There is no `edi acknowledge` verb. The state exists
   so that when one is added, the next morning's collection cannot silently revert a
   finding somebody has accepted.
4. **No transition history.** Everything is derived from snapshots taken at collection
   time, so "in progress for 11 days" means "unchanged across collections", not "entered
   that status 11 days ago". Time-in-status and cycle time need Phase 2's backfill.
5. **No forecasting, by design.** No velocity, no burn-down, no projected dates, no
   partial credit.
6. **Estimate-based progress is unavailable**, not zero, and will stay that way until a
   release is found where estimates are populated enough to be worth reporting.
7. **One release per database, one baseline per report.** No portfolio view across
   releases and no multi-baseline comparison.
8. **Dependency chains are one hop.** Transitive blockage and cross-team attribution are
   Phase 2.
9. **The word budget is a module constant**, not per-release configuration. It has not
   needed to be configurable yet, and a second knob nobody turns is a knob that drifts.
10. **A finding about an item removed from the release never resolves.** It parks at
   `unobservable` indefinitely, pinned to the lowest focus band. That is correct — scope
   removal is not completion — but such findings accumulate, and there is currently no way
   to retire one.
11. **No scheduling installed.** `docs/edi-operations.md` documents how; nothing is
    running.

---

## 9. Remaining blockers

Unchanged from the end of Phase 0. Neither blocked Phase 1, both block the first live run.

| | Needs |
| --- | --- |
| A Jira credential on this machine | A conscious acceptance of a personal token, or a provisioned read-only service account |
| The real seed JQL for the target release | Actual projects, fix version, dependency labels, and whether contributing work carries the fix version |

The repository decision that was outstanding here has been taken: the branch is pushed to
the public origin, with every signed commit on it. Nothing in them contains a real key,
title, org or person — that is enforced by test and by convention, and was re-checked
against the tracked file set before the push. The branch is not merged to `main`.

---

## 10. Recommended Phase 2 sequence

The roadmap puts transition history first, and that is still right, but **one thing should
come before any of it**: a live run against the real release, with the config calibrated
from what it returns. Phase 1 is a well-tested instrument that has never been pointed at
anything. Every estimate of Phase 2's value depends on what the first real collection
shows, and some of Phase 2 may turn out to be unnecessary or differently shaped.

1. **Calibration run (days, not weeks).** One credential, the real seed JQL, `edi collect`,
   `edi brief`. Fix the field mappings, tune the thresholds, and record what the report got
   wrong. This is where the remaining acceptance risk actually lives.
2. **Daily collection for two weeks, unattended.** Change detection and finding durations
   are only meaningful against accumulated history, and two weeks is the smallest sample
   that shows whether the morning briefing is worth reading. No new code.
3. **Epic 2.1 — transition history backfill.** The prerequisite for everything else in
   Phase 2, and the thing that turns "unchanged since the last collection" into "entered
   this status on the 4th".
4. **Epic 2.4 — throughput and cycle time**, aggregate only, once 2.1 exists.
5. **Epic 2.3 — transitive dependency chains and cross-team attribution**, building on the
   one-hop edges Phase 1 already stores with provenance.
6. **Epic 2.2 — the advanced risk lifecycle**, last, because its rules are mostly
   history-dependent and would spend this whole phase reporting
   `insufficient-history` otherwise.

Phase 3 (scale and deployment) and Phase 4 (the optional AI layer) remain unscoped and
unauthorized. Nothing in Phase 1 assumes either will happen.

**Stopping here, per the phase plan.**
