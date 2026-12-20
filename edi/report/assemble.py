"""Assemble the report from the store, render it, and refuse to emit if the
renderings disagree.

The order matters. Everything is counted once in `tally`, every rendering is
produced from that one structure, and `cross_check` runs before anything
reaches a file. A disagreement raises rather than writing three files and one
wrong one.
"""

from __future__ import annotations

import os

from .._jgr import util as _util
from . import findings as findings_mod
from . import focus as focus_mod
from . import render as render_mod
from . import rollup as rollup_mod
from . import tally as tally_mod
# After the siblings above, deliberately: `edi.compare` imports `rollup` for
# the containment tree, so this is a cycle and it resolves only because that
# module is already bound by the time the imports below run.
from .. import assess as assess_mod
from .. import lifecycle as lifecycle_mod
from .. import rules as rules_mod

#: Format name -> (renderer, file extension).
FORMATS = {
    "markdown": (render_mod.markdown, "md"),
    "html": (render_mod.html_text, "html"),
    "json": (render_mod.json_text, "json"),
    "csv": (render_mod.csv_text, "csv"),
}


class ReportError(Exception):
    """The renderings disagreed, or there was nothing to report on."""


def build(store, config, run_id=None, now=None, baseline=None):
    """One report structure, from one run's stored observations.

    `baseline` names what to compare against and overrides the release
    config. An unavailable baseline is reported as unavailable; it is never a
    reason to refuse the report, because the current state is worth reading
    whether or not the history is there yet.
    """
    run = store.run(run_id) if run_id else store.latest_run(config.release_id)
    if run is None:
        raise ReportError(
            f"no collection run is stored for release {config.release_id!r}. "
            "Run `edi collect` first; an empty database is not a current one.")

    # One assessment, shared with `edi collect`: the comparison is where scope
    # change comes from, so re-deriving it here is how a risk section ends up
    # disagreeing with the change section it sits beside — or with the
    # findings the lifecycle stored for this same run.
    assessed = assess_mod.run_rules(store, config, run, baseline=baseline,
                                    now=now)
    states = assessed.states
    gaps = assessed.gaps
    memberships = assessed.memberships
    relationships = assessed.relationships
    dependencies = assessed.dependencies
    changes = assessed.changes
    found = assessed.findings
    rule_statuses = assessed.statuses

    counted = tally_mod.build(run, states, gaps, memberships, relationships,
                              config, now=now, dependencies=dependencies)
    rolled = rollup_mod.build(states, memberships, relationships, config)

    # Read, never advanced. `edi collect` moves the lifecycle on; rendering
    # the same run twice must not age a finding by a day.
    life = lifecycle_mod.for_report(
        store, config.release_id, run,
        detected_ids={finding.finding_id for finding in found})

    problems = rollup_mod.reconciliation_problems(rolled)
    if problems:
        # Not a warning. A rollup whose parts do not sum to its whole is a
        # bug, and publishing it would put a number in front of a director
        # that nobody can reconstruct.
        raise ReportError("the rollup does not reconcile: " + "; ".join(problems))

    dated = [_with_duration(finding.as_dict(), life) for finding in found]
    return {
        "release": {
            "id": config.release_id,
            "name": config.name,
            "product": config.product,
            "status": config.status,
            "milestones": config.milestones,
        },
        "collection": collection_block(run, gaps),
        "tally": counted,
        "rollup": _rollup_block(rolled),
        "changes": changes,
        "items": _items(states, memberships, relationships, rolled,
                        counted["blockers"]["byItem"]),
        "findings": dated,
        "findingsByCategory": {
            category: len(entries) for category, entries
            in findings_mod.by_category(found).items()
        },
        # A view over the two lists above and nothing else. It introduces no
        # finding of its own, which is why it is built from the dated
        # findings rather than from the store.
        "focus": focus_mod.build(dated, life["carried"], assessed.ruleset,
                                 limit=config.focus_areas),
        "lifecycle": life,
        "rules": rules_block(assessed.ruleset, rule_statuses),
        "generatedAt": _util.iso(now or _util.utcnow()),
    }


def _with_duration(body, life):
    """Attach how long this finding has been open, or say we cannot tell.

    A finding the store has never seen — a report over a run collected before
    the lifecycle existed, or one re-rendered from a database somebody copied
    without its history — reports `None`, which every rendering prints as
    `unknown`. It does not report zero: a finding dated today because nothing
    recorded it yesterday is the same lie as a count of zero for something
    nobody measured.
    """
    entry = life["byId"].get(body["findingId"])
    if entry is None:
        body.update(state=body["state"], openedAt=None, daysOpen=None,
                    firstRunId=None)
        return body
    body.update(state=entry["state"], openedAt=entry["openedAt"],
                daysOpen=entry["daysOpen"], firstRunId=entry["firstRunId"])
    return body


def rules_block(ruleset, statuses):
    """Every rule and what it managed to do. Never only the ones that fired.

    The three counts are kept apart for the reason the whole report is kept
    apart: a reader who cannot tell "checked and clean" from "could not
    check" has no way to know how much of the risk section to believe.
    """
    counts = {name: 0 for name in
              (rules_mod.EVALUATED, rules_mod.UNOBSERVABLE,
               rules_mod.INSUFFICIENT_HISTORY, "disabled")}
    for entry in statuses:
        counts[entry["status"]] = counts.get(entry["status"], 0) + 1
    return {"version": ruleset.version, "counts": counts, "rules": statuses}


def collection_block(run, gaps):
    """The freshness and completeness block. Never omitted, never empty.

    A complete run says so explicitly rather than leaving the section off,
    because a missing block and a clean one are indistinguishable to a reader
    and only one of them is good news.
    """
    counts = {}
    for gap in gaps:
        counts[gap["reason"]] = counts.get(gap["reason"], 0) + 1
    return {
        "runId": run["run_id"],
        "releaseId": run["release_id"],
        "configVersion": run["config_version"],
        "trigger": run["trigger"],
        "startedAt": run["started_at"],
        "collectedAt": run["finished_at"] or run["started_at"],
        "completeness": run["completeness"],
        "itemsObserved": run["items_observed"],
        "itemsUnreachable": run["items_unreachable"],
        "gapCount": run["gap_count"],
        "gapsByReason": counts,
        "requests": {"jira": run["requests_jira"],
                     "github": run["requests_github"]},
        "truncated": bool(run["truncated"]),
    }


def _rollup_block(rolled):
    """The rollup, without the node index.

    `nodes` is the same objects the tree already holds, keyed for the
    reconciliation check. Carrying it into the report would serialize every
    item twice and let a reader modify one copy.
    """
    return {key: value for key, value in rolled.items() if key != "nodes"}


def _items(states, memberships, relationships, rolled, blocked_by):
    roles = {}
    commitments = {}
    for row in memberships:
        roles.setdefault(row["item_id"], set()).add(row["role"])
        if row["role"] == "direct":
            commitments[row["item_id"]] = row["commitment"]
    mapped = tally_mod.mapped_ids(relationships)
    nodes = rolled["nodes"]

    out = []
    for row in states:
        held = sorted(roles.get(row["item_id"], ()))
        primary = "direct" if "direct" in held else (held[0] if held else "")
        node = nodes[row["item_id"]]
        out.append({
            "item_id": row["item_id"],
            "system": row["system"],
            "key": row["item_key"],
            "repo": row["repo"],
            "kind": row["kind"],
            "role": primary,
            "all_roles": ";".join(held),
            "commitment": commitments.get(row["item_id"], ""),
            "title": row["title"],
            "url": row["url"],
            "status_name": row["status_name"],
            "status_category": row["status_category"],
            "completion": node["completion"],
            "work_type": node["workType"],
            "rolls_up": node["subtree"]["total"],
            "tracking_model": row["tracking_model"],
            "tracking_confidence": row["tracking_confidence"],
            "upstream": tally_mod.upstream_status(row, mapped),
            # Blockers this run observed and could not call cleared. Empty is
            # a real empty: `tally.blockers` keys every item it saw one for.
            "blocked_by": ";".join(blocked_by.get(row["item_id"], ())),
            "assignee": row["assignee"],
            "estimate": row["estimate"],
            "access": row["access"],
        })
    return out


def render_all(report, formats=None):
    """Render every format and cross-check them. Raises on disagreement."""
    wanted = list(formats or FORMATS)
    unknown = [name for name in wanted if name not in FORMATS]
    if unknown:
        raise ReportError("unknown report format(s): " + ", ".join(unknown))

    # Every format is rendered whether or not it was asked for, so that the
    # cross-check runs on all four every time rather than only on the subset
    # somebody happened to request.
    rendered = {name: FORMATS[name][0](report) for name in FORMATS}
    problems = render_mod.cross_check(report, rendered)
    if problems:
        raise ReportError("the report renderings disagree: " + "; ".join(problems))
    return {name: rendered[name] for name in wanted}


def write(report, folder, formats=None, stem=None):
    """Write the requested formats to disk. Nothing is sent anywhere else."""
    rendered = render_all(report, formats)
    stem = stem or report["collection"]["runId"]
    return write_rendered(rendered, folder, stem,
                          {name: FORMATS[name][1] for name in FORMATS})


def write_rendered(rendered, folder, stem, extensions):
    """The one place a report or a briefing reaches the filesystem.

    Shared so the permissions are too: a report is a list of real issue
    titles and a briefing is the same list shortened, and a second copy of
    this loop is how one of them ends up world-readable.
    """
    os.makedirs(folder, mode=0o700, exist_ok=True)
    written = {}
    for name, text in rendered.items():
        path = os.path.join(folder, f"{stem}.{extensions[name]}")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(path, 0o600)
        written[name] = path
    return written
