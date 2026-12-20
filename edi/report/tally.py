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
from . import rollup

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


def build(run, states, gaps, memberships, relationships, config, now=None,
          dependencies=()):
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
        "blockers": blockers(dependencies, by_item, direct, roles),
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
        "doneOfObservable": _ratio(counts["done"], observable, len(direct),
                                   "direct scope"),
    }


def _ratio(numerator, denominator, population, scope):
    """Three states, and the two empty cases are not the same empty case.

    No items at all is `N/A` — there was nothing to divide. Items that none of
    which could be read is `unknown` — there was something, and we cannot say.
    Reporting either as `0%` would be a claim about delivery that the data
    does not make.
    """
    if denominator:
        return rollup.count_ratio(numerator, denominator)
    if population == 0:
        return rollup.count_ratio(0, 0, reason=f"no items in {scope}")
    return rollup.count_ratio(0, 0, observed=False,
                              reason=f"no item in {scope} could be read")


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
        "coverage": _ratio(with_estimate, readable, len(direct),
                           "direct scope"),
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


# --- blockers -------------------------------------------------------------

#: What one dependency says about the item it points away from. `unknown` is
#: the load-bearing one and is reached two ways: the target never resolved to
#: a collected item, or it resolved to one we could not read. Neither is "not
#: blocked", and collapsing either into `cleared` would retire a blockage on
#: the strength of not having looked at it.
BLOCKER_STATES = ("live", "cleared", "unknown")


def item_label(row):
    """How one item is named in prose: a Jira key, or `repo#number`.

    One copy, because an item that prints two ways across a report reads as
    two items.
    """
    if row is None:
        return None
    if row["system"] == "jira":
        return row["item_key"]
    return f"{row['repo']}#{row['item_key']}"


def blocker_state(row, by_item):
    """`live`, `cleared` or `unknown` for one dependency row.

    Only `done` clears a blockage. An item closed as *not planned* does not:
    the thing being waited on is now never arriving, which is a worse
    position than waiting, and counting it as cleared would turn somebody
    else's descoping into this release's progress.
    """
    target = by_item.get(row["target_id"]) if row.get("target_id") else None
    if target is None:
        return "unknown"
    if target["access"] != "ok":
        return "unknown"
    return "cleared" if target["status_category"] == "done" else "live"


def blockers(dependencies, by_item, direct, roles):
    """What the release is waiting on, counted once.

    Only dependencies observed `present` this run are counted. An `absent`
    one is a claim that has been taken out of the field it was written in,
    and an `unobservable` one belongs to an item this run could not read —
    reporting either as a current blockage would be reporting a memory.

    Direction is read from both ends: `A blocked_by B` and `B blocks A` are
    the same fact about A, and a release that only looked at the first would
    miss every blockage somebody declared from the other side.
    """
    direct_set = set(direct)
    counts = {name: 0 for name in BLOCKER_STATES}
    by_confidence = {name: 0 for name in model.CONFIDENCE}
    declared = mentioned = unresolved = observed = 0
    per_item = {}

    for row in dependencies:
        if row.get("state", "present") != "present":
            continue
        observed += 1
        confidence = model.dependency_confidence(row["provenance"])
        by_confidence[confidence] += 1
        if row["declared"]:
            declared += 1
        else:
            mentioned += 1
        if not row.get("target_id"):
            unresolved += 1

        waiting, blocker_ref, blocker_id = _ends(row)
        state = blocker_state(row, by_item)
        counts[state] += 1
        if waiting is None:
            # A `blocks` claim whose target never resolved. Counted above —
            # somebody stated it — but there is no item to attribute it to.
            continue
        blocked = by_item.get(blocker_id) if blocker_id else None
        per_item.setdefault(waiting, []).append({
            "targetRef": blocker_ref,
            "targetId": blocker_id,
            # The reference itself when nothing resolved: a raw `jira:KEY` is
            # the most this run can honestly call it.
            "targetLabel": item_label(blocked) or blocker_ref,
            "title": blocked["title"] if blocked else None,
            "status": blocked["status_category"] if blocked else "unknown",
            "state": state,
            "provenance": row["provenance"],
            "confidence": confidence,
            "declared": bool(row["declared"]),
            "detail": row.get("detail"),
        })

    items = []
    by_blocked = {}
    for item in sorted(per_item):
        entries = sorted(per_item[item],
                         key=lambda entry: (BLOCKER_STATES.index(entry["state"]),
                                            entry["targetRef"]))
        live = [entry for entry in entries if entry["state"] == "live"]
        unknowns = [entry for entry in entries if entry["state"] == "unknown"]
        if not live and not unknowns:
            # Every blocker on this item is cleared. Counted above, not listed:
            # a blockers section that lists resolved blockages buries the ones
            # that are still true.
            continue
        # Keyed for every item, direct or not, because the per-item export has
        # a row for each and a blank cell on blocked contributing work reads
        # as "nothing is in the way".
        by_blocked[item] = [entry["targetRef"] for entry in live + unknowns]
        if item not in direct_set:
            # Contributing work is counted above and exported per item. Only
            # direct scope is listed by name, for the same reason the headline
            # progress number is: a list that mixes the two moves when
            # somebody decomposes a story.
            continue
        row = by_item[item]
        items.append({
            "itemId": item,
            "label": item_label(row),
            "title": row["title"],
            "url": row["url"],
            "status": row["status_category"],
            "roles": sorted(roles.get(item, ())),
            "blockers": entries,
            "liveCount": len(live),
            "unknownCount": len(unknowns),
        })

    return {
        "observed": observed,
        "declared": declared,
        "mentioned": mentioned,
        "byConfidence": by_confidence,
        "byState": counts,
        "unresolvedTargets": unresolved,
        "blockedDirect": sum(1 for entry in items if entry["liveCount"]),
        "unknownDirect": sum(1 for entry in items
                             if not entry["liveCount"] and entry["unknownCount"]),
        "items": items,
        "byItem": by_blocked,
    }


def _ends(row):
    """`(waiting_item, blocker_ref, blocker_id)` for one dependency row.

    A `blocks` row is the same fact stated from the other end, so it is
    flipped here rather than in three places downstream. Its waiting end is
    the resolved target — an unresolved `blocks` reference names something
    this collection cannot attribute the blockage to, so it is counted and
    not listed.
    """
    if row["direction"] == "blocked_by":
        return row["source_id"], row["target_ref"], row.get("target_id")
    return row.get("target_id"), row["source_id"], row["source_id"]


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
