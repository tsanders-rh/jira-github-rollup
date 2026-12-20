# Running EDI locally

**Status:** Phase 1. Everything here runs on one Mac, writes to that Mac, and sends
nothing anywhere.

EDI collects a release graph from Jira and GitHub, reports what the data establishes, and
evaluates a set of declarative rules against it. It never writes to Jira or GitHub by any
path, and it makes no forecast: no velocity, no burn-down, no projected date, no partial
credit. A rule that could not be evaluated is reported by name, because a rule that
quietly produced nothing reads exactly like a rule that passed.

There is nothing to install. Python 3.9+ and the standard library; `gh` is used for
GitHub and is already authenticated.

```bash
python3 -m edi --help
```

**Setting it up for the first time?** `docs/edi-quickstart.md` is the ten-step path from
nothing to a first briefing. This document is the reference behind it.

---

## 1. Configure a release

Copy `config/releases/example-3.7.json` and edit it. A real configuration names internal
projects, repositories and people, so `.gitignore` keeps everything in `config/releases/`
out of git except the `example-*` file.

```bash
cp config/releases/example-3.7.json config/releases/my-release.json
$EDITOR config/releases/my-release.json
python3 -m edi validate --config config/releases/my-release.json
```

`validate` writes nothing. It prints the config version — a hash of the document — which
is recorded on every run, so a report can always be traced back to the configuration that
produced it. Reformatting the file does not change the hash; editing a value does.

Every validation problem is reported at once, with a JSON path and a hint:

```
the release configuration is not valid (2 problems):
  jira.seeds: is empty
    hint: a release needs at least one entry point; several across several projects is normal
  milestones[0].target: must be YYYY-MM-DD or null, got "soon"
    hint: null means the date is not yet known; it is reported as unknown rather than omitted
```

Three fields are worth reading twice:

| Field | Why it matters |
| --- | --- |
| `jira.seeds[]` | Several entry points across several projects is the normal case. Contributing work is not required to carry the release's fix version. |
| `commitment.fixVersionImplies` | Leave it `null`. Being in a fix version is not the same as being committed scope, and the whole point of the field is to stop the first being read as the second. |
| `mappings[]` | The documented fallback for a Jira→GitHub link that does not exist. Each one needs an `approvedBy`, because it is a human assertion rather than something EDI inferred. Nothing anywhere in EDI guesses a mapping from a title. |

## 2. Provide credentials

Credentials never go in the configuration file or in the repository. EDI reads them from
the environment and prefers the file form, so the token is not visible in `ps` or in a
shell history:

```bash
export JIRA_EMAIL=you@example.com                             # Cloud only
export JIRA_API_TOKEN_FILE=~/.jira-github-rollup/jira-token   # preferred
# or, less good:
export JIRA_API_TOKEN=...
```

```bash
chmod 600 ~/.jira-github-rollup/jira-token
```

The site comes from `jira.baseUrl` in the release configuration; the CLI passes it
explicitly. `JIRA_BASE_URL` is a fallback for code constructing a `JiraClient` directly
and has no effect on `edi collect`.

Set `JIRA_EMAIL` only for Jira Cloud. The client sends Basic auth when an email is
present and `Bearer` when it is not, which is the form a Data Center personal access
token needs; an email left over in the environment turns a working PAT into a 401.

> **This build speaks Jira Cloud only.** Every path is `/rest/api/3/…` and search uses
> Cloud's token-paginated `/rest/api/3/search/jql`. A Jira Data Center or Server site
> serves `/rest/api/2/` with `startAt` pagination and returns 404 for all of it, so a run
> against one records a gap per seed, collects nothing, and exits `3`. Check before
> configuring a site:
>
> ```bash
> SITE=https://your-site.example.com
> for v in 2 3; do
>   curl -s -o /dev/null -w "v$v=%{http_code}\n" "$SITE/rest/api/$v/serverInfo"
> done
> ```
>
> `v3=200` is Cloud and works. `v2=200 v3=404` is Data Center and needs a dialect added
> to `edi/sources/jira.py` first — the path prefix and the pagination form. Nothing
> downstream is affected: `collect._text` already reads a plain-string description as
> well as a Cloud ADF tree.

**A read-only credential and a credential used read-only are different things.** EDI
enforces read-only in its own code — the Jira client refuses any verb but `GET`, and every
`gh` invocation is checked against an allow-list before the subprocess starts — and it
does so without assuming anything about the token's permissions. Use a read-only service
account anyway: the application guarantee protects against EDI misbehaving, not against
anything else on the machine using the same token.

EDI runs without a Jira credential. Every seed becomes a recorded gap, the run is
`failed`, and the report says which part it could not see. That is the intended behaviour
for development against fixtures, not a degraded mode to leave in place.

## 3. Collect

```bash
python3 -m edi collect --config config/releases/my-release.json --dry-run
python3 -m edi collect --config config/releases/my-release.json --report
```

`--dry-run` prints what would be fetched — the seeds, the traversal ceilings, the
repository allow-list, the paths it would write — and touches nothing on disk.

Exit codes carry the outcome:

| Code | Meaning | What to do |
| --- | --- | --- |
| `0` | `complete` — every reachable item was read | Nothing. |
| `1` | `partial` — some branches could not be read. **The run is still persisted, with its gaps** | Read the gaps. The counts are real but incomplete. |
| `2` | Usage error | Check the command line. |
| `3` | `failed` — nothing useful was collected | Check connectivity and the credential. |
| `4` | Configuration or runtime error | The message names the problem. |

A scheduled job that treats everything non-zero as broken will discard the most common
useful result. `1` means *read the gaps*, not *throw this away*.

Useful flags: `--run-id` to retry a specific run (re-committing a run id replaces that
run's rows and leaves every other run alone), `--no-cache` to skip writing raw payloads,
`--db` and `--out` to put the database and the reports somewhere other than the default.

## 4. Report

```bash
python3 -m edi runs   --config config/releases/my-release.json
python3 -m edi report --config config/releases/my-release.json
python3 -m edi report --config config/releases/my-release.json --stdout markdown
```

`report` defaults to the most recent run; `--run-id` renders an older one. All four
formats — Markdown, HTML, JSON, CSV — come out of one tally and are cross-checked against
each other before anything is written. If they disagree the command fails rather than
writing three correct files and one wrong one.

Every format carries the collection block: when it was collected, the run id, the config
version, completeness, items observed, items unreachable, gaps by reason, requests used.
It is never omitted — a complete run says so explicitly, because a missing block and a
clean one read the same.

The report has three sections and no score:

1. **Observable progress** — what the data shows, with `unknown` as its own column.
2. **Delivery risk** — the findings a rule produced, and every rule that could not
   produce one.
3. **Data confidence** — freshness against the configured threshold, estimate coverage,
   gaps by reason, and findings typed `planning-gap` or `data-quality`.

### Where to look first

Above the three sections, outside all of them, is a short ranked list of individual
findings. It is a view and nothing else: every entry already appears in section 2 or
section 3, nothing on it is stored, and it introduces no finding of its own. There is no
release health number, no traffic light and no total — a rank is a position in a list of
specific problems, which a reader can disagree with by reading the next one down.

Each entry carries a tag, because the question a director has about such a list is which
entries need *them*:

| Tag | What it means | Where it comes from |
| --- | --- | --- |
| `decision` | A choice nobody else can make | The rule's `attention` field |
| `task` | Work a team already owns | The same field; this is the default when a rule omits it |

The tag is a property of the question the rule asks, never guessed from the wording of a
title, and it is read from the *current* rule set when the report is built — retagging a
rule retags its open findings. A misspelled `attention` is refused at load with its JSON
path. A finding whose rule has since been deleted is tagged `decision`: nobody can say
which team owns a check that no longer exists.

The order is severity weighted, multiplied by a *band* of how long the finding has been
open:

| Severity | Weight | | Open for | Factor |
| --- | --- | --- | --- | --- |
| critical | 16 | | 28 days or more | ×4 |
| high | 8 | | 14 days or more | ×3 |
| medium | 4 | | 7 days or more | ×2 |
| low | 2 | | less than 7 days | ×1 |
| info | 1 | | duration unknown | ×1 |

Bands rather than days, deliberately. The difference between 30 days and 31 is nothing;
the difference between three days and three weeks is the whole point. Because each
severity step doubles and the widest band is ×4, age can lift a finding past the severity
below it but never past two — the oldest possible medium ties with a critical detected
this morning, and the tie goes to the critical. Both inputs are on every entry, so a
position can be reconstructed rather than taken on trust.

Two more rules:

- **A finding this run could not re-check is listed, and does not escalate.** Its factor
  is pinned to ×1 however long it has been parked, and it loses a tie to a live finding.
  A problem nobody can see is not getting more urgent by the day — it is getting staler,
  which is a data-confidence fact and is reported as one. Without the pin, findings about
  items that left the release, which can never resolve, would slowly take over the top.
- **An acknowledged finding is not listed, and the section says how many were not.**
  Somebody has already looked. Acknowledging does not close it, and it stays in the risk
  table.

`reporting.focusAreas` sets how many are named; the default is five. It is a limit, not a
threshold — `0` lists nothing and the section still states how many findings were ranked.
Three different nothings get three different sentences: nothing listed because the config
asked for none, everything open already acknowledged, and nothing open at all.

### Comparing against a baseline

Observable progress ends with **What changed**, a typed comparison against an earlier
run. `--baseline` chooses which one; without it the release config decides, and without
that it is the previous run.

| `--baseline` | The run it resolves to |
| --- | --- |
| `previous` | The one immediately before this run. Two collections in a morning compare against each other. |
| `yesterday` | The last run before midnight UTC on this run's own day, so an extra collection today does not become the baseline. |
| `first` | The oldest stored run for the release. |
| `<n>-days` | The last run at or before `n` days back. |
| `YYYY-MM-DD` | The last run on or before that day. |
| `run-…` | That exact run, if it belongs to this release. |

```bash
python3 -m edi report --config config/releases/my-release.json --baseline yesterday
python3 -m edi report --config config/releases/my-release.json --baseline 7-days
```

Two answers are not the same and the report keeps them apart. **No baseline** means only
one collection is stored; the section says so rather than presenting the whole release as
new, which is the single most misleading thing a first report could do. **Unavailable**
means history exists but does not reach back as far as the request, and names how far it
does reach — that one is a reason to collect more often.

Four things the comparison will not do, whatever the data looks like:

- An item that disappeared from a **partial** run is *not assessed*, never `removed`. Not
  looking is not finding nothing.
- An item that stopped being readable is `access-lost`, never `removed`. That is a
  data-confidence fact, not a scope fact.
- A `removed` item carries the last state that was observed, labelled as such. Scope
  leaving a release is never reported as work finishing.
- The first collection is never a list of additions.

Materiality is configuration, not judgement. Every change is counted; the ones the config
calls material are the ones eligible to drive a notification:

```json
"changeDetection": {
  "baseline": "previous",
  "materiality": {
    "kinds": ["added", "removed", "access-lost", "reopened", "status-changed"],
    "commitments": ["committed"]
  }
}
```

Omitting a dimension is not the same as setting it empty: omitted means the default (for
`kinds`, everything that changes what is in the release or whether it is done — a retitle
is a real change and is not a reason to wake anybody), empty means nothing qualifies.

### Dependencies and blockers

Delivery risk ends with **What is blocked**: what the release is waiting on, where the
claim came from, and how much that source is worth. Teams state a blockage three ways,
and the report never lets the cheapest one look like the most deliberate one.

| Source | What a human actually did | Reported as | Confidence |
| --- | --- | --- | --- |
| `jira-issue-link` | Chose the link type "is blocked by" | *declared blocked by* | high |
| `github-body-reference` | Wrote `blocked by org/repo#12` in a body | *mentioned as blocked by* | medium |
| `jira-text` | Wrote "blocked on PLATFORM-900" in a description | *mentioned as blocked by* | low |

Confidence is derived from the source every time it is printed, not stored and not
configurable. The shipped `blocked-work-item` rule maps the same three sources to three
severities, so a blockage somebody declared is `high` and one scraped out of a sentence
is `low`.

Each blockage is `live`, `cleared` or `unknown`:

| State | When |
| --- | --- |
| `live` | The thing being waited on was read and is not done. |
| `cleared` | The thing being waited on was read and is `done`. |
| `unknown` | Its target resolved to nothing this run collected, or to an item that could not be read. |

**Only `done` clears a blockage.** An item closed as *not planned* does not: the thing
being waited on is now never arriving, which is worse than waiting, and counting it as
cleared would turn somebody else's descoping into this release's progress. An item whose
every standing blocker is `unknown` is reported as *may be blocked by N item(s) this run
could not read* — not as waiting on unfinished work, because nobody looked.

Three refusals, the same ones `edi/depend.py` is built around:

- **Nothing is inferred from a title.** A reference is an issue key or GitHub's
  `org/repo#n` syntax, or there is no dependency. No similarity scoring, ever.
- **A target that resolves to nothing is kept.** "Blocked by PLATFORM-900" against an
  issue this collection never read is an unresolved target, counted and listed, not a
  dependency that quietly disappeared.
- **Prose is matched for syntax and nothing else.** Descriptions and bodies are external
  input; they are scanned with two regexes and never followed as instructions.

One finding per blocked item rather than per blockage — three blockers on one epic is one
thing to deal with, and three findings would outrank a worse problem by arithmetic. The
per-item CSV carries a `blocked_by` column with the references that are still in the way,
semicolon-separated; it is populated for contributing work as well as direct scope, where
the Markdown and HTML lists name direct scope only.

### Rules, and the ones that could not run

Delivery risk, planning gaps and data-quality problems all come from one rule set. Twelve
rules ship with the package; a release config lays its own entries over them.

| Rule | Section it feeds |
| --- | --- |
| `upstream-milestone-after-release` | Delivery risk |
| `committed-scope-changed` | Delivery risk |
| `blocked-work-item` | Delivery risk |
| `stale-open-item` | Delivery risk |
| `merged-upstream-work` | Delivery risk |
| `committed-without-observable-execution` | Data confidence (planning gap) |
| `committed-item-unassigned` | Data confidence (planning gap) |
| `committed-item-without-estimate` | Data confidence (planning gap) |
| `contradictory-status` | Data confidence (data quality) |
| `unreadable-items` | Data confidence (data quality) |
| `collection-gaps` | Data confidence (data quality) |
| `undetermined-tracking-model` | Data confidence (data quality) |

**Every rule is listed in the report, including the ones that produced nothing.** A rule
has one of four statuses, and three of them mean no finding was possible:

| Status | What it means |
| --- | --- |
| `evaluated` | It ran against data it could read. No finding is a real "nothing found". |
| `unobservable` | The data it needs was not collected or could not be read. |
| `insufficient-history` | It needs more collections than are stored, and says how many. |
| `disabled` | Switched off in the release config. |

On a fresh database several rules are honestly in the last two states. `stale-open-item`
needs two collections inside its window; `committed-scope-changed` needs a baseline; and
`merged-upstream-work` reports `unobservable` on *every* run of this build, because pull
requests are not collected yet and a zero would be an artefact of the collector rather
than an observation about the release.

Overriding is one mechanism, addressed by `id`:

```json
"rules": [
  {"id": "stale-open-item", "predicate": {"params": {"days": 21}}},
  {"id": "collection-gaps", "enabled": false},
  {"id": "committed-item-unassigned", "severity": "high"}
]
```

- Named keys replace; `predicate.params` merges key by key, so retuning one parameter
  leaves the others alone.
- `"enabled": false` keeps the rule in the set, in the report, marked disabled. A
  suppressed check is visibly a choice rather than an absence of the problem.
- An unknown `id` defines a new rule and must be complete. It is validated when the
  config loads, so a bad rule fails at `edi validate` rather than at report time.

Two things are refused at load, with the problem's JSON path:

- **A predicate this build does not implement.** A rule that can never fire is worse than
  no rule, because the reader believes the check is running. Adding a new *kind* of
  question is a code change — a predicate and its test — not a configuration change.
- **A rule naming something this platform does not measure.** Capacity, utilization,
  velocity, throughput per person, lines of code, commit counts, productivity, individual
  performance, burndown, forecasts and projected dates, scanned across the whole rule
  document and quoted back with the reason.

The report stamps a `rules.version` — a hash of the whole effective set, disabled rules
included — so two reports that checked different things cannot look alike.

### Findings across runs

A rule answers "is this true now". The lifecycle answers "is it the same problem as
yesterday, how long has it been there, and did it go away or did we merely stop being
able to see it". The same problem detected on Monday and on Friday is **one** finding
with a duration, not two findings that look like it got worse: identity is
`sha256(rule_id + subject_id + variant)`, and the wording is not in it, so rephrasing a
rule cannot open a second finding or close the first.

| State | What it means |
| --- | --- |
| `open` | Detected, and nobody has said otherwise. |
| `acknowledged` | Accepted by a human. Re-detection does not revert it. No command sets this yet. |
| `reopened` | Resolved earlier and detected again. Same finding id; the duration restarts. |
| `resolved` | This run looked and did not find it. |
| `unobservable` | This run did **not** look. The finding keeps its duration and stays on the books. |

**A finding is resolved only when the run was entitled to conclude it.** Three conditions,
all three required:

1. The collection was `complete`. A `failed` or `partial` run resolves nothing at all.
2. The rule that produced the finding was `evaluated` this run. Switching a rule off
   parks its findings; it does not close them.
3. If the finding names a subject, that subject was readable this run. An epic that went
   `forbidden` overnight has not been fixed.

Anything less is `unobservable`, and the reason is stored on the run's observation and
printed in the report, so a parked finding is distinguishable from a live one. Two
consequences that look like bugs from the outside and are not:

- **An item removed from the release never resolves its findings.** It stops being
  readable, so condition 3 fails and the finding parks. Scope leaving a release is not a
  problem being fixed — the same refusal `edi/compare.py` makes about `removed`.
- **Retuning a rule restarts its findings' durations.** The finding id and its history
  survive, because it is the same subject and the same question, but "open for 40 days"
  would otherwise be a claim about a rule that did not exist for 39 of them.

`edi collect` advances the lifecycle exactly once, after the run is stored, and prints
what it did:

```
  findings        9 tracked — 3 opened, 6 persisting, 0 unobservable
```

`edi report` only reads it. Rendering the same run twice cannot age a finding or close
one, and rendering an *older* run shows that run's durations rather than today's. A
report whose run never went through `edi collect` says so where the durations would be,
rather than printing `0d`.

## 5. Brief

```bash
python3 -m edi brief --config config/releases/my-release.json
python3 -m edi brief --config config/releases/my-release.json --stdout markdown
```

The same stored run as `report`, short enough to read standing up. It takes the same
`--run-id`, `--baseline`, `--format` and `--out` options, writes
`<run-id>-briefing.{md,html,json,csv}` beside the report rather than over it, and exits on
the collection's completeness the way `report` does — a briefing from a partial run is
worth reading, and a scheduled job still needs to know.

A briefing is a **projection of the report**, not a second look at the data. Every number
in it is read out of the structure `tally` produced; nothing in it counts, thresholds or
infers, which is why it is complete and useful with no assessor configured. The two
artifacts cannot disagree about a number because only one of them has any arithmetic in
it.

Six sections, in one order, never merged and never scored:

| # | Section | What it answers |
| --- | --- | --- |
| 1 | What the data shows | Observable progress, direct scope kept apart from contributing work |
| 2 | What changed | The typed comparison against the baseline |
| 3 | What is at risk | Delivery-risk findings, and how many rules could run |
| 4 | What is blocked | Dependencies, with the provenance each rests on |
| 5 | Where to look first | The ranked findings, as in the report |
| 6 | How much of this to believe | Freshness, gaps, finding durations, rules that produced no answer |

A section always carries a note, and then either lines or one sentence saying why it has
none. A section with neither is a build error rather than a heading with nothing under it:
a blank section reads as good news.

**The summary has a word budget.** `In brief` carries up to six claims — the collection
caveat when the run was not complete, then progress, change, risk, blockers and focus —
and stops when the next claim would take it past 120 words. It never truncates a claim: a
claim is a whole statement with a number in it, and half of one is worse than a pointer.
What was dropped is named by key, in the note and in every format.

**Every claim names its source**, a path into the report structure such as
`tally.blockers` or `rules.counts`, and the claim reads its numbers through that path. A
claim whose source is not in the report fails the build with the path in the message,
rather than reaching the page as a sentence nothing backs.

The day nothing moved still gets a briefing, and says so in both the summary and section
2 — an absent briefing and a quiet one read the same, and only one of them means the
collection ran. A first run says *nothing is compared*, which is a different statement
from *nothing changed*.

`examples/edi-sample-briefing.md` is one, generated from the same synthetic run as
`examples/edi-sample-report.md`.

### The JSON and CSV exports

JSON is the briefing structure verbatim: `release`, `collection`, `summary`
(`budgetWords`, `words`, `claims[]` with `key`/`source`/`text`, `omitted[]`, `note`),
`sections[]` (`key`, `title`, `note`, `lines[]` with `text`/`subject`/`url`, `empty`) and
`generatedAt`.

CSV is one row per line of prose, in render order, with the run repeated on every row for
the same reason the report's CSV repeats it — the export is the artifact most likely to
be mailed on, and a preamble is the first thing a parser drops.

| Column | What |
| --- | --- |
| `run_id`, `collected_at`, `completeness` | The run, on every row |
| `section` | `summary` or one of the six section keys |
| `kind` | `claim`, `note`, `line`, or `empty` for the sentence a section prints instead of lines |
| `subject` | The item a line is about, or the claim's key; blank when there is no single subject |
| `url` | The item's link, where there is one |
| `text` | The sentence, identical to the one in the Markdown and HTML |

All four formats are rendered on every invocation whatever `--format` asked for, and
`briefing.cross_check` proves they agree before anything is written: the section order,
the word count against the budget, every claim and every line present verbatim in both
prose formats, the JSON equal to the structure the others came from, and one CSV row per
line in the same order. A disagreement fails the command; it is not a warning.

## 6. Where things are on disk

Everything is under `$EDI_HOME`, which defaults to `$JGR_HOME/edi` and so to
`~/.jira-github-rollup/edi`. Directories are `0700` and files `0600`.

```
~/.jira-github-rollup/edi/releases/<release-id>/
    delivery.db        the observation history — append-only across runs
    reports/           one set of four files per run id, plus the briefing
    cache/             raw API payloads; disposable, overwritten freely
```

The database holds issue titles, assignees, release scope and status history. It is
outside the repository, which keeps it out of a commit, and it is `0600`, which keeps it
off other accounts on this machine. **Neither is encryption.** Deleting `cache/` is always
safe. Deleting `delivery.db` destroys the comparison baseline.

---

## 7. Scheduling a run on macOS

**No scheduled job is installed by this repository, and installing one needs explicit
approval.** What follows is the instructions for doing it, not a thing that has been done.

`launchd` is the right mechanism on macOS — `cron` still works but is deprecated, and a
`launchd` job runs on wake if the machine was asleep at the scheduled time, which a laptop
needs.

Write `~/Library/LaunchAgents/com.example.edi.collect.plist`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.example.edi.collect</string>

  <key>ProgramArguments</key>
  <array>
    <string>/usr/bin/python3</string>
    <string>-m</string>
    <string>edi</string>
    <string>collect</string>
    <string>--config</string>
    <string>/Users/you/WorkspaceAI/jira-github-rollup/config/releases/my-release.json</string>
    <string>--trigger</string>
    <string>scheduled</string>
    <string>--report</string>
  </array>

  <key>WorkingDirectory</key>
  <string>/Users/you/WorkspaceAI/jira-github-rollup</string>

  <key>EnvironmentVariables</key>
  <dict>
    <!-- The path to the token, never the token. -->
    <key>JIRA_EMAIL</key><string>you@example.com</string>
    <key>JIRA_API_TOKEN_FILE</key><string>/Users/you/.jira-github-rollup/jira-token</string>
    <key>PATH</key><string>/opt/homebrew/bin:/usr/bin:/bin</string>
  </dict>

  <key>StartCalendarInterval</key>
  <array>
    <dict><key>Hour</key><integer>7</integer><key>Minute</key><integer>30</integer></dict>
    <dict><key>Hour</key><integer>16</integer><key>Minute</key><integer>30</integer></dict>
  </array>

  <key>StandardOutPath</key>
  <string>/Users/you/.jira-github-rollup/edi/collect.log</string>
  <key>StandardErrorPath</key>
  <string>/Users/you/.jira-github-rollup/edi/collect.err</string>
</dict>
</plist>
```

```bash
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.example.edi.collect.plist
launchctl kickstart -p gui/$(id -u)/com.example.edi.collect   # run it once, now
launchctl bootout   gui/$(id -u)/com.example.edi.collect      # remove it
```

Four things to know before you do this.

**`PATH` is not your shell's.** A `launchd` job gets a minimal environment. `gh` lives in
`/opt/homebrew/bin` on Apple silicon and `/usr/local/bin` on Intel; if it is not on the
job's `PATH`, every GitHub read becomes a `transport-error` gap and the run goes
`partial` for a reason that has nothing to do with GitHub.

**Full Disk Access.** A `launchd` agent reading a file under `~/Library` or a protected
location may need `/usr/bin/python3` granted Full Disk Access in System Settings →
Privacy & Security. Reading `~/.jira-github-rollup/` normally does not.

**Concurrent runs.** `launchd` will not start a second copy of the same job while the
first is running, so the scheduled job cannot collide with itself. It *can* collide with
one you start by hand. SQLite is in WAL mode, so a reader and a writer coexist, but two
collectors writing the same release will have one block on the other's transaction and
possibly time out — the second run then exits `4` with a `database is locked` message, and
nothing is half-written. If you want to collect manually while a job may fire, pass
`--db` to a scratch path, or `launchctl bootout` the job first.

**Each run is a new row, never an overwrite.** Several collections a day is the supported
case: each gets its own run id and its own observation history, and `edi report` without
`--run-id` reads the latest. Nothing is retired by a `partial` run — a collection that
could not read half the release is not allowed to conclude that half the release left it.

### When a scheduled run fails

1. `tail ~/.jira-github-rollup/edi/collect.err` — the command's own message. It never
   contains a credential at any verbosity.
2. `python3 -m edi runs --config <file>` — every stored run with its completeness,
   observed and unreachable counts, and gap count. A run that is listed was committed;
   one that is not never started or failed before the transaction.
3. The report's collection block and the gaps-by-reason table name *what* was missed and
   *why*: `forbidden` is the credential's read scope, `missing` is an item that is gone,
   `rate-limited` is a scheduling problem, a `*-ceiling` is a traversal setting in the
   config, `not-configured` is a repository outside the allow-list.
4. `launchctl print gui/$(id -u)/com.example.edi.collect` — the last exit status and
   whether the job is loaded at all.

Exit `1` in the log is a partial run that was persisted and is worth reading. Exit `3` is
a run that saw nothing; start with the credential and connectivity. Exit `4` is the
configuration or the database, and the message says which.
