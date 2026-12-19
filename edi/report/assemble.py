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
from . import render as render_mod
from . import tally as tally_mod

#: Format name -> (renderer, file extension).
FORMATS = {
    "markdown": (render_mod.markdown, "md"),
    "html": (render_mod.html_text, "html"),
    "json": (render_mod.json_text, "json"),
    "csv": (render_mod.csv_text, "csv"),
}


class ReportError(Exception):
    """The renderings disagreed, or there was nothing to report on."""


def build(store, config, run_id=None, now=None):
    """One report structure, from one run's stored observations."""
    run = store.run(run_id) if run_id else store.latest_run(config.release_id)
    if run is None:
        raise ReportError(
            f"no collection run is stored for release {config.release_id!r}. "
            "Run `edi collect` first; an empty database is not a current one.")

    states = store.states(run["run_id"])
    gaps = store.gaps(run["run_id"])
    memberships = store.memberships(config.release_id)
    relationships = store.relationships(run["run_id"])

    counted = tally_mod.build(run, states, gaps, memberships, relationships,
                              config, now=now)
    found = findings_mod.detect(states, memberships, relationships, gaps, config)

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
        "items": _items(states, memberships, relationships),
        "findings": [finding.as_dict() for finding in found],
        "findingsByCategory": {
            category: len(entries) for category, entries
            in findings_mod.by_category(found).items()
        },
        "generatedAt": _util.iso(now or _util.utcnow()),
    }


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


def _items(states, memberships, relationships):
    roles = {}
    commitments = {}
    for row in memberships:
        roles.setdefault(row["item_id"], set()).add(row["role"])
        if row["role"] == "direct":
            commitments[row["item_id"]] = row["commitment"]
    mapped = tally_mod.mapped_ids(relationships)

    out = []
    for row in states:
        held = sorted(roles.get(row["item_id"], ()))
        primary = "direct" if "direct" in held else (held[0] if held else "")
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
            "tracking_model": row["tracking_model"],
            "tracking_confidence": row["tracking_confidence"],
            "upstream": tally_mod.upstream_status(row, mapped),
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
    os.makedirs(folder, mode=0o700, exist_ok=True)
    written = {}
    for name, text in rendered.items():
        path = os.path.join(folder, f"{stem}.{FORMATS[name][1]}")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(path, 0o600)
        written[name] = path
    return written
