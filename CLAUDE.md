# CLAUDE.md

Conventions for working in this repository.

## What this repo is

Two deliverables that share a repository, a test suite and a disk layout, and
nothing else:

| | |
| --- | --- |
| The skill `jira-github-rollup` | Instructions in `SKILL.md` and `references/`, the deterministic half in `.claude/skills/jira-github-rollup/scripts/`. An agent runs it. |
| The `edi/` package | Engineering delivery intelligence: a plain CLI over the same two systems. **No agent, no model, no inference.** |

Tests for both are in `tests/`, illustrative fixtures in `examples/`. There is
no build and nothing to install.

The skill is mostly prose that an agent follows correctly, so the editing bar
there is different from a normal repo: **ambiguity in these files is a bug.** A
sentence that an agent can read two ways will eventually be read the wrong way,
against someone's real Jira issue.

## The split between prose and code

A rule belongs in code when it is mechanical and its violation is silent:
counting, percentages, deduplication, content hashing, section order, the
snapshot store. A rule stays in prose when it is a judgement: what text is a
requirement, what a piece of evidence establishes, what to say about it.

Two consequences:

- **Do not restate a coded rule as an instruction to follow by hand.** Two
  copies of a counting rule drift, and the prose copy is the one that gets
  applied wrong. Reference files describe what the code does so the output can
  be interpreted and the code can be changed; they are not a manual procedure.
- **Do not move a judgement into code.** A script that decides whether a merged
  PR covers a criterion is a script that will be confidently wrong in a table
  cell, which is the failure this whole design exists to avoid.

## Hard constraints

These are the reason the skill exists in this shape. Do not relax them without an
explicit decision recorded in `docs/poc-plan.md`.

1. **The skill never creates Jira issues.** Not mirrors, not sub-tasks, not linked
   issues. The only permitted Jira write is a comment on the one issue the user
   named.
2. **The skill never posts to Jira without explicit approval of the draft.**
   Approval of a previous draft does not carry forward.
3. **The skill never guesses which GitHub epic corresponds to a Jira issue.**
   The human-created link is the only acceptable source. No link means a partial
   draft — the Jira side reported in full, upstream coverage marked unassessable,
   and the needed link named. It never means a title search, and it never means
   reporting the work as unstarted.
4. **GitHub access is read-only.** No issue creation, no comments, no edits.
5. **The only things written outside Jira are a snapshot and a cache**, both
   under `~/.jira-github-rollup/` (or `$JGR_HOME`). Snapshots are append-only: a
   run writes a new dated file and never overwrites or deletes an existing one,
   because editing the Jira comment in place must not destroy the comparison
   baseline. The cache under `cache/<JIRA-KEY>/` holds raw `gh` responses, is
   overwritten freely, and is disposable — it exists so that raw payloads stay
   out of the conversation. Nothing else on disk is touched.
6. **The trend report is unweighted counts, never a forecast.** No partial
   credit, no velocity, no burn-down, no projected dates. An unobservable count
   is `unknown`; it is never zero.

If a change would weaken any of these, say so plainly rather than making it.

## Editing the skill

`SKILL.md` is loaded into context when the skill fires, so it pays rent on every
invocation. It is the orchestration guide: the invariants, the numbered
procedure, the commands, and a pointer to the reference that covers each step.
Everything else is read on demand:

| Goes in | What |
| --- | --- |
| `references/pipeline.md` | Command options, storage layout, what to do when something fails |
| `references/requirements.md` | Extraction and assessment — the rules the model applies |
| `references/rollup-format.md` | The output contract, and converting it for Jira |
| `references/snapshots.md` | The store, the schema, matching, and the metric definitions |

- Frontmatter `description` is what the model matches against. It must name the
  trigger phrases a user would actually type, not describe the implementation.
- Prefer a table or a numbered procedure over a paragraph.
- Every command in the skill should be runnable as written. Verify a changed
  flag against the installed `gh`, or against `rollup.py --help`.
- When you add a rule, decide where it belongs by the split above. If it stays
  in prose and an agent could plausibly violate it, add it to the failure-modes
  list too; if it goes in code, add a test.
- Shortening the instructions is worth doing. Deleting a safeguard to do it is
  not — move it to a reference instead.

## The `edi/` package

`edi` is a command line, not a skill: `edi validate | collect | report | brief
| runs`. It reads Jira over REST and GitHub over `gh`, writes a SQLite database
and four report formats, and asks no model anything. Its own constraints:

1. **Read-only against both systems, enforced in EDI's own code.** The Jira
   client refuses any verb but `GET`; every `gh` invocation is checked against
   an allow-list before the subprocess starts. The credential's permissions are
   a separate guarantee and EDI assumes nothing about them.
2. **Nothing in `edi/` may reach the skill's Jira-comment path.** That workflow
   was approved separately, for the skill, with a human approving each draft.
3. **Unobservable is never absent and never zero.** A refused read is
   `unknown`; a ratio with no observable denominator is `unknown`; a failed
   collection never resolves a finding or retires scope.
4. **A mapping is never inferred.** No title matching, no similarity, no
   `difflib` — a test enforces the ban by scanning the package. A Jira→GitHub
   link comes from a remote link or from a `mappings[]` entry with an
   `approvedBy`, and nothing else.
5. **An epic with no GitHub link is not deficient** if its implementation is
   visibly tracked in Jira. That is an unassessable dimension, reported as
   such; a gap is no link *and* no observable execution anywhere.
6. **Three sections, no score.** Observable progress, delivery risk and data
   confidence stay separate. Do not add a composite health number or a
   traffic light that collapses them.
7. **Everything written stays under `$EDI_HOME`** (default
   `~/.jira-github-rollup/edi`), `0700` directories and `0600` files. Runs are
   append-only across collections; re-committing a run id replaces that run's
   rows and leaves every other run alone.

Where things go:

| Module | What |
| --- | --- |
| `edi/config.py` | Load and validate a release config; every problem reported at once, with a JSON path |
| `edi/sources/` | The two read-only adapters, and the only places a network call happens |
| `edi/traverse.py` | The walk, its ceilings, and the gap it records for everything it could not read |
| `edi/relate.py` | Relationships and `derive_tracking_model` — the "where is this actually tracked" judgement |
| `edi/depend.py` | What is blocked, on what, and how much the evidence supports it — the three-source confidence ladder, and the refusal to infer one |
| `edi/collect.py` | One run, normalized into the vocabulary in `edi/model.py` |
| `edi/store/` | Schema, migrations, and the one-transaction write |
| `edi/compare.py` | Baseline selection and typed change detection — and the four things it refuses to call a change |
| `edi/rules/` | `predicates` is the registry of questions this build can ask, `catalog` is the schema and the two load-time refusals, `engine` runs a set and reports every rule's status, `default_rules.json` is the shipped set |
| `edi/assess.py` | One evaluation of one run, shared by `collect` and `report` so the two cannot disagree about what it showed |
| `edi/lifecycle.py` | What happens to a finding between runs — identity, duration, and the three conditions on resolving one |
| `edi/report/` | `tally` counts once, `rollup` aggregates the hierarchy, `findings` carries one, `focus` ranks them without collapsing them, `render` renders four ways, `assemble` cross-checks |
| `edi/report/briefing.py` | The same run in six sections and a word budget — a projection of the report, with no arithmetic of its own |

`tally` is the only place that counts. Every renderer reads the same structure
and `render.cross_check` proves they agree before anything is written; a
renderer that does arithmetic of its own is the bug that check exists for.

Detection lives in `edi/rules/` and nowhere else. A rule is declarative JSON
naming a **predicate** the package implements, plus that predicate's
parameters — not an expression language. The trade is deliberate: retuning,
scoping, disabling or duplicating a rule is a configuration change; asking a
question of a new *shape* is a predicate and its test. Two things follow:

- **A rule that could not run is an output.** `unobservable` and
  `insufficient-history` are reported by name, with a reason, in every format.
  A rule that quietly produced nothing reads exactly like a rule that passed.
- **A predicate never picks a severity.** It names a `variant` of its
  condition; a rule maps variants to severities in its params. Otherwise half
  the severity in the report is in code and half in configuration.

A rule says whether something is true now; `edi/lifecycle.py` says whether it
is the same problem as yesterday. It advances once per collection, from `edi
collect`, and `edi report` only reads it. The rule it exists to enforce in code
rather than in prose: **a finding is resolved only when the run was entitled to
conclude it** — complete collection, rule evaluated, subject readable. Anything
less is `unobservable`, which keeps the duration and keeps the finding on the
books. A failed collection that silently closed four risks is the failure this
module exists to prevent.

Operational detail — paths, exit codes, credentials, scheduling — lives in
`docs/edi-operations.md`, not here and not in a module docstring.
`docs/edi-quickstart.md` is the first-run path through it; keep the two in step,
and keep setup instructions out of this file.

## Scripts and tests

Python 3.9+, standard library only. No new dependency and no new credential:
`gh` is already authenticated, and nothing in `scripts/` can reach Jira — Jira
is MCP-only, so the model passes its fields in as structured input.

- Raw API responses go to the cache, never into the conversation. A script that
  prints a full body, timeline or CI log to stdout has defeated the point;
  `excerpt` is the only deliberate read, and it always reports its own
  truncation.
- Add a test for any behaviour change. Three fakes, all driven by a synthetic
  world dict and none of them touching a network: `tests/fakegh.py` stands in
  for the `gh` binary via `GH_BIN`, `tests/fakejira.py` is a transport callable
  for `JiraClient`, and `RecordingGh` in `tests/test_edi_sources.py` stands in
  for `gh` at the method level.
- Every committed fixture is invented. No real key, title, org or person
  reaches a test file.

```bash
python3 -m unittest discover -s tests
python3 tests/measure_run.py      # LLM-facing input size, full run vs incremental
python3 tests/make_edi_sample.py  # regenerate the two examples/edi-sample-*.md
```

Report sizes in whatever unit was actually measured. Do not convert bytes to
tokens by dividing, and do not state a cost saving without measuring one.

## Examples

`examples/` files are illustrative, not real. Keep them that way:

- Use placeholder orgs and repos (`example-org/…`) and the `RHOAIENG-1234` style
  for Jira keys.
- Do not paste real issue titles, real PR links, or anything from a private repo.
- Keep them consistent with each other — `sample-rollup.md` should look like what
  the skill would actually produce from `jira-link-section.md`.
- `edi-sample-report.md` and `edi-sample-briefing.md` are generated from one
  synthetic run, not written. Change the generator and re-run it; do not edit
  either output by hand.

## Commits

Conventional-ish and specific about what changed in the behavior, not just which
file moved:

```
skill: stop traversal at one level of nested epics
docs: record decision on cross-repo child resolution
```

Do not commit or push unless asked.
