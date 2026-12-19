# Phase 0 — completion report

**Date:** 2026-12-19 · **Branch:** `engineering-delivery-intelligence` · **Status:** complete, uncommitted

Phase 0 is done against every acceptance criterion in `phase-0-tasks.md`. Nothing is
committed and nothing is scheduled. Phase 1 has not been started and is not authorized.

---

## 1. Implementation summary

`edi/` is a new package beside the skill: a command line that reads Jira over REST and
GitHub over `gh`, persists the release graph to SQLite with observation history, and
renders a data-quality and traceability report in four formats. It asks no model
anything, requires no inference tokens, and does not need Claude Code to run.

```
edi validate --config <file>     # check a release config; writes nothing
edi collect  --config <file>     # one run, persisted atomically
edi report   --config <file>     # markdown + HTML + JSON + CSV from one tally
edi runs     --config <file>     # what has been collected, and how completely
```

The ten tasks and what satisfies them:

| Task | Delivered |
| --- | --- |
| P0-1 Release configuration | `edi/config.py` — multi-seed, multi-project, multi-org by default; optional milestones with `working-target`/`committed` kinds and tolerated unknown dates; every problem reported at once with a JSON path; stable `config_version` hash |
| P0-2 Jira client | `edi/sources/jira.py` — `GET` only, substitutable transport, pagination to completion, `403`/`404`/`429`/transport classified distinctly as gaps rather than absences |
| P0-3 GitHub adapter | `edi/sources/github.py` — wraps the existing `jgr` client unchanged; every subcommand checked against a read allow-list *before* the subprocess starts |
| P0-4 Traversal | `edi/traverse.py` — multi-root, cross-system, configurable depth/breadth/node ceilings, cycles terminate, every ceiling and every refusal recorded as a typed gap |
| P0-5 Relationships | `edi/relate.py` — `kind`/`provenance`/`explicit` on every edge, all parents kept, `derive_tracking_model` over six values with `unknown` legal |
| P0-6 Persistence | `edi/store/` — versioned schema with migrations, append-only state, several runs per day, relationship absence recorded as an observation distinct from `unobservable`, `evidence_hash` over five components |
| P0-7 Collection CLI | `edi/cli.py` — exit codes carry the outcome, one-transaction commit, `--dry-run` writes nothing, no credential printable at any verbosity |
| P0-8 Report | `edi/report/` — `tally` counts once, four renderers, `render.cross_check` refuses to write if they disagree; findings typed and separate from progress |
| P0-9 Freshness | The collection block is built in one place and asserted present in all four formats, CSV included, where it is columns on every row |
| P0-10 Scheduling | `docs/edi-operations.md` §6 — documented only; no job installed |

### The three design decisions that carry the most weight

**One tally, four renderings, cross-checked.** This is the skill's `assemble.cross_check`
pattern extended. Every number in the Markdown, the HTML, the JSON and the CSV comes from
`edi/report/tally.py`; `render.cross_check` then proves the renderings agree — status
counts sum to the scope total, traceability and tracking each sum to direct scope, the
CSV rows re-tally to the headline, every format names the run, and the "risk was not
assessed" sentence survives in each. A disagreement raises instead of writing three
correct files and one wrong one.

**Unobservable is a third state, structurally, not a convention.** A refused read is
never an absence. `Surface(linked, observed, …)` distinguishes *looked and found nothing*
from *could not look*, `collect.unread_surfaces` routes each gap to the half of the item
it actually concerns, a ratio with no observable denominator renders as
`unknown (nothing observable to divide by)`, and a relationship that was not checked is
`unobservable` rather than `absent`. This is the rule that stops a 403 from looking like
scope removal.

**A missing GitHub link is not a defect.** `upstream_status` has four outcomes and only
one is a gap: `mapped`, `unassessable` (no link, but execution is visibly happening in
Jira), `gap` (no link *and* no observable execution anywhere), `unobservable`. The
default output of this system against a release where most epics are tracked in Jira is
therefore a short finding list, not twelve false deficiencies.

---

## 2. Files added and modified

### Added — package (4,991 lines)

```
edi/__init__.py  __main__.py  _jgr.py          21 / 8 / 26
edi/cli.py                                        318
edi/collect.py                                    422
edi/config.py                                     502
edi/errors.py                                      43
edi/evidence.py                                   171
edi/model.py                                      247
edi/paths.py                                       51
edi/relate.py                                     505
edi/traverse.py                                   421
edi/sources/__init__.py  github.py  jira.py     7 / 216 / 278
edi/store/__init__.py  db.py  schema.py         6 / 353 / 236
edi/report/__init__.py  assemble.py  findings.py  render.py  tally.py
                                     13 / 162 / 330 / 416 / 239
```

### Added — tests and fixtures (3,708 lines)

| File | Lines | What |
| --- | --- | --- |
| `tests/test_edi_sources.py` | 795 | Vocabulary, config validation, the Jira client, the `gh` allow-list |
| `tests/test_edi_graph.py` | 668 | Traversal, ceilings, relationships, tracking-model derivation, the fuzzy-matching ban |
| `tests/test_edi_store.py` | 884 | Schema and migrations, run history, collection, membership |
| `tests/test_edi_report.py` | 653 | Tally, findings, the four renderers, cross-check, file permissions |
| `tests/test_edi_cli.py` | 385 | Exit codes, `--dry-run`, credential secrecy, usage errors |
| `tests/fakejira.py` | 143 | A `(url, headers, timeout)` transport over a synthetic world dict |
| `tests/make_edi_sample.py` | 180 | Regenerates the sample report; not a test |

### Added — configuration, docs, examples

| File | What |
| --- | --- |
| `config/releases/example-3.7.json` | The committed synthetic release config. Real ones are gitignored |
| `docs/edi-operations.md` | Paths, exit codes, credentials, disk layout, macOS scheduling |
| `docs/planning/phase-0-report.md` | This file |
| `examples/edi-sample-report.md` | Generated; see §6 |

### Modified

| File | Change |
| --- | --- |
| `CLAUDE.md` | The repo now holds two deliverables. Added the `edi/` section: seven constraints, module map, the three-fake test convention |
| `.gitignore` | `*.db`, `reports/`, `config/releases/*.json` except `example-*` |
| `docs/poc-plan.md` | Appended the constraint-decision record (written during the planning session) |

**`jgr/`, `SKILL.md` and `references/` are untouched.** `git status` shows no
modification to any of them.

---

## 3. Architectural decisions

| Decision | Why | Rejected alternative |
| --- | --- | --- |
| Separate `edi/` package, skill untouched | Different consumer, different trust model, different failure mode. The skill's one Jira write is approved per draft by a human; EDI has no write path at all | Extending `jgr/`, which would have put a credential and a scheduler inside an agent-invoked tool |
| `edi/_jgr.py` as the only import surface into the skill's code | Reuses the tested `gh` client and util without coupling to its layout | Copying the client, which would fork two bug surfaces |
| Read-only enforced in EDI's own code | Development runs under an existing personal token and an already-authenticated `gh`; neither is known to be restricted. Application behaviour and credential permission are different guarantees | Delegating to a least-privilege service account alone |
| SQLite, append-only, one transaction per run | Several collections a day with idempotent retries, and an interruption that leaves either the previous run or this one | In-place update, which destroys the comparison baseline a trend depends on |
| `tally` is the only place that counts | A renderer that does arithmetic is exactly the bug `cross_check` exists to catch | Per-format counting |
| Six `tracking_model` values with `unknown` legal | "Where is this actually tracked" is a judgement about evidence, and the honest answer is sometimes that we cannot tell | A boolean `has_github_link` |
| No composite score | Progress, risk and data confidence answer different questions and degrade differently. Collapsing them hides which one is weak | A single health percentage or traffic light |
| Risk section states that risk was not assessed | An empty section reads as "no risks". The sentence is asserted by `cross_check` in every format | Omitting the section until Phase 1 |

---

## 4. Test results

```
$ python3 -m unittest discover -s tests
Ran 464 tests in 87.5s
OK
```

| Suite | Tests |
| --- | --- |
| Pre-existing skill tests | 192 |
| `test_edi_sources` | 73 |
| `test_edi_graph` | 51 |
| `test_edi_store` | 69 |
| `test_edi_report` | 49 |
| `test_edi_cli` | 30 |
| **Total** | **464** |

Every test runs offline against synthetic fixtures. Three fakes, no network: `fakegh.py`
(the `gh` binary via `GH_BIN`), `fakejira.py` (a transport callable), and `RecordingGh`
(`gh` at the method level).

Tests that exist because a constraint does, rather than because a function does:

- `test_every_request_is_a_get` and `test_a_write_verb_raises_before_any_transport_call`
- `test_the_guard_runs_before_gh_is_invoked` — the allow-list is checked before the
  subprocess, not after
- `test_no_fuzzy_matching_exists_in_the_package` — scans every source file for
  `difflib`, `SequenceMatcher`, `similarity`, `get_close_matches`
- `test_an_inferred_upstream_mapping_cannot_reach_the_database`
- `test_a_ratio_with_no_observable_denominator_is_unknown_not_zero`
- `test_no_link_but_visible_jira_execution_is_unassessable_not_a_gap`
- `test_missing_estimates_are_planning_confidence_and_not_schedule_risk`
- `test_there_is_no_composite_score_anywhere`
- `test_an_interrupted_run_leaves_the_previous_one_intact`
- `test_no_command_at_any_verbosity_prints_anything_token_shaped` — six commands × two
  verbosities × both streams, against a sentinel token in the environment
- `test_a_risk_category_cannot_be_constructed_in_this_build`

### Two defects the tests did not find

Generating a sample report from a realistic world found two genuine bugs that 264 passing
tests had missed, both in the direction this design exists to prevent:

1. A **Done** epic with one unfinished child was classed `not-established` and produced a
   planning gap against finished work. The epic's own status was not counted as movement.
2. An epic whose child query returned 403 was also classed `not-established` — an
   assertion that work is planned and unstarted, made about children nobody read.

Both are fixed in `edi/collect.py`, and four tests now cover them, verified to fail
against the pre-fix code. The lesson is recorded here because it generalizes: a fixture
suite tests the cases you thought of, and rendering a whole realistic release tests the
interactions you did not.

---

## 5. Demonstrated CLI usage

Run against the committed synthetic config, with no Jira credential present.

```
$ python3 -m edi validate --config config/releases/example-3.7.json
example-3.7: configuration is valid
  name            Example Product 3.7
  config version  sha256:94772f4bf71605e085e4af354b03e4e8
  seeds           2
    - release-scope [direct] project = RHOAIENG AND fixVersion = "Example Product 3.7"
    - platform-dependencies [dependency] project = PLATFORM AND labels = example-3.7-dependency
  milestones      3
    - feature-freeze: 2027-01-20 (working-target)
    - code-freeze: unknown (working-target)
    - ga: 2027-02-17 (committed)
  github orgs     example-org
  github repos    example-org/gateway, example-org/gateway-operator, example-org/docs
  database        ~/.jira-github-rollup/edi/releases/example-3-7/delivery.db
→ exit 0
```

The undated code freeze validates and prints as `unknown`. It is neither dropped nor
defaulted.

```
$ python3 -m edi collect --config config/releases/example-3.7.json --dry-run
dry run — example-3.7: nothing will be written
  jira credential absent
  would search:
    - release-scope: project = RHOAIENG AND fixVersion = "Example Product 3.7"
    - platform-dependencies: project = PLATFORM AND labels = example-3.7-dependency
  traversal       depth 4, children/node 200, nodes 5000
  github scope:
    - repositories:  example-org/gateway, example-org/gateway-operator, example-org/docs
    - mapped: RHOAIENG-1234 -> example-org/gateway#412 (approved by release-lead@example.com)
  would write to  ~/.jira-github-rollup/edi/releases/example-3-7/delivery.db
→ exit 0
```

Confirmed against the filesystem rather than the code path: after `validate` and
`--dry-run`, `~/.jira-github-rollup/edi` does not exist.

```
$ python3 -m edi collect --config … --db /tmp/edi-demo/delivery.db --no-cache
edi: no Jira credential is configured, so every seed will be recorded as a gap.
     Set JIRA_BASE_URL and JIRA_API_TOKEN_FILE (preferred) or JIRA_API_TOKEN.
run run-20261219T181920Z-8c26: failed
  items observed  0
  gaps            not-configured 2
→ exit 3
```

Said once, not twice — the absent credential is one message, not one per seed. The run is
still persisted with its gaps, and `edi runs` lists it. Reporting it exits `3` and renders
`Done, of what was observable: unknown (nothing observable to divide by)` rather than
`0/0 (0%)`.

---

## 6. Sample data-quality report

`examples/edi-sample-report.md`, generated by `python3 tests/make_edi_sample.py` from a
synthetic release built to contain every interesting outcome at once: an epic mapped by an
approved `mappings[]` entry, one tracked entirely in Jira with no link, one whose child
query is refused, a Done epic with an open child, one with neither a link nor any
execution, and estimates on under half the scope.

```
- Completeness: **partial**        - Gaps by reason: forbidden 1

### Upstream traceability
- Mapped: 1
- Unassessable (no link, but execution is observable in Jira): 2
- Gap (no link and no observable execution): 1
- Unobservable: 1

### Where execution is tracked
- hybrid: 1   jira-native: 2   not-established: 1   unknown: 1

- Estimate coverage: 2/5 (40.0%) — a planning-confidence measure, not a schedule signal
```

Five epics in direct scope; **one** upstream finding, not five. The two Jira-native epics
are reported as an unassessable dimension and the refused one as unobservable. The
findings table carries six entries across `planning-gap` and `data-quality`, each with a
subject link, a severity, a confidence and a named action with an owner.

The generator pins its clock, so regenerating produces a diff only where the report
actually changed.

---

## 7. Live validation

**No live run was attempted, because no authorized Jira credential exists on this
machine.** Nothing was provisioned and no permission was changed, per the authorization.

This is stated plainly rather than implied: every number in this report, in the sample and
in the test suite comes from synthetic fixtures. The shape of the pipeline is proven; its
behaviour against a real release's data is not yet observed.

What a first live run would and would not establish:

| Established | Not established |
| --- | --- |
| The walk terminates on a real graph and respects its ceilings | Whether the ceilings are set correctly for this release |
| Every refusal becomes a typed gap rather than an absence | Whether the credential's read scope covers the whole release |
| Totals reconcile and the four formats agree | Whether the seed JQL captures what the user means by "3.7 scope" |
| Where execution is actually tracked, per epic | Whether that matches the user's understanding |

Per the Phase 0 rules, no live count is an acceptance criterion; a live run is validated
for shape only.

---

## 8. Known limitations

1. **No risk assessment.** Section 2 of every report says so explicitly. Phase 0 reports
   what the data establishes; it asserts nothing about schedule or threat.
2. **No trend.** The store keeps observation history and `evidence_hash` supports
   incremental collection, but nothing yet compares two runs. Scope-change detection is
   schema-ready and unimplemented.
3. **Owner routing degrades to the release owner.** `ownership.teams` is validated and
   stored, but no team or pod content was supplied, so every finding currently names
   `releaseOwner`.
4. **PRs and CI are reached but thinly modelled.** The timeline is walked and cross-
   references are recorded with provenance; whether a merged PR advances committed scope
   is a Phase 1 judgement and is deliberately not attempted.
5. **A failed run still renders `Could not be read: 0`.** Accurate — zero of zero reached
   items were unreadable — but it sits next to `Completeness: failed` and reads oddly. The
   collection block adjacent to it carries the real story.
6. **Incremental collection is not wired into the CLI.** `evidence_hash` and the store's
   `evidence_hashes()` reader exist and are tested; `collect` currently always does a full
   walk.
7. **One schema version, so the migration path is exercised only by tests.** It is
   structured and tested, but no real upgrade has happened yet.
8. **Report size is untested at release scale.** The sample is fourteen items. Nothing is
   known about how the Markdown reads at four hundred.

---

## 9. Remaining blockers

**None for Phase 0 — it is complete.** Two things need a decision before Phase 1 produces
value against real data, and neither is something to decide unilaterally:

| | Needs |
| --- | --- |
| **A Jira credential on this machine** | A conscious acceptance that a read-only token now exists locally, and provisioning of a read-only service account if that is preferred to a personal token. This is a real change in posture, flagged in `phase-0-tasks.md` and not resolved by Phase 0 |
| **The real seed JQL for the target release** | The committed config is synthetic. The first live run needs the actual projects, fix version and dependency labels — and an answer to whether contributing work carries the fix version |

Lower-stakes, answerable later: team/pod membership for owner routing, and whether the
code-freeze date has firmed up.

---

## 10. Recommended Phase 1 sequence

Ordered by time-to-first-value, not by architectural tidiness. Each step is independently
useful; the sequence can stop at any point without leaving a half-built thing.

1. **One live collection against the real 3.7 config.** Validated for shape only: walk
   terminates, gaps are typed, totals reconcile, the four formats agree. This is the
   cheapest step and the one most likely to surface a wrong assumption. Everything after
   it is better informed. *Prerequisite: both items in §9.*
2. **Tune ceilings and seeds from what that run shows**, then collect twice a day for a
   week. Produces the history every later step needs, and costs nothing but a scheduled
   job — which needs its own approval.
3. **Run-over-run comparison and typed scope change.** With a week of history, implement
   the comparison the store was designed for: items added, removed, re-estimated,
   re-committed. Rule that already binds and must stay bound: *scope removal is not
   completion, and a failed collection never retires scope.*
4. **Status-change velocity in aggregate.** Counts of transitions per week across the
   release. No per-person metrics, no forecast, no burn-down — the constraint against
   projection holds.
5. **Delivery-risk findings, as a separate section that stays separate.** Only now, with
   trend data, is there anything to base a risk assertion on. Each finding states its
   evidence and its confidence, and `unobservable` remains a finding state. A failed or
   incomplete collection must never resolve a risk.
6. **Incremental collection.** Wire `evidence_hash` into `collect` once the full-walk cost
   at real scale is actually measured — not before. Premature here.
7. **Optional AI assessment of acceptance criteria**, reusing the skill's existing
   judgement rules, strictly as an additive layer. The constraint from the authorization
   holds: *the application must remain useful when no AI assessor is configured.*

Steps 1–2 are days. Steps 3–5 are the substance of Phase 1. Steps 6–7 are deferrable
without cost.

**Phase 0 stops here, as instructed. Nothing is committed, and no further work proceeds
without approval.**
