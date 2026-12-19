# Phase 0 — task list and acceptance criteria

**Date:** 2026-12-19 · **Status:** authorized · **Branch:** `engineering-delivery-intelligence`

Phase 0 is the only authorized phase. It ends with a report and a stop; Phase 1 begins on
explicit approval.

**Objective.** Persist the release graph — across Jira and GitHub, across projects and
repositories, with provenance and observation history — and emit a report that says what
the data establishes, what it does not, and how fresh it is.

---

## Rules that bind every task

1. **Read-only.** No Jira or GitHub mutation, by any path. Enforced in EDI's own code, not
   delegated to credential scope.
2. **`jgr/` is not modified.** The 192 existing tests are a gate on every commit.
3. **No new dependency.** Python 3.9+, standard library only.
4. **Synthetic fixtures only in the repository.** `example-org/…`, `RHOAIENG-1234`. No real
   payload, inventory, credential or generated report is committed.
5. **No live count is an acceptance criterion.** Exact counts are asserted against
   controlled fixtures. Live runs are validated for *shape*: the walk terminates, every
   edge carries provenance, unobservable things are `unknown`, totals reconcile.
6. **Unknown is never zero**, and an unobservable thing is never rendered as absent.
7. **Nothing is distributed.** Reports are written to disk and go no further.

---

## Tasks

### P0-1 — Release configuration and validation

Define and validate the release as a configuration object: identity, one or more Jira seed
queries across one or more projects, GitHub organizations and repository allow-list,
milestones, commitment classification sources, ownership roles, traversal policy.

**Acceptance criteria**

- A config declaring **several Jira seeds across several projects** and **several GitHub
  orgs/repos** loads and validates. A single-seed config is a special case, not the shape.
- Milestones are individually optional, carry `kind` of `working-target` or `committed`,
  and tolerate an unknown date. A milestone with no date validates and is reported as
  unknown — **never as absent and never defaulted**.
- Every validation failure names the JSON path and the offending value. No traceback
  reaches the user.
- The normalized config hashes to a stable `config_version`; reordering keys does not
  change the hash, changing a value does.
- Commitment classification is configurable by field, label or explicit list, with
  `unknown` as the default. **Fix-version membership alone does not imply `committed`**
  unless the config says it does.

### P0-2 — Read-only Jira REST client

**Acceptance criteria**

- `GET` only. No method performs or permits a write; a test asserts the public surface
  contains no mutating verb.
- Credentials from `JIRA_API_TOKEN` / `JIRA_API_TOKEN_FILE` / `JIRA_BASE_URL`. Never from
  the repository, never logged, never included in an error message or a cached payload.
- The transport is substitutable, so the whole suite runs offline against fixtures.
- Search paginates to completion and reports truncation explicitly if it stops early.
- `403`, `404`, `429` and transport errors are classified distinctly and surface as
  collection gaps, **not** as missing items.
- Raw payloads go to the cache, never to stdout.

### P0-3 — GitHub adapter over the existing `gh` integration

**Acceptance criteria**

- Wraps `jgr/ghclient.py`; `jgr/` is unchanged.
- Subcommands are checked against a read allow-list **before** `gh` is invoked; anything
  else raises. A test asserts a write attempt is refused without reaching `gh`.
- Multi-org and multi-repo operation from the start; a repo outside the allow-list is a
  recorded gap, not a silent skip.
- `GH_BIN` and `tests/fakegh.py` continue to work.

### P0-4 — Recursive multi-root traversal

**Acceptance criteria**

- Multiple roots, in both systems, in one run.
- Depth and breadth ceilings are **configurable**, with no hardcoded 1 and no hardcoded 3.
  Hitting either records a `collection_gap` with the reason; it never silently truncates.
- Cycles terminate. A diamond is visited once and still yields both parent edges.
- Crossing from Jira to GitHub and back is traversal, not a special case.
- An inaccessible branch records a gap and the walk continues.
- Fixture tests assert exact node counts; live runs assert only termination and gap
  recording.

### P0-5 — Cross-system relationship normalization and provenance

**Acceptance criteria**

- Every edge records `kind`, `provenance` and `explicit`.
- `upstream_mapping` with `explicit = 0` is **impossible to write** — enforced, tested.
  No fuzzy title matching exists anywhere in the codebase.
- `cross_reference` and `closes` are distinct kinds and never conflated.
- An item contributing to several parents keeps **every** edge. No shortest-path collapse.
- Per-item `tracking_model` is derived from observed evidence across the six permitted
  values, and `unknown` is a legal outcome.

### P0-6 — SQLite persistence and observation history

**Acceptance criteria**

- Schema matches the ER model in `proposed-architecture.md` §2, with a `schema_version`
  and a migration path.
- **Several runs per day** are stored distinctly; a retry neither overwrites nor
  duplicates an earlier legitimate observation.
- `work_item_state` is append-only; nothing is updated in place.
- Relationship absence is recorded as an observation. A relationship not checked is
  `unobservable`, not `absent` — tested explicitly, because this is the rule that stops a
  collection failure looking like scope removal.
- `release_membership.current` is updated only from **complete** runs.
- `evidence_hash` incorporates PRs, CI checks, relationships and milestone as well as
  issue content. A test changes only a PR state and asserts the item is re-collected.

### P0-7 — Collection CLI

**Acceptance criteria**

- `edi collect --config <file>` runs end to end against fixtures with no network.
- `--dry-run` shows what would be fetched and writes nothing.
- A partial failure yields a `partial` run that is still persisted, with its gaps. Exit
  codes distinguish success, partial and failure.
- Interruption leaves the database consistent: a run is committed atomically or not at all.
- Credentials never appear in output at any verbosity.

### P0-8 — Data-quality and traceability report

**Acceptance criteria**

- Markdown, HTML, JSON and CSV from one tally, cross-checked — the `assemble.cross_check`
  pattern, extended.
- Findings are typed `planning-gap` or `data-quality` and reported separately from
  progress. No risk assertions in Phase 0.
- Detects at minimum: contradictory status fields; committed work with no owner; missing
  upstream mapping *for epics with no observable execution in either system*; estimation
  coverage; items whose tracking model could not be determined; inaccessible branches.
- **Missing estimates are reported as planning confidence, not as schedule risk.**
- **A missing GitHub mapping is not reported as a defect** when Jira-native execution is
  observable. It is reported as an unassessable upstream dimension.
- Every finding carries its subject link, its provenance, a confidence level, and a named
  action with an owner.
- Nothing unobservable renders as `0`, as absent, or as green.
- Progress, risk and data-confidence are three separate sections. **No composite score.**

### P0-9 — Collection freshness and completeness reporting

**Acceptance criteria**

- Every report, in every format, carries: `collected_at`, run id, config version,
  completeness, items observed, items unreachable, gaps by reason, requests used.
- This block is **never omitted and never empty** — a complete run says so explicitly.
- A stale database is reported as stale against a configured threshold rather than
  rendered as current.

### P0-10 — Documented local scheduling

**Acceptance criteria**

- Instructions for scheduling locally on macOS, documented only.
- **No scheduled job is installed or configured** — that needs explicit approval.
- Documents concurrent-run behaviour and where to look when a run fails.

---

## Definition of done for Phase 0

- `python3 -m unittest discover -s tests` passes, existing 192 tests included.
- New tests cover every acceptance criterion above, offline, against synthetic fixtures.
- A collection runs end to end against fixtures and produces the report in four formats.
- A live run has been attempted if an authorized credential exists; if not, that is stated
  plainly rather than implied.
- The end-of-phase report is delivered: implementation summary; files added and modified;
  architectural decisions; test results; demonstrated CLI usage; sample data-quality
  report; live validation results or their absence; known limitations; remaining blockers;
  recommended Phase 1 sequence.

**Then stop.**

---

## Blockers

Assessed against the authorization. **No genuine blocker to Phase 0 exists.**

| Candidate | Blocking? | Why |
| --- | --- | --- |
| No authorized Jira credential | **No** | Explicitly covered: fixtures carry development. The client is testable without a token and the transport is substitutable |
| Code-freeze date unknown (C10) | **No** | Milestones are individually optional by design; an unknown date is recorded as unknown |
| Team / pod mapping content not supplied (C5) | **No** | Phase 0 needs the config *schema*, not its content. Owner routing degrades to the release owner |
| Upstream links missing for 11 of 12 epics (C1) | **No** | The correction settled this: Jira-native execution is observable for ten of twelve. Missing links are reported, not fatal |
| Whether Jira children have descendants (C9) | **No** | Traversal depth is configurable; the walk finds whatever is there |
| Whether the four merged PRs advance committed scope (C11) | **No** | Phase 0 records the cross-reference and its provenance; attribution is a Phase 1 judgement |

Two things to flag rather than block on:

- **Writing a Jira credential to this machine is a new exposure** that did not exist
  before, even read-only. Mitigated by code-level read-only enforcement, secret-file
  indirection and no credential in the repo — but it is a real change in posture and
  should be a conscious acceptance, not a side effect of Phase 0.
- **`$JGR_HOME` will hold internal delivery data** — issue titles, owners, release scope.
  It is outside the repository and excluded from version control, but it is not encrypted
  and inherits only filesystem permissions.
