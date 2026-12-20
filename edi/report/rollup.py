"""Hierarchical progress: release → Jira epic → child → GitHub epic → sub-issue.

One rule holds the whole module together: **every item is counted exactly
once, and the buckets reconcile at every level.** A rollup whose parts do not
add up to its whole is worse than no rollup, because the reader cannot tell
which number is the wrong one.

That rule has three consequences that are not obvious.

**The containment graph is a DAG and the rollup is a tree over it.** An item
can be a sub-issue of two epics, and both edges are real. Adding its subtree
under both would count it twice, so each item has one *primary* parent and the
other edges are recorded on the node as `alsoUnder`. The relationship is
preserved; the arithmetic is not corrupted by it.

**Completion is six states, not a percentage of done.** `completed`,
`not-planned`, `no-reason-recorded`, `open`, `reopened` and `unreadable` are
different facts about an item. Closing as not planned is scope leaving, not
work finishing, and an item closed with no reason recorded is not evidence
that it was delivered.

**There is one methodology and it declares itself.** Every ratio here is
count-based, carries its denominator, and says so. Estimate-based progress
reports `unavailable` rather than `0`: an estimate is a planning figure, not
observed effort, and dividing one by another would be the partial credit the
whole design refuses.
"""

from __future__ import annotations

from .. import model
from .._jgr import metrics as _metrics

#: The ratio states, re-exported from the skill so there is one definition of
#: what `unknown` means rather than two that drift.
UNKNOWN = _metrics.UNKNOWN
OBSERVED = _metrics.OBSERVED
NOT_APPLICABLE = _metrics.NOT_APPLICABLE

METHODOLOGY = "count-based"

#: Six, and disjoint, so they sum to the number of items. `unreadable` covers
#: both halves of "this run cannot say whether it is finished": the item could
#: not be read at all, or it was read and its status did not map to a bucket.
COMPLETION_STATES = ("completed", "not-planned", "no-reason-recorded",
                     "open", "reopened", "unreadable")

COMPLETION_LABELS = {
    "completed": "Completed",
    "not-planned": "Closed as not planned",
    "no-reason-recorded": "Closed, no reason recorded",
    "open": "Open",
    "reopened": "Reopened",
    "unreadable": "Could not be established",
}

UNCLASSIFIED = "unclassified"

#: Edges that mean containment, best first. The order is the tie-break when an
#: item has more than one parent: a Jira parent is a stronger statement about
#: where an item belongs than an upstream mapping, which says where its
#: implementation lives rather than what contains it.
CONTAINMENT_KINDS = ("parent", "sub_issue", "task_list", "upstream_mapping")

_KIND_RANK = {kind: index for index, kind in enumerate(CONTAINMENT_KINDS)}

#: Status reasons that mean the item came back. GitHub records `reopened` on
#: the issue; Jira sites spell it as a status name.
_REOPENED = ("reopened", "re-opened")


# --- per-item classification ----------------------------------------------


def completion_state(row):
    """Which of the six states one stored observation is in.

    Derived from the raw `status_reason` rather than from the normalized
    category alone, because "closed as completed" and "closed with nothing
    recorded about why" are the same category and different claims.
    """
    if row["access"] != "ok" or row["status_category"] == "unknown":
        return "unreadable"
    reason = (row.get("status_reason") or "").strip().lower()
    if row["status_category"] == "not_planned":
        return "not-planned"
    if row["status_category"] == "done":
        return "completed" if reason else "no-reason-recorded"
    if reason in _REOPENED or (row.get("status_name") or "").strip().lower() \
            in _REOPENED:
        return "reopened"
    return "open"


def work_type(row, rules):
    """The configured work type, or `unclassified`.

    Label, then issue type, then repository; within each dimension, the order
    the configuration lists. Nothing is inferred from a title.
    """
    labels = _labels(row)
    for label, value in rules["labels"].items():
        if label in labels:
            return value
    issue_type = (row.get("issue_type") or "").strip()
    if issue_type:
        for name, value in rules["issueTypes"].items():
            if name == issue_type:
                return value
    repo = row.get("repo")
    if repo:
        for name, value in rules["repositories"].items():
            if name == repo:
                return value
    return UNCLASSIFIED


def _labels(row):
    import json

    raw = row.get("labels")
    if not raw:
        return ()
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return ()
    return tuple(parsed) if isinstance(parsed, list) else ()


# --- ratios ---------------------------------------------------------------


def count_ratio(numerator, denominator, observed=True, reason=None):
    """`jgr.metrics.ratio`, with its methodology attached.

    The skill's function unchanged — three states, each with its reason — plus
    the one field a report has to carry beside a percentage: how it was
    computed. A reader cannot interpret "40%" without it.
    """
    value = _metrics.ratio(numerator, denominator, observed=observed,
                           reason=reason)
    value["methodology"] = METHODOLOGY
    return value


#: What the estimate-based rollup says, always, in this build. Not `0`, and not
#: omitted: a reader who does not find the number assumes it is somewhere else.
def estimate_rollup(coverage=None):
    return {
        "methodology": "estimate-based",
        "state": "unavailable",
        "reason": "estimate-based progress is not computed. Story points are "
                  "a planning figure, not observed effort, and summing them "
                  "into a percentage would award partial credit this build "
                  "does not have evidence for.",
        "coverage": coverage,
    }


# --- the tree -------------------------------------------------------------


class Tree:
    """The containment tree, and what had to be dropped to make it one.

    `multi_parent` and `cycles_broken` are part of the output rather than
    internal bookkeeping: both are statements about the data that a reader of
    the rollup is entitled to, and silently resolving either is how a number
    becomes unexplainable.
    """

    __slots__ = ("primary", "children", "roots", "also_under", "cycles_broken")

    def __init__(self):
        self.primary = {}
        self.children = {}
        self.roots = []
        self.also_under = {}
        self.cycles_broken = []


def containment(rows, relationships):
    """Build the tree. Edges to or from an item this run did not observe are
    ignored — a parent we never read cannot hold a subtree."""
    candidates = {}
    for edge in relationships:
        if edge["kind"] not in _KIND_RANK:
            continue
        if edge.get("state", "present") != "present":
            continue
        source, target = edge["source_id"], edge["target_id"]
        if source not in rows or target not in rows or source == target:
            continue
        candidates.setdefault(target, set()).add(
            (_KIND_RANK[edge["kind"]], source))

    tree = Tree()
    for target in sorted(candidates):
        ranked = sorted(candidates[target])
        tree.primary[target] = ranked[0][1]
        extra = sorted({source for _, source in ranked[1:]}
                       - {ranked[0][1]})
        if extra:
            tree.also_under[target] = extra

    _break_cycles(tree, rows)

    for item in sorted(rows):
        parent = tree.primary.get(item)
        if parent is None:
            tree.roots.append(item)
        else:
            tree.children.setdefault(parent, []).append(item)
    return tree


def _break_cycles(tree, rows):
    """A cycle in the parent chain would make the walk never terminate.

    Broken at the item that sorts last in the cycle, which is arbitrary but
    deterministic, and recorded. The alternative — following it until a depth
    ceiling — would double-count every item in the ring.
    """
    for item in sorted(rows):
        seen = []
        current = item
        while current is not None and current not in seen:
            seen.append(current)
            current = tree.primary.get(current)
        if current is None:
            continue
        ring = seen[seen.index(current):]
        victim = max(ring)
        if victim in tree.primary:
            tree.cycles_broken.append({
                "item": victim,
                "droppedParent": tree.primary.pop(victim),
                "cycle": sorted(ring),
            })


# --- aggregation ----------------------------------------------------------


def _empty_buckets(work_types):
    return {
        "byStatus": {name: 0 for name in model.STATUS_CATEGORIES},
        "byCompletion": {name: 0 for name in COMPLETION_STATES},
        "byWorkType": {name: 0 for name in work_types},
        "total": 0,
    }


def _add(buckets, item):
    buckets["byStatus"][item["statusCategory"]] += 1
    buckets["byCompletion"][item["completion"]] += 1
    buckets["byWorkType"][item["workType"]] = \
        buckets["byWorkType"].get(item["workType"], 0) + 1
    buckets["total"] += 1


def _merge(into, other):
    for dimension in ("byStatus", "byCompletion", "byWorkType"):
        for name, value in other[dimension].items():
            into[dimension][name] = into[dimension].get(name, 0) + value
    into["total"] += other["total"]


def _finish(buckets, scope):
    """Attach the ratio. Three states, and the empty case is not zero."""
    completion = buckets["byCompletion"]
    readable = buckets["total"] - completion["unreadable"]
    if buckets["total"] == 0:
        ratio = count_ratio(0, 0, reason=f"no items in {scope}")
    elif readable == 0:
        ratio = count_ratio(0, 0, observed=False,
                            reason=f"no item in {scope} could be read")
    else:
        ratio = count_ratio(completion["completed"], readable)
    buckets["readable"] = readable
    buckets["unreadable"] = completion["unreadable"]
    buckets["completedOfReadable"] = ratio
    buckets["byEstimate"] = estimate_rollup()
    return buckets


def build(states, memberships, relationships, config):
    """The rollup, from one run's stored observations.

    Returns the tree, the release-level aggregate over everything observed,
    and a flat aggregate over direct scope — which is the headline, and is not
    the same number as the release total because contributing work reached by
    the walk is counted apart.
    """
    rows = {row["item_id"]: row for row in states}
    rules = config.work_types
    roles = {}
    commitments = {}
    for row in memberships:
        roles.setdefault(row["item_id"], set()).add(row["role"])
        if row["role"] == "direct":
            commitments[row["item_id"]] = row["commitment"]

    declared = _declared_work_types(rules)
    items = {}
    for item_id, row in rows.items():
        held = sorted(roles.get(item_id, ()))
        items[item_id] = {
            "itemId": item_id,
            "system": row["system"],
            "key": row["item_key"],
            "repo": row["repo"],
            "kind": row["kind"],
            "title": row["title"],
            "url": row["url"],
            "depth": row["depth"],
            "access": row["access"],
            "statusName": row["status_name"],
            "statusCategory": row["status_category"],
            "completion": completion_state(row),
            "workType": work_type(row, rules),
            "roles": held,
            "role": "direct" if "direct" in held else (held[0] if held else ""),
            "commitment": commitments.get(item_id, ""),
        }

    tree = containment(rows, relationships)
    nodes = {}
    for item_id in _post_order(tree, sorted(rows)):
        item = items[item_id]
        buckets = _empty_buckets(declared)
        _add(buckets, item)
        children = []
        for child_id in tree.children.get(item_id, ()):
            child = nodes[child_id]
            _merge(buckets, child["subtree"])
            children.append(child)
        node = dict(item)
        node["children"] = children
        node["alsoUnder"] = tree.also_under.get(item_id, [])
        node["subtree"] = _finish(buckets, "this subtree")
        nodes[item_id] = node

    release = _empty_buckets(declared)
    for root in tree.roots:
        _merge(release, nodes[root]["subtree"])

    direct = _empty_buckets(declared)
    for item_id in sorted(items):
        if items[item_id]["role"] == "direct":
            _add(direct, items[item_id])

    return {
        "methodology": METHODOLOGY,
        "roots": [nodes[root] for root in tree.roots],
        "nodes": nodes,
        "release": _finish(release, "the release"),
        "direct": _finish(direct, "direct scope"),
        "workTypes": sorted(declared | {UNCLASSIFIED}),
        "multiParent": [{"item": item, "alsoUnder": parents}
                        for item, parents in sorted(tree.also_under.items())],
        "cyclesBroken": tree.cycles_broken,
    }


def _declared_work_types(rules):
    declared = {UNCLASSIFIED}
    for dimension in ("labels", "issueTypes", "repositories"):
        declared.update(rules[dimension].values())
    return declared


def _post_order(tree, order):
    """Children before parents, iteratively.

    Iterative rather than recursive because the depth here comes from
    somebody's Jira hierarchy, and a stack overflow is a poor way to report
    that an epic tree is deeper than expected.
    """
    out = []
    visited = set()
    for start in order:
        if start in visited:
            continue
        stack = [(start, False)]
        while stack:
            item, expanded = stack.pop()
            if expanded:
                out.append(item)
                continue
            if item in visited:
                continue
            visited.add(item)
            stack.append((item, True))
            for child in reversed(tree.children.get(item, ())):
                stack.append((child, False))
    return out


# --- the check ------------------------------------------------------------


def reconciliation_problems(built):
    """Every way the arithmetic could fail to add up, as a list of strings.

    Called by `render.cross_check`, and directly by the property test. A
    rollup that does not reconcile is a bug, not a warning.
    """
    problems = []
    for scope in ("release", "direct"):
        problems.extend(_bucket_problems(built[scope], scope))
    for item_id, node in sorted(built["nodes"].items()):
        problems.extend(_bucket_problems(node["subtree"], item_id))
        expected = 1 + sum(child["subtree"]["total"]
                           for child in node["children"])
        if node["subtree"]["total"] != expected:
            problems.append(
                f"{item_id} rolls up {node['subtree']['total']} items, but is "
                f"itself plus {expected - 1} in its children")
    counted = sum(node["subtree"]["total"] for node in built["roots"])
    if counted != built["release"]["total"]:
        problems.append(
            f"the roots roll up {counted} items and the release total is "
            f"{built['release']['total']}")
    seen = sum(1 for _ in built["nodes"])
    if seen != built["release"]["total"]:
        problems.append(
            f"{seen} items were observed and the release total is "
            f"{built['release']['total']}; an item is counted twice or not "
            "at all")
    return problems


def _bucket_problems(buckets, scope):
    problems = []
    for dimension in ("byStatus", "byCompletion", "byWorkType"):
        total = sum(buckets[dimension].values())
        if total != buckets["total"]:
            problems.append(
                f"{scope}: {dimension} sums to {total}, not the "
                f"{buckets['total']} items it covers")
    return problems
