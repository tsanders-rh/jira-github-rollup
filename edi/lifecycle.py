"""What happens to a finding between runs.

`edi/rules/` answers "is this true now". This module answers "is it the same
problem as yesterday, how long has it been there, and — the part that needs
the care — did it go away, or did we merely stop being able to see it".

Three sentences the rest of the file exists to keep true:

- **A finding detected again is the same finding, with a longer duration.**
  Identity is `sha256(rule_id + subject_id + variant)` and the wording is not
  in it, so rephrasing a rule cannot open a second finding or close the first.
- **A finding is resolved only when this run looked and did not find it.**
  Looking is three conditions at once: the run is `complete`, the rule that
  produced the finding was *evaluated* this run, and — when the finding names
  a subject — that subject was readable this run. Anything less is
  `unobservable`, which keeps the duration and keeps the finding on the books.
- **A `failed` run resolves nothing at all.** It is the first of those three
  and it is checked for every finding before anything else is.

Two consequences worth stating, because both look like bugs from the outside:

- An item that left the release stops being readable, so findings about it go
  `unobservable` rather than `resolved`. That is deliberate. Scope leaving a
  release is not a problem being fixed, and this is the same refusal
  `edi/compare.py` makes about `removed`.
- A rule that was switched off since the last run is `disabled`, not
  `evaluated`, so its findings park at `unobservable`. Suppressing a check
  does not close what it found.

The lifecycle advances exactly once per collection, from `edi collect`.
`edi report` reads it and never moves it, so rendering the same run twice
cannot age a finding by a day.
"""

from __future__ import annotations

from . import assess as assess_mod
from . import model
from ._jgr import util as _util
from .report import findings as findings_mod

OPEN = "open"
ACKNOWLEDGED = "acknowledged"
RESOLVED = "resolved"
REOPENED = "reopened"
UNOBSERVABLE = "unobservable"

#: The states in which a finding is still on the books and still gets looked
#: for. `resolved` is not among them: a closed finding is not re-examined
#: every run, it is reopened by being detected again.
ACTIVE = (OPEN, ACKNOWLEDGED, REOPENED, UNOBSERVABLE)


def next_state(previous, detected, resolvable):
    """The only place a finding's state moves. `previous` is None when new.

    `acknowledged` survives re-detection on purpose. Nothing in this build
    sets it — there is no `edi acknowledge` yet — but the transition is here
    so that when there is, a finding somebody has accepted does not silently
    revert to `open` the next morning and reappear at the top of the briefing.
    """
    if detected:
        if previous is None:
            return OPEN
        if previous == RESOLVED:
            return REOPENED
        if previous == UNOBSERVABLE:
            # We can see it again, and it is still true.
            return OPEN
        return previous
    if previous == RESOLVED:
        return RESOLVED
    return RESOLVED if resolvable else UNOBSERVABLE


def resolution_block(run, row, evaluated, readable):
    """Why this run may not close `row`, or None if it may.

    Returned as a sentence rather than a boolean because the sentence is the
    output: it is stored on the observation and printed in the report, so a
    reader can tell a finding that is parked from one that is still live.
    """
    if run["completeness"] != "complete":
        return (f"the collection was {run['completeness']}, and a run that "
                "did not finish is not evidence that a problem is gone")
    if row["rule_id"] not in evaluated:
        return (f"the rule `{row['rule_id']}` did not run this collection, so "
                "nothing looked for this finding")
    if row["subject_id"] and row["subject_id"] not in readable:
        return (f"{row['subject'] or row['subject_id']} could not be read this "
                "collection, so its absence from the findings is not an "
                "observation about it")
    return None


def plan(stored, found, run, evaluated, readable, stamp):
    """Decide every finding's next state. Pure; the store is not touched.

    Returns `(rows, observations, summary)`. `rows` are `risk_finding` rows
    ready to upsert, `observations` are this run's `risk_observation` rows,
    and `summary` is what the CLI prints.

    Findings already `resolved` and not detected again are left entirely
    alone — no row, no observation. They are closed, and writing a sighting
    every morning for a problem nobody is looking at any more would bury the
    sightings that mean something.
    """
    run_id = run["run_id"]
    rows = []
    observations = []
    summary = {"opened": [], "reopened": [], "redefined": [], "resolved": [],
               "unobservable": [], "persisting": []}

    detected = {}
    for finding in found:
        detected[finding.finding_id] = finding

    for finding_id in sorted(detected):
        row = _detected_row(detected[finding_id], stored.get(finding_id),
                            run_id, stamp, summary)
        rows.append(row)
        observations.append(_observation(row, run_id, stamp, row["detail"]))

    for finding_id in sorted(stored):
        if finding_id in detected:
            continue
        prior = stored[finding_id]
        if prior["state"] not in ACTIVE:
            continue
        reason = resolution_block(run, prior, evaluated, readable)
        row = _absent_row(prior, run_id, stamp, reason, summary)
        rows.append(row)
        observations.append(_observation(row, run_id, stamp, reason or
                                         prior["detail"]))

    return rows, observations, summary


def _detected_row(finding, prior, run_id, stamp, summary):
    row = {
        "finding_id": finding.finding_id,
        "rule_id": finding.rule_id or "",
        "rules_version": finding.rule_version or "",
        "category": finding.category,
        "severity": finding.severity,
        "confidence": finding.confidence,
        "subject_id": finding.subject_id,
        "subject": finding.subject,
        "subject_url": finding.subject_url,
        "variant": finding.variant,
        "title": finding.title,
        "detail": finding.detail,
        "evidence": finding.provenance,
        "action": finding.action,
        "owner": finding.owner or findings_mod.UNASSIGNED,
        "last_run_id": run_id,
        "resolved_at": None,
    }
    restart = {"state": OPEN, "first_run_id": run_id, "opened_at": stamp,
               "changed_at": stamp}

    if prior is None:
        summary["opened"].append(finding.finding_id)
        row.update(restart)
        return row

    if prior["rules_version"] != row["rules_version"]:
        # Changing a rule invalidates the findings it produced rather than
        # silently reinterpreting them. The identity and the sighting history
        # are kept — it is the same subject and the same question — but the
        # duration restarts, because "open for 40 days" would otherwise be a
        # claim about a rule that did not exist for 39 of them.
        summary["redefined"].append(finding.finding_id)
        row.update(restart)
        return row

    state = next_state(prior["state"], detected=True, resolvable=False)
    row.update({
        "state": state,
        "first_run_id": prior["first_run_id"],
        "opened_at": prior["opened_at"],
        "changed_at": stamp if state != prior["state"] else prior["changed_at"],
    })
    if prior["state"] == RESOLVED:
        summary["reopened"].append(finding.finding_id)
        # The duration restarts and `first_run_id` does not. They answer two
        # different questions — how long has this been true *this time*, and
        # has it happened before — and a problem that was fixed in March and
        # came back in November has not been open since March.
        row["opened_at"] = stamp
    else:
        summary["persisting"].append(finding.finding_id)
    return row


def _absent_row(prior, run_id, stamp, reason, summary):
    state = next_state(prior["state"], detected=False,
                       resolvable=reason is None)
    row = dict(prior)
    row["last_run_id"] = run_id
    row["state"] = state
    row["changed_at"] = stamp if state != prior["state"] else prior["changed_at"]
    if state == RESOLVED:
        summary["resolved"].append(prior["finding_id"])
        row["resolved_at"] = stamp
    else:
        summary["unobservable"].append(prior["finding_id"])
        # Never stamped for an unobservable finding. A resolution date on
        # something nobody could look at is the single most misleading cell
        # this table could carry.
        row["resolved_at"] = None
    return row


def _observation(row, run_id, stamp, detail):
    return {
        "run_id": run_id,
        "finding_id": row["finding_id"],
        "state": row["state"],
        "severity": row["severity"],
        "confidence": row["confidence"],
        "observed_at": stamp,
        "detail": detail,
    }


def advance(store, config, run, assessment=None, now=None):
    """Move the lifecycle on by one collection. The only writer in this file.

    Refuses to run for anything but the newest stored run for the release. A
    `--run-id` retry of yesterday's collection is a legitimate thing to do and
    a legitimate thing to re-record, but replaying it *through the lifecycle*
    would date today's findings from yesterday and resolve the ones today
    found. The run is stored either way; only the lifecycle holds still.
    """
    stamp = _util.iso(now or _util.utcnow())
    release_id = config.release_id
    newest = store.latest_run(release_id)
    if newest and (newest["started_at"], newest["run_id"]) > \
            (run["started_at"], run["run_id"]):
        return {
            "runId": run["run_id"], "advanced": False,
            "reason": (f"run `{newest['run_id']}` is newer, so the finding "
                       "lifecycle is already past this collection. The run "
                       "itself was recorded; nothing was aged or resolved."),
            "opened": [], "reopened": [], "redefined": [], "resolved": [],
            "unobservable": [], "persisting": [],
        }

    if assessment is None:
        assessment = assess_mod.run_rules(store, config, run, now=now)
    stored = {row["finding_id"]: row
              for row in store.findings(release_id)}
    rows, observations, summary = plan(
        stored, assessment.findings, run, assessment.evaluated,
        assessment.readable, stamp)
    store.record_findings(release_id, run["run_id"], rows, observations)

    summary["runId"] = run["run_id"]
    summary["advanced"] = True
    summary["reason"] = None
    summary["tracked"] = len(rows)
    return summary


def for_report(store, release_id, run, detected_ids=()):
    """The stored lifecycle as of one run, for the report to render.

    Reads only. Every number here comes from `risk_observation` rows written
    for *this* run, so reporting an older run shows that run's durations
    rather than today's — a report regenerated for last Tuesday should say
    what last Tuesday said.
    """
    observations = store.finding_observations(run["run_id"])
    if not observations:
        return {
            "advanced": False,
            "reason": ("the finding lifecycle was not advanced for this run, "
                       "so no finding has a duration yet. `edi collect` "
                       "advances it; `edi report` only reads it."),
            "tracked": 0,
            "counts": {name: 0 for name in model.FINDING_STATES},
            "byId": {},
            "carried": [],
            "resolvedThisRun": [],
        }

    detected = set(detected_ids)
    counts = {name: 0 for name in model.FINDING_STATES}
    by_id = {}
    carried = []
    resolved = []
    for row in observations:
        entry = _entry(row, run)
        counts[row["state"]] = counts.get(row["state"], 0) + 1
        by_id[row["finding_id"]] = entry
        if row["state"] == RESOLVED:
            resolved.append(entry)
        elif row["finding_id"] not in detected:
            carried.append(entry)
    return {
        "advanced": True,
        "reason": None,
        "tracked": len(observations),
        "counts": counts,
        "byId": by_id,
        "carried": carried,
        "resolvedThisRun": resolved,
    }


def _entry(row, run):
    """One stored finding as the report reads it.

    `action` and `owner` come along for the same reason they are required on
    a `Finding`: a finding this run could not re-check still needs a next step
    and somebody to take it, and the focus list ranks it beside the ones that
    were detected today.
    """
    return {
        "findingId": row["finding_id"],
        "ruleId": row["rule_id"],
        "category": row["category"],
        "severity": row["severity"],
        "confidence": row["confidence"],
        "state": row["state"],
        "title": row["title"],
        "subject": row["subject"],
        "subjectUrl": row["subject_url"],
        "action": row["action"],
        "owner": row["owner"],
        "openedAt": row["opened_at"],
        "daysOpen": _util.days_between(run["started_at"], row["opened_at"]),
        "firstRunId": row["first_run_id"],
        "resolvedAt": row["resolved_at"],
        "detail": row["detail"],
    }


