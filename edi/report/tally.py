"""The one tally every rendering is built from.

Counting rules live here rather than in the renderers, because four copies of
a counting rule is four chances for the HTML to disagree with the Markdown
about how much of the release is done.

Two rules shape all of it:

- **Unknown is a bucket, not a zero.** `status_category = "unknown"` is counted
  and carried through to every format. It is never folded into `todo` and never
  dropped so the other four add up to something tidier.
- **Direct scope and contributing work are counted apart.** A headline that
  silently includes every sub-task reached by the walk is a headline that moves
  when somebody decomposes a story.
"""

from __future__ import annotations

from .. import model

#: The order statuses are reported in, everywhere. Fixed so the counts row is
#: the same string in every rendering and `cross_check` can compare them.
STATUS_ORDER = ("todo", "in_progress", "done", "not_planned", "unknown")

STATUS_LABELS = {
    "todo": "To do",
    "in_progress": "In progress",
    "done": "Done",
    "not_planned": "Not planned",
    "unknown": "Unknown",
}

#: Tracking models in which execution was actually observed somewhere. Used to
#: decide whether a missing upstream link is a planning gap or merely an
#: unassessable dimension — the distinction the correction to Q1 turned on.
EXECUTING_MODELS = ("jira-native", "github-native", "hybrid")


def counts_row(progress):
    """The status counts as one string, identical in every rendering."""
    return "| " + " | ".join(str(progress["byStatus"][name])
                             for name in STATUS_ORDER) + " |"


def build(run, states, gaps, memberships, relationships, config, now=None):
    """Assemble every count from one run's stored observations."""
    by_item = {row["item_id"]: row for row in states}
    roles = _roles(memberships)
    direct = [item for item in sorted(by_item) if "direct" in roles.get(item, ())]
    contributing = [item for item in sorted(by_item)
                    if item not in direct and item in roles]
    # Reached by the walk but not a current member of the release: still
    # observed, still reported, and deliberately outside the headline.
    unattributed = [item for item in sorted(by_item) if item not in roles]

    progress = _progress(direct, by_item)
    return {
        "scope": {
            "direct": len(direct),
            "contributing": len(contributing),
            "unattributed": len(unattributed),
            "total": len(by_item),
            "byCommitment": _by_commitment(memberships),
        },
        "progress": progress,
        "tracking": _tracking(direct, by_item),
        "traceability": _traceability(direct, by_item, relationships),
        "estimation": _estimation(direct, by_item),
        "access": _access(by_item),
        "gapsByReason": _gaps_by_reason(gaps),
        "relationshipStates": _relationship_states(relationships),
        "freshness": freshness(run, config, now=now),
    }


# --- scope and progress ---------------------------------------------------


def _roles(memberships):
    roles = {}
    for row in memberships:
        roles.setdefault(row["item_id"], set()).add(row["role"])
    return roles


def _by_commitment(memberships):
    counts = {name: 0 for name in model.COMMITMENTS}
    for row in memberships:
        if row["role"] != "direct":
            continue
        counts[row["commitment"]] = counts.get(row["commitment"], 0) + 1
    return counts


def _progress(direct, by_item):
    counts = {name: 0 for name in STATUS_ORDER}
    for item in direct:
        counts[by_item[item]["status_category"]] += 1
    observable = sum(counts[name] for name in STATUS_ORDER if name != "unknown")
    return {
        "byStatus": counts,
        "observable": observable,
        "unobservable": counts["unknown"],
        "total": len(direct),
        # Reported as a fraction of what was observable, with the denominator
        # stated, rather than as a percentage of a total that includes items
        # nobody could read.
        "doneOfObservable": _ratio(counts["done"], observable),
    }


def _ratio(numerator, denominator):
    """A three-state ratio. No denominator means `unknown`, never `0`."""
    if not denominator:
        return {"state": "unknown", "numerator": numerator, "denominator": 0,
                "percent": None}
    return {"state": "observed", "numerator": numerator,
            "denominator": denominator,
            "percent": round(100.0 * numerator / denominator, 1)}


def _tracking(direct, by_item):
    counts = {name: 0 for name in model.TRACKING_MODELS}
    for item in direct:
        counts[by_item[item]["tracking_model"]] += 1
    return counts


def _estimation(direct, by_item):
    """Coverage, which is a planning-confidence measure and nothing else.

    Deliberately not turned into remaining effort. An issue count is not an
    effort count, and a missing estimate is a gap in what we know rather than
    evidence that a date is in danger.
    """
    with_estimate = unobservable = 0
    for item in direct:
        row = by_item[item]
        if row["access"] != "ok":
            unobservable += 1
        elif row["estimate"] is not None:
            with_estimate += 1
    readable = len(direct) - unobservable
    return {
        "withEstimate": with_estimate,
        "withoutEstimate": readable - with_estimate,
        "unobservable": unobservable,
        "coverage": _ratio(with_estimate, readable),
    }


def _access(by_item):
    counts = {name: 0 for name in model.ACCESS}
    for row in by_item.values():
        counts[row["access"]] = counts.get(row["access"], 0) + 1
    return counts


def _gaps_by_reason(gaps):
    counts = {}
    for gap in gaps:
        counts[gap["reason"]] = counts.get(gap["reason"], 0) + 1
    return counts


def _relationship_states(relationships):
    counts = {name: 0 for name in model.RELATIONSHIP_STATES}
    for row in relationships:
        counts[row["state"]] = counts.get(row["state"], 0) + 1
    return counts


# --- traceability ---------------------------------------------------------


def upstream_status(row, mapped_ids):
    """What the upstream dimension of one item can be said to be.

    Four outcomes, and only one of them is a defect:

    - `mapped` — a human-created link exists and was followed.
    - `unassessable` — no link, but execution is observable in Jira. The
      upstream dimension cannot be assessed; the item is not deficient. This
      is the case the whole classification exists for.
    - `gap` — no link and no observable execution anywhere. There is nothing
      to assess *and* nothing to point at, which is worth saying.
    - `unobservable` — we could not read enough to tell.
    """
    if row["item_id"] in mapped_ids:
        return "mapped"
    if row["access"] != "ok" or row["tracking_model"] == "inaccessible":
        return "unobservable"
    if row["tracking_model"] in EXECUTING_MODELS:
        return "unassessable"
    if row["tracking_model"] == "unknown":
        return "unobservable"
    return "gap"


def mapped_ids(relationships):
    """Sources of an upstream mapping observed present this run."""
    return {row["source_id"] for row in relationships
            if row["kind"] == "upstream_mapping"
            and row.get("state", "present") == "present"}


def _traceability(direct, by_item, relationships):
    mapped = mapped_ids(relationships)
    counts = {"mapped": 0, "unassessable": 0, "gap": 0, "unobservable": 0}
    for item in direct:
        counts[upstream_status(by_item[item], mapped)] += 1
    return counts


# --- freshness ------------------------------------------------------------


def freshness(run, config, now=None):
    """How old the data is, against the release's configured threshold.

    `unknown` when there is no run or no timestamp. A database with nothing in
    it is not a current one.
    """
    from .._jgr import util as _util

    threshold = config.freshness_hours
    collected = (run or {}).get("finished_at") or (run or {}).get("started_at")
    parsed = _util.parse_iso(collected) if collected else None
    if parsed is None:
        return {"state": "unknown", "ageHours": None, "thresholdHours": threshold,
                "collectedAt": collected}
    reference = now or _util.utcnow()
    age = (reference - parsed).total_seconds() / 3600.0
    return {
        "state": "stale" if age > threshold else "fresh",
        "ageHours": round(age, 1),
        "thresholdHours": threshold,
        "collectedAt": collected,
    }
