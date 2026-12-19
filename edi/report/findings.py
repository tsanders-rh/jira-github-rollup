"""Findings: what the data says is missing, and what the data cannot say.

Two categories only in this phase — `planning-gap` and `data-quality`. There
are no risk assertions here, and that is a deliberate limit rather than an
omission: deciding that a release is in trouble requires judgements this build
does not make, and a `potential-risk` row produced by counting would be exactly
the confidently-wrong table cell the whole design exists to avoid.

Three rules the detectors below are written against:

- **A missing GitHub mapping is not a defect when Jira-native execution is
  observable.** It is an upstream dimension that cannot be assessed, reported
  as such in the traceability counts and not as a finding against the epic.
- **Missing estimates are planning confidence, never schedule risk.** One
  aggregate finding about coverage, no severity above `low`, no implication
  about a date.
- **Nothing unobservable produces a finding that reads as a fact.** An item we
  could not read yields a `data-quality` finding naming the access failure, at
  the confidence the access state supports.
"""

from __future__ import annotations

from .. import model
from .._jgr import util as _util
from .tally import mapped_ids, upstream_status

#: Statuses that mean a child is not finished, for the parent/child
#: contradiction check. `not_planned` is excluded: a parent can legitimately be
#: done with a descoped child under it.
UNFINISHED = ("todo", "in_progress")


class Finding:
    """One finding. Every field below is required for it to be actionable."""

    __slots__ = ("category", "severity", "confidence", "subject_id", "subject",
                 "subject_url", "title", "detail", "provenance", "action",
                 "owner", "state")

    def __init__(self, category, severity, confidence, title, detail,
                 provenance, action, owner=None, subject_id=None, subject=None,
                 subject_url=None, state="open"):
        for value, allowed, label in (
            (category, model.FINDING_CATEGORIES, "finding category"),
            (severity, model.SEVERITIES, "severity"),
            (confidence, model.CONFIDENCE, "confidence"),
            (state, model.FINDING_STATES, "finding state"),
        ):
            if value not in allowed:
                raise ValueError(f"{value!r} is not a permitted {label}")
        if category not in ("planning-gap", "data-quality"):
            raise ValueError(
                f"{category!r} is a risk assertion, and this build does not "
                "make them. Phase 0 reports planning gaps and data quality.")
        self.category = category
        self.severity = severity
        self.confidence = confidence
        self.title = title
        self.detail = detail
        self.provenance = provenance
        self.action = action
        self.owner = owner
        self.subject_id = subject_id
        self.subject = subject
        self.subject_url = subject_url
        self.state = state

    @property
    def finding_id(self):
        return _util.sha256([self.category, self.subject_id or "", self.title])

    def as_dict(self):
        return {
            "findingId": self.finding_id,
            "category": self.category,
            "severity": self.severity,
            "confidence": self.confidence,
            "subjectId": self.subject_id,
            "subject": self.subject,
            "subjectUrl": self.subject_url,
            "title": self.title,
            "detail": self.detail,
            "provenance": self.provenance,
            "action": self.action,
            "owner": self.owner or UNASSIGNED,
            "state": self.state,
        }


#: What an unowned action says. Not a name this code invented, and not blank.
UNASSIGNED = "unassigned — set ownership.releaseOwner"

_SEVERITY_ORDER = {name: index for index, name in enumerate(model.SEVERITIES)}


def detect(states, memberships, relationships, gaps, config):
    """Every detector, in one list, ordered most severe first."""
    by_item = {row["item_id"]: row for row in states}
    roles = {}
    commitments = {}
    for row in memberships:
        roles.setdefault(row["item_id"], set()).add(row["role"])
        if row["role"] == "direct":
            commitments[row["item_id"]] = row["commitment"]
    direct = [item for item in sorted(by_item) if "direct" in roles.get(item, ())]
    owners = config.ownership

    found = []
    found.extend(_upstream_findings(direct, by_item, relationships, owners))
    found.extend(_unowned_committed(direct, by_item, commitments, owners))
    found.extend(_contradictory_status(by_item, relationships, owners))
    found.extend(_undetermined_tracking(direct, by_item, owners))
    found.extend(_unreadable_items(by_item, owners))
    found.extend(_estimation_coverage(direct, by_item, owners))
    found.extend(_collection_gaps(gaps, owners))
    found.sort(key=lambda finding: (_SEVERITY_ORDER[finding.severity],
                                    finding.category, finding.title))
    return found


def _owner_of(owners, item_id=None):
    if item_id and owners["items"].get(item_id):
        return owners["items"][item_id]
    return owners["releaseOwner"]


def _subject(row):
    if row is None:
        return (None, None, None)
    label = row["item_key"] if row["system"] == "jira" else \
        f"{row['repo']}#{row['item_key']}"
    return (row["item_id"], label, row["url"])


# --- detectors ------------------------------------------------------------


def _upstream_findings(direct, by_item, relationships, owners):
    """A missing link is only a gap where nothing is executing anywhere."""
    mapped = mapped_ids(relationships)
    out = []
    for item in direct:
        row = by_item[item]
        if upstream_status(row, mapped) != "gap":
            continue
        subject_id, label, url = _subject(row)
        out.append(Finding(
            "planning-gap", "medium", "high",
            f"{label} has no upstream mapping and no observable execution",
            "No human-created Jira→GitHub link was found and no child in "
            "either system has moved, so there is nothing to point at and "
            "nothing to measure. This is not a claim that the work has not "
            "started — only that this collection cannot see it.",
            "absence of an upstream_mapping edge, and a tracking model of "
            f"{row['tracking_model']!r} derived from observed movement",
            f"Add the upstream link to {label} in Jira, or confirm the work "
            "is tracked somewhere this collection does not reach.",
            owner=_owner_of(owners, item), subject_id=subject_id,
            subject=label, subject_url=url))
    return out


def _unowned_committed(direct, by_item, commitments, owners):
    unowned = []
    for item in direct:
        if commitments.get(item) != "committed":
            continue
        row = by_item[item]
        if row["access"] != "ok":
            continue  # covered by the access finding; not an ownership claim
        if row["assignee"] or owners["items"].get(item):
            continue
        unowned.append(row)
    if not unowned:
        return []
    labels = ", ".join(_subject(row)[1] for row in unowned[:10])
    extra = "" if len(unowned) <= 10 else f" and {len(unowned) - 10} more"
    return [Finding(
        "planning-gap", "medium", "high",
        f"{len(unowned)} committed item(s) have no owner",
        f"Committed scope with no assignee and no configured owner: {labels}"
        f"{extra}.",
        "the assignee field, and the ownership block in the release config",
        "Assign an owner in Jira, or map the item in the config's ownership "
        "block.",
        owner=_owner_of(owners))]


def _contradictory_status(by_item, relationships, owners):
    """A parent reported done over children that are not.

    Reported as data quality, not as risk. The honest statement is that two
    fields disagree; which one is wrong is not something this build knows.
    """
    out = []
    for edge in relationships:
        if edge["kind"] not in ("parent", "sub_issue"):
            continue
        if edge.get("state", "present") != "present":
            continue
        parent = by_item.get(edge["source_id"])
        child = by_item.get(edge["target_id"])
        if parent is None or child is None:
            continue
        if parent["status_category"] != "done":
            continue
        if child["status_category"] not in UNFINISHED:
            continue
        subject_id, label, url = _subject(parent)
        child_label = _subject(child)[1]
        out.append(Finding(
            "data-quality", "medium", "high",
            f"{label} is done while {child_label} is not",
            f"{label} is in the done category and its child {child_label} is "
            f"{child['status_category']}. One of the two statuses is stale.",
            f"{edge['kind']} edge via {edge['provenance']}",
            f"Reconcile the status of {label} and {child_label} in Jira.",
            owner=_owner_of(owners, parent["item_id"]), subject_id=subject_id,
            subject=label, subject_url=url))
    return out


def _undetermined_tracking(direct, by_item, owners):
    undetermined = [by_item[item] for item in direct
                    if by_item[item]["tracking_model"] == "unknown"]
    if not undetermined:
        return []
    labels = ", ".join(_subject(row)[1] for row in undetermined[:10])
    return [Finding(
        "data-quality", "low", "high",
        f"{len(undetermined)} item(s) have an undetermined tracking model",
        "Neither system showed enough to say where execution is tracked: "
        f"{labels}. Counted as unknown, not as unstarted.",
        "derived tracking model, from observed movement in each system",
        "Check whether the upstream repository is in the configured "
        "allow-list and whether the collection credential can read it.",
        owner=_owner_of(owners))]


def _unreadable_items(by_item, owners):
    out = []
    buckets = {}
    for row in by_item.values():
        if row["access"] == "ok":
            continue
        buckets.setdefault(row["access"], []).append(row)
    for access in sorted(buckets):
        rows = buckets[access]
        labels = ", ".join(_subject(row)[1] for row in rows[:10])
        out.append(Finding(
            "data-quality",
            "high" if access in ("forbidden", "error") else "medium",
            "high",
            f"{len(rows)} item(s) could not be read ({access})",
            f"Recorded as unknown rather than as absent or unstarted: {labels}.",
            f"access state {access!r} from the source adapter",
            "Confirm the collection credential's read scope for these "
            "projects and repositories."
            if access == "forbidden" else
            "Confirm these items still exist and are in the configured scope.",
            owner=_owner_of(owners)))
    return out


def _estimation_coverage(direct, by_item, owners):
    """Coverage, phrased as planning confidence and nothing else."""
    readable = [by_item[item] for item in direct
                if by_item[item]["access"] == "ok"]
    missing = [row for row in readable if row["estimate"] is None]
    if not missing:
        return []
    return [Finding(
        "planning-gap", "low", "high",
        f"{len(missing)} of {len(readable)} readable items carry no estimate",
        "Estimation coverage limits how much can be said about planning, and "
        "nothing more. This build makes no claim about effort remaining or "
        "about any date, and a missing estimate is not evidence of schedule "
        "risk.",
        "the configured estimate field, read per item",
        "Estimate the items if the planning question matters; otherwise "
        "record that this release is tracked by count.",
        owner=_owner_of(owners))]


def _collection_gaps(gaps, owners):
    if not gaps:
        return []
    counts = {}
    for gap in gaps:
        counts[gap["reason"]] = counts.get(gap["reason"], 0) + 1
    out = []
    for reason in sorted(counts):
        subjects = ", ".join(sorted({gap["subject"] for gap in gaps
                                     if gap["reason"] == reason})[:10])
        out.append(Finding(
            "data-quality",
            "high" if reason in ("forbidden", "transport-error") else "medium",
            "high",
            f"{counts[reason]} collection gap(s): {reason}",
            f"The walk could not complete at: {subjects}. Everything below "
            "these points is unobserved, not empty.",
            f"collection gap reason {reason!r}, recorded by the walk",
            _ACTIONS.get(reason, "Investigate the gap before relying on the "
                                 "counts above."),
            owner=_owner_of(owners)))
    return out


_ACTIONS = {
    "forbidden": "Confirm the collection credential's read scope.",
    "missing": "Confirm the item still exists, or remove it from the config.",
    "rate-limited": "Re-run later, or reduce the traversal breadth.",
    "depth-ceiling": "Raise traversal.maxDepth if work lives below this level.",
    "breadth-ceiling": "Raise traversal.maxChildrenPerNode, or narrow the seed.",
    "node-ceiling": "Raise traversal.maxNodes, or split the release config.",
    "transport-error": "Check connectivity and re-run; the counts above are "
                       "incomplete until it succeeds.",
    "not-configured": "Add the organization or repository to the config's "
                      "allow-list if it is in scope.",
    "unparseable": "Report the payload shape; the adapter could not read it.",
}


def by_category(found):
    """Grouped, never summed. The two categories are different claims."""
    grouped = {name: [] for name in ("planning-gap", "data-quality")}
    for finding in found:
        grouped[finding.category].append(finding)
    return grouped
