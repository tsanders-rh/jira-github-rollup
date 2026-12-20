# EDI quickstart

Zero to a first briefing. Ten steps, about thirty minutes, most of it spent writing one
configuration file. `docs/edi-operations.md` is the reference; this is the path through it.

Nothing here writes to Jira or GitHub, and nothing leaves the machine except the read
requests EDI makes to the two systems you point it at.

---

## Before you start

Python 3.9 or later and `gh`, already authenticated. There is nothing to install, no
virtualenv, no dependency and no build step.

```bash
cd /path/to/jira-github-rollup
python3 -m edi --help
```

You should see five subcommands — `validate`, `collect`, `report`, `brief`, `runs` — and
the exit codes. If `python3 -m edi` is not found, you are in the wrong directory: EDI runs
from the repository root, not from an installed location.

---

## 1. Look at the output before you configure anything

Two sample files are committed, generated from a synthetic release that is deliberately
messy — an epic tracked only in Jira, one whose children could not be read, a done epic
with an open child, a declared blocker and a prose one.

```bash
less examples/edi-sample-briefing.md    # the six-section daily briefing
less examples/edi-sample-report.md      # the full report the briefing projects from
```

Regenerate them yourself to prove the pipeline runs end to end on your machine, offline,
with no credential:

```bash
python3 tests/make_edi_sample.py
```

```
wrote …/examples/edi-sample-report.md (partial, 14 items, 11 findings)
wrote …/examples/edi-sample-briefing.md (6 claims, 93 words)
```

If that works, everything from here is configuration and credentials.

---

## 2. Find out which Jira you have

**Do this before anything else.** This build speaks Jira **Cloud** only: every path is
`/rest/api/3/…` and search uses Cloud's token-paginated `/rest/api/3/search/jql`. A Data
Center or Server site serves `/rest/api/2/` and returns 404 for all of it — the run
records a gap per seed, collects nothing and exits `3`, which looks exactly like a bad
credential.

```bash
SITE=https://your-site.example.com
for v in 2 3; do curl -s -o /dev/null -w "v$v=%{http_code}\n" "$SITE/rest/api/$v/serverInfo"; done
```

| Result | What it means |
| --- | --- |
| `v3=200` | Cloud. Continue. |
| `v2=200 v3=404` | Data Center or Server. **Stop** — `edi/sources/jira.py` needs a dialect added first: the path prefix and the pagination form. Nothing else is affected. |
| both 401/403 | The site needs auth even for `serverInfo`. Come back to this after step 3. |

---

## 3. Get a token and put it in a file

```bash
mkdir -p ~/.jira-github-rollup
umask 077
printf '%s' 'PASTE_TOKEN_HERE' > ~/.jira-github-rollup/jira-token
chmod 600 ~/.jira-github-rollup/jira-token
export JIRA_API_TOKEN_FILE=~/.jira-github-rollup/jira-token
```

The file form is preferred so the token is never in `ps` output or your shell history.
`JIRA_API_TOKEN` works too and is worse.

- **Jira Cloud:** an API token, plus `export JIRA_EMAIL=you@example.com`. With an email
  present the client sends Basic auth.
- **Data Center:** a personal access token and **no** `JIRA_EMAIL`. Without an email the
  client sends `Bearer`; a leftover email turns a working PAT into a 401.

You do not need to export `JIRA_BASE_URL` for the CLI — the base URL comes from the
configuration file in the next step. GitHub needs nothing; EDI uses your existing `gh`
login and checks every invocation against a read allow-list before the subprocess starts.

A read-only service account is the right credential here. EDI refuses to write by its own
code, but that protects you against EDI, not against anything else using the same token.

---

## 4. Write the release configuration

```bash
cp config/releases/example-3.7.json config/releases/my-release.json
$EDITOR config/releases/my-release.json
```

`config/releases/*.json` is gitignored apart from `example-*`, so a real configuration
naming internal projects and people stays out of git.

What you have to change:

| Field | What to put there |
| --- | --- |
| `release.id` | A slug. It names the database directory, so keep it stable. |
| `release.name`, `product` | What a human calls this release. |
| `milestones[]` | Dates you have. `"target": null` is legitimate and reports as `unknown` — better than a guessed date. `kind` is `working-target` or `committed`. |
| `jira.baseUrl` | The site. This is where the CLI gets it, not the environment. |
| `jira.seeds[]` | One entry per JQL entry point. `role: "direct"` is committed release scope; `"dependency"` is work you depend on. Several seeds across several projects is the normal case. |
| `jira.fields.estimate` | The story-points custom field **id on your site** (`customfield_…`). Wrong id means estimate coverage reports as missing, not as an error. |
| `jira.statusOverrides` | Any status your site uses that Jira's own category gets wrong, e.g. `{"Release Pending": "done"}`. |
| `github.organizations`, `repositories` | The allow-list. A repository not named here is `not-configured`, which is reported as a scope decision rather than a failure. |
| `commitment.labels` | Label → `committed` / `stretch` / `deferred`. Leave `fixVersionImplies` as `null`: being in a fix version is not the same as being committed. |
| `ownership.releaseOwner` | Who findings default to. |
| `mappings[]` | Only for a Jira→GitHub link that does not exist in Jira. Each needs an `approvedBy`, because it is a human assertion. Nothing in EDI ever guesses a mapping from a title. Delete the example entry. |

Leave `traversal` and `reporting` alone for the first run.

---

## 5. Validate

```bash
python3 -m edi validate --config config/releases/my-release.json
```

```
my-release: configuration is valid
  name            …
  config version  sha256:94772f4bf71605e085e4af354b03e4e8
  seeds           2
    - release-scope [direct] project = … AND fixVersion = "…"
  …
  database        /Users/you/.jira-github-rollup/edi/releases/my-release/delivery.db
```

Writes nothing. Every problem is reported at once, with a JSON path and a hint — so fix
them in one pass rather than one per run. The config version is a hash of the document,
recorded on every run, so a report can always be traced to the configuration that made it.

---

## 6. Dry run

```bash
python3 -m edi collect --config config/releases/my-release.json --dry-run
```

Prints the seeds it would search, the traversal ceilings, the GitHub allow-list and the
paths it would write. **Touches nothing.** The line to check first:

```
  jira credential absent
```

If it says that, step 3 did not take — the shell you exported in is not the shell you are
running in, or the file is unreadable.

---

## 7. Collect

```bash
python3 -m edi collect --config config/releases/my-release.json -v
```

| Exit | Meaning | What to do |
| --- | --- | --- |
| `0` | `complete` | Nothing. |
| `1` | `partial` — some branches unreadable, **run still persisted with its gaps** | Read the gaps. The counts are real but a floor. |
| `2` | Usage error | Check the command line. |
| `3` | `failed` — nothing useful collected | Credential, connectivity, or the dialect in step 2. |
| `4` | Config or runtime error | The message names it. |

**Expect `1` on a first run.** A scheduled job that treats everything non-zero as broken
throws away the most common useful result.

---

## 8. Read the briefing

```bash
python3 -m edi brief --config config/releases/my-release.json --stdout markdown
```

Six sections, always in this order: what the data shows, what changed, what is at risk,
what is blocked, where to look first, and how much of this to believe. It opens with a
summary under a 120-word budget where every claim names the part of the run it was read
from.

The first run has nothing to compare against, so section 2 says exactly that — *"Nothing
is compared: there is no baseline run to compare against"* — rather than presenting the
whole release as new.

`edi report` writes the long form the briefing projects from. Both write Markdown, HTML,
JSON and CSV from one tally, cross-checked against each other before anything reaches
disk; if they disagree the command fails rather than writing three right files and one
wrong one.

---

## 9. Calibrate

The first briefing is a list of things to fix in the configuration, not a management
artifact. Work through it in this order:

1. **Scope.** Is the direct-scope item count the number you expect? If not, the seed JQL
   is wrong — that is the denominator under every percentage.
2. **Gaps by reason** (section 6). `forbidden` is the credential's read scope.
   `not-configured` is a repository missing from the allow-list. A ceiling is
   `traversal` being too tight.
3. **Statuses.** Anything landing in the wrong bucket needs a `statusOverrides` entry.
4. **Estimates.** "Estimate coverage: 0/N" usually means the wrong custom field id.
5. **Rules that could not run** (section 3, by name). Each says why. Some will stay
   unobservable in this build and say so rather than reporting zero.

Then edit the config and collect again. Re-running is cheap and append-only: a new run
never overwrites an old one.

---

## 10. Get a baseline

Change detection needs two collections. Run it again tomorrow — same command — and
section 2 fills in with typed changes against the previous run.

```bash
python3 -m edi collect --config config/releases/my-release.json
python3 -m edi brief   --config config/releases/my-release.json --stdout markdown
python3 -m edi runs    --config config/releases/my-release.json      # what you have so far
```

`--baseline` takes `previous`, `yesterday`, `first`, `<n>-days`, a `YYYY-MM-DD` date or a
run id. A baseline that does not exist is named as unavailable rather than silently
falling back.

Two weeks of daily collection is the smallest sample that shows whether the morning
briefing is worth reading. `docs/edi-operations.md` §7 has a launchd job for it; nothing
is scheduled until you install it.

---

## Where everything lands

```
~/.jira-github-rollup/edi/releases/<release-id>/
    delivery.db                       the history. Append-only; 0600
    cache/                            raw API payloads, disposable
    reports/<run-id>.md .html .json .csv
            <run-id>-briefing.md .html .json .csv
```

Directories are `0700`, files `0600`. Override the root with `$EDI_HOME`, or a single run
with `--db` and `--out`. The database holds issue titles, owners and release scope and the
reports are internal management artifacts — `.gitignore` covers the case where someone
points `--out` at the working tree, but the defaults already keep both outside the repo.

---

## When it does not work

| What you see | Usually |
| --- | --- |
| `jira credential absent` in the dry run | `JIRA_API_TOKEN_FILE` not exported in this shell, or the file is unreadable |
| Exit `3`, every seed a gap, 404s | The Cloud-vs-Data-Center check in step 2 |
| Exit `3`, 401 on a Data Center PAT | `JIRA_EMAIL` is set. Unset it — with an email the client sends Basic auth |
| Exit `1` with `forbidden` gaps | The credential cannot read some projects. Real information; the report says which |
| Direct scope is 0 | The seed JQL returns nothing, or returns things the credential cannot read. Run the JQL in Jira's own UI |
| `Estimate coverage: 0/N` | Wrong `jira.fields.estimate` id for this site |
| A rule reported `unobservable` | By design — it names what it needed and did not get. A rule that quietly produced nothing would read exactly like a rule that passed |
| Nothing in "what changed" | Only one collection exists. Section 2 says so |

Deeper reference: `docs/edi-operations.md`. Field-by-field validation errors come from
`edi validate` itself, with a JSON path and a hint for each.
