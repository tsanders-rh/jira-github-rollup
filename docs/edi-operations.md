# Running EDI locally

**Status:** Phase 0. Everything here runs on one Mac, writes to that Mac, and sends
nothing anywhere.

EDI collects a release graph from Jira and GitHub and reports what the data establishes.
It makes no risk assertions and no forecasts in this phase, and it never writes to Jira
or GitHub by any path.

There is nothing to install. Python 3.9+ and the standard library; `gh` is used for
GitHub and is already authenticated.

```bash
python3 -m edi --help
```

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
export JIRA_BASE_URL=https://example.atlassian.net
export JIRA_EMAIL=you@example.com
export JIRA_API_TOKEN_FILE=~/.jira-github-rollup/jira-token   # preferred
# or, less good:
export JIRA_API_TOKEN=...
```

```bash
chmod 600 ~/.jira-github-rollup/jira-token
```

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
2. **Delivery risk** — in Phase 0, a statement that risk was not assessed.
3. **Data confidence** — freshness against the configured threshold, estimate coverage,
   gaps by reason, and findings typed `planning-gap` or `data-quality`.

## 5. Where things are on disk

Everything is under `$EDI_HOME`, which defaults to `$JGR_HOME/edi` and so to
`~/.jira-github-rollup/edi`. Directories are `0700` and files `0600`.

```
~/.jira-github-rollup/edi/releases/<release-id>/
    delivery.db        the observation history — append-only across runs
    reports/           one set of four files per run id
    cache/             raw API payloads; disposable, overwritten freely
```

The database holds issue titles, assignees, release scope and status history. It is
outside the repository, which keeps it out of a commit, and it is `0600`, which keeps it
off other accounts on this machine. **Neither is encryption.** Deleting `cache/` is always
safe. Deleting `delivery.db` destroys the comparison baseline.

---

## 6. Scheduling a run on macOS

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
    <key>JIRA_BASE_URL</key><string>https://example.atlassian.net</string>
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
