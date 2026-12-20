"""The predicates a rule may name, and nothing else runs.

Each one answers a single question over one run's observations and returns an
`Outcome`. Three outcome statuses, kept apart on purpose:

| Status | Means |
| --- | --- |
| `evaluated` | The rule ran against data it could read. Zero hits is a real zero. |
| `unobservable` | The data this rule needs was not collected or could not be read. Never zero, never silence. |
| `insufficient-history` | The rule needs more collections than exist yet, and says how many. |

The last two are **outputs**. A rule that cannot run is reported as a rule
that cannot run, with its reason, because a reader scanning a risk section
has no way to tell a check that passed from a check that never happened.

Every hit carries its own provenance — the observation the conclusion rests
on — because a finding that cannot name its evidence is an opinion.
"""

from __future__ import annotations

from .. import model
from ..report import tally as tally_mod

EVALUATED = "evaluated"
UNOBSERVABLE = "unobservable"
INSUFFICIENT_HISTORY = "insufficient-history"
STATUSES = (EVALUATED, UNOBSERVABLE, INSUFFICIENT_HISTORY)

#: Statuses that mean a child is not finished. `not_planned` is excluded: a
#: parent can legitimately be done with a descoped child under it.
UNFINISHED = ("todo", "in_progress")


class Outcome:
    """What one predicate found, and whether it was able to look."""

    __slots__ = ("status", "hits", "reason", "needs", "have")

    def __init__(self, hits=(), status=EVALUATED, reason=None, needs=None,
                 have=None):
        self.status = status
        self.hits = list(hits)
        self.reason = reason
        self.needs = needs
        self.have = have

    def as_dict(self):
        return {"status": self.status, "hits": len(self.hits),
                "reason": self.reason, "needs": self.needs, "have": self.have}


def hit(title, detail, provenance, subject=None, variant=None):
    """One finding body. The rule supplies category, severity and action.

    `variant` names which flavour of the rule's condition this hit is — the
    access state, the gap reason. A rule may map variants to severities in its
    `severityByVariant` params; the predicate never picks a severity itself,
    because then half the severity in the report would be in code and half in
    configuration and nobody could tell which.
    """
    subject_id, label, url = _subject(subject)
    return {"title": title, "detail": detail, "provenance": provenance,
            "subjectId": subject_id, "subject": label, "subjectUrl": url,
            "variant": variant}


def _subject(row):
    """`(id, label, url)`. The label comes from `tally` so a finding names an
    item exactly the way the rest of the report does."""
    if row is None:
        return (None, None, None)
    return (row["item_id"], tally_mod.item_label(row), row["url"])


def _label(row):
    return _subject(row)[1]


def _listed(rows, limit=10):
    shown = ", ".join(_label(row) for row in rows[:limit])
    return shown + ("" if len(rows) <= limit else
                    f" and {len(rows) - limit} more")


def _scope_label(params):
    """What the rule's own filters say it is talking about.

    Derived from the filter rather than written in the rule, so narrowing a
    rule to committed scope cannot leave a title claiming it covers all of it.
    """
    commitments = params.get("commitments")
    if not commitments:
        return "item(s) in scope"
    return ", ".join(commitments) + " item(s)"


def _scoped(ctx, params):
    """The items a rule applies to, after its role and commitment filters."""
    roles = params.get("roles") or ["direct"]
    commitments = params.get("commitments")
    out = []
    for item_id in sorted(ctx.states):
        if not (ctx.roles.get(item_id, set()) & set(roles)):
            continue
        if commitments is not None and \
                ctx.commitments.get(item_id, "unknown") not in commitments:
            continue
        out.append(ctx.states[item_id])
    return out


# --- traceability and planning --------------------------------------------


def committed_without_observable_execution(ctx, params):
    """No upstream link *and* nothing moving anywhere.

    The second half is the whole rule. An epic with no GitHub link whose
    children are moving in Jira is tracked in Jira, which is a tracking model
    and not a deficiency.
    """
    hits = []
    for row in _scoped(ctx, params):
        if ctx.upstream_status(row) != "gap":
            continue
        hits.append(hit(
            f"{_label(row)} has no upstream mapping and no observable execution",
            "No human-created Jira→GitHub link was found and no child in "
            "either system has moved, so there is nothing to point at and "
            "nothing to measure. This is not a claim that the work has not "
            "started — only that this collection cannot see it.",
            "absence of an upstream_mapping edge, and a tracking model of "
            f"{row['tracking_model']!r} derived from observed movement",
            row))
    return Outcome(hits)


def work_item_unassigned(ctx, params):
    """Scope nobody holds. One finding, not one per item."""
    unowned = [row for row in _scoped(ctx, params)
               if row["access"] == "ok"
               and not row["assignee"]
               and not ctx.config.ownership["items"].get(row["item_id"])]
    if not unowned:
        return Outcome()
    return Outcome([hit(
        f"{len(unowned)} {_scope_label(params)} have no owner",
        f"No assignee and no configured owner: {_listed(unowned)}.",
        "the assignee field, and the ownership block in the release config")])


def item_without_estimate(ctx, params):
    """Coverage, phrased as planning confidence and nothing else."""
    readable = [row for row in _scoped(ctx, params) if row["access"] == "ok"]
    missing = [row for row in readable if row["estimate"] is None]
    if not missing:
        return Outcome()
    return Outcome([hit(
        f"{len(missing)} of {len(readable)} readable items carry no estimate",
        "Estimation coverage limits how much can be said about planning, and "
        "nothing more. This build makes no claim about effort remaining or "
        "about any date, and a missing estimate is not evidence of schedule "
        "risk.",
        "the configured estimate field, read per item")])


def contradictory_status(ctx, params):
    """A parent reported done over children that are not.

    Data quality, never risk. The honest statement is that two fields
    disagree; which one is wrong is not something this build knows.
    """
    hits = []
    for edge in ctx.relationships:
        if edge["kind"] not in ("parent", "sub_issue"):
            continue
        if edge.get("state", "present") != "present":
            continue
        parent = ctx.states.get(edge["source_id"])
        child = ctx.states.get(edge["target_id"])
        if parent is None or child is None:
            continue
        if parent["status_category"] != "done":
            continue
        if child["status_category"] not in UNFINISHED:
            continue
        hits.append(hit(
            f"{_label(parent)} is done while {_label(child)} is not",
            f"{_label(parent)} is in the done category and its child "
            f"{_label(child)} is {child['status_category']}. One of the two "
            "statuses is stale.",
            f"{edge['kind']} edge via {edge['provenance']}",
            parent, variant=edge["target_id"]))
    return Outcome(hits)


def undetermined_tracking_model(ctx, params):
    undetermined = [row for row in _scoped(ctx, params)
                    if row["tracking_model"] == "unknown"]
    if not undetermined:
        return Outcome()
    return Outcome([hit(
        f"{len(undetermined)} item(s) have an undetermined tracking model",
        "Neither system showed enough to say where execution is tracked: "
        f"{_listed(undetermined)}. Counted as unknown, not as unstarted.",
        "derived tracking model, from observed movement in each system")])


# --- data confidence -------------------------------------------------------


def unreadable_items(ctx, params):
    buckets = {}
    for row in ctx.states.values():
        if row["access"] != "ok":
            buckets.setdefault(row["access"], []).append(row)
    hits = []
    for access in sorted(buckets):
        rows = buckets[access]
        hits.append(hit(
            f"{len(rows)} item(s) could not be read ({access})",
            "Recorded as unknown rather than as absent or unstarted: "
            f"{_listed(rows)}. " + ACCESS_ADVICE.get(access, ""),
            f"access state {access!r} from the source adapter",
            variant=access))
    return Outcome(hits)


#: Appended to the detail of an access finding. Which read failed decides what
#: to do about it, and "could not be read" alone sends nobody anywhere.
ACCESS_ADVICE = {
    "forbidden": "The read was refused, so check the credential's scope for "
                 "these projects and repositories.",
    "missing": "The item was not found, so check it still exists and is in "
               "the configured scope.",
    "error": "The read failed, so the next collection may well succeed; the "
             "counts are incomplete until it does.",
    "not-configured": "The item is outside the configured allow-list. That is "
                      "a scope decision, not a failure.",
}


def collection_gaps(ctx, params):
    if not ctx.gaps:
        return Outcome()
    counts = {}
    for gap in ctx.gaps:
        counts[gap["reason"]] = counts.get(gap["reason"], 0) + 1
    hits = []
    for reason in sorted(counts):
        subjects = ", ".join(sorted({gap["subject"] for gap in ctx.gaps
                                     if gap["reason"] == reason})[:10])
        hits.append(hit(
            f"{counts[reason]} collection gap(s): {reason}",
            f"The walk could not complete at: {subjects}. Everything below "
            "these points is unobserved, not empty. "
            + GAP_ADVICE.get(reason, ""),
            f"collection gap reason {reason!r}, recorded by the walk",
            variant=reason))
    return Outcome(hits)


#: Appended to a gap finding's detail. The rule supplies the action; this is
#: the part that depends on which reason was recorded.
GAP_ADVICE = {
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


# --- schedule --------------------------------------------------------------


def upstream_milestone_after_release(ctx, params):
    """An upstream milestone due after the release milestone it feeds.

    A comparison of two recorded dates. Neither is estimated, nothing is
    projected: if the upstream repository says 2027-03-01 and the release
    milestone says 2027-02-17, that is a stated conflict between two plans.
    """
    name = params.get("milestone")
    target = ctx.milestone_date(name)
    if target is None:
        return Outcome(status=UNOBSERVABLE, reason=(
            f"the release has no milestone named {name!r} with a date. A "
            "milestone whose date is not yet known is reported as unknown, "
            "and nothing is compared against it."))

    dated = [row for row in ctx.states.values() if row["milestone_due"]]
    if not dated:
        readable = any(row["access"] == "ok" and row["system"] == "github"
                       for row in ctx.states.values())
        return Outcome(status=UNOBSERVABLE, reason=(
            "no upstream item carries a milestone with a due date"
            if readable else
            "no upstream item was readable, so no upstream milestone date "
            "was observed"))

    hits = []
    for row in sorted(dated, key=lambda row: row["item_id"]):
        if row["milestone_due"] <= target:
            continue
        hits.append(hit(
            f"{_label(row)} is in an upstream milestone due after {name}",
            f"The upstream milestone on {_label(row)} is due "
            f"{row['milestone_due']}; the release's {name} is {target}. Two "
            "plans disagree about when this lands. Neither date is this "
            "build's estimate — both are recorded by someone else.",
            f"the GitHub milestone due date on {_label(row)}, against the "
            f"configured {name} milestone",
            row))
    return Outcome(hits)


def stale_open_item(ctx, params):
    """Open, and its own fields unchanged across the whole window.

    History-dependent, so it reports `insufficient-history` with the number
    of collections it needs until it has them. Suppressing it silently would
    read, in a risk section, exactly like a check that passed.

    Only the item's **content** hash is compared. The evidence hash moves
    when a child appears, and an epic whose children are moving is not a
    stalled epic.
    """
    days = int(params.get("days", 14))
    minimum = int(params.get("minimumCollections", 2))
    window = ctx.history_window(days)
    if len(window) < minimum:
        return Outcome(status=INSUFFICIENT_HISTORY, needs=minimum,
                       have=len(window), reason=(
                           f"{minimum} collections spanning {days} days are "
                           f"needed and {len(window)} are stored. The rule is "
                           "not suppressed; it has nothing to compare yet."))
    oldest = window[0]
    hits = []
    for row in _scoped(ctx, params):
        if row["access"] != "ok" or row["status_category"] not in UNFINISHED:
            continue
        before = oldest["states"].get(row["item_id"])
        if before is None:
            continue  # not in scope at the start of the window
        if before["content_hash"] != row["content_hash"]:
            continue
        hits.append(hit(
            f"{_label(row)} has not changed in {days} days and is "
            f"{row['status_category'].replace('_', ' ')}",
            f"Its own fields are identical to the collection of "
            f"{oldest['startedAt'][:10]}. That is a statement about the "
            "record, not about the work: an item can move without anyone "
            "updating it.",
            f"the content hash, identical across {len(window)} collections "
            f"from {oldest['startedAt'][:10]}",
            row))
    return Outcome(hits)


def scope_changed_since_baseline(ctx, params):
    """Items that entered or left the release since the baseline.

    Reads the comparison rather than recomputing it, so this rule and the
    change section cannot disagree about what moved.
    """
    changes = ctx.changes
    state = changes["baseline"]["state"]
    if state != model.BASELINE_AVAILABLE:
        return Outcome(status=(INSUFFICIENT_HISTORY
                               if state == model.NO_BASELINE else UNOBSERVABLE),
                       needs=2, have=1 if state == model.NO_BASELINE else None,
                       reason=changes["baseline"]["reason"])

    kinds = params.get("kinds") or ["added", "removed"]
    commitments = params.get("commitments")
    matched = [change for change in changes["changes"]
               if change["kind"] in kinds
               and (commitments is None
                    or (change["commitment"] or "unknown") in commitments)]
    if not matched:
        return Outcome()

    hits = []
    for kind in kinds:
        rows = [change for change in matched if change["kind"] == kind]
        if not rows:
            continue
        labels = ", ".join(change["key"] for change in rows[:10])
        extra = "" if len(rows) <= 10 else f" and {len(rows) - 10} more"
        hits.append(hit(
            f"{len(rows)} item(s) {kind} since "
            f"{changes['baseline']['run']['runId']}",
            f"{labels}{extra}. Scope leaving a release is not work finishing, "
            "and scope arriving is not progress; both are changes to what was "
            "committed and both are reported as such."
            if kind == "removed" else f"{labels}{extra}.",
            f"the comparison against baseline "
            f"{changes['baseline']['run']['runId']}",
            variant=kind))
    return Outcome(hits)


# --- dependencies ----------------------------------------------------------

#: Provenance, strongest first. Which one a finding carries decides how it is
#: described and — through the rule's `severityByVariant` — how severe it is.
#: A declared link and a sentence in a description are not the same claim.
_PROVENANCE_ORDER = ("jira-issue-link", "github-body-reference", "jira-text")

_STANCE = {
    "jira-issue-link": "declared blocked by a Jira link type",
    "github-body-reference": "mentioned as blocked in a GitHub body",
    "jira-text": "mentioned as blocked in Jira text",
}


def blocked_work_item(ctx, params):
    """Direct scope waiting on work that is not finished.

    One finding per blocked item, not per blockage: three references to the
    same stalled dependency is one problem for whoever owns the item, and
    three rows would make it look like three.

    The variant is the strongest provenance behind the blockage, so a rule can
    treat a declared dependency and a sentence in a description differently
    without this function deciding which matters more.

    A blocker whose target this run could not read counts as a blockage, never
    as a cleared one. Not having looked at the thing in the way is not
    evidence that it moved.
    """
    block = ctx.blockers
    commitments = params.get("commitments")
    if not block["observed"] and not any(row["access"] == "ok"
                                         for row in ctx.states.values()):
        return Outcome(status=UNOBSERVABLE, reason=(
            "no item was readable, so no issue link and no description was "
            "scanned. Zero dependencies here would be a fact about the "
            "collection, not about the release."))

    hits = []
    for entry in block["items"]:
        row = ctx.states.get(entry["itemId"])
        if row is None:
            continue
        if commitments is not None and \
                ctx.commitments.get(entry["itemId"], "unknown") not in commitments:
            continue
        standing = [blocker for blocker in entry["blockers"]
                    if blocker["state"] != "cleared"]
        if not standing:
            continue
        variant = min(standing,
                      key=lambda blocker:
                      _PROVENANCE_ORDER.index(blocker["provenance"]))["provenance"]
        unknown = [blocker for blocker in standing
                   if blocker["state"] == "unknown"]
        refs = ", ".join(blocker["targetLabel"] for blocker in standing)
        # An item waiting only on things this run could not read is not an
        # item known to be blocked, and saying so would be a claim about
        # work nobody looked at.
        title = (f"{_label(row)} may be blocked by {len(standing)} item(s) "
                 "this run could not read"
                 if len(unknown) == len(standing) else
                 f"{_label(row)} is waiting on {len(standing)} "
                 "unfinished item(s)")
        hits.append(hit(
            title,
            f"{_STANCE[variant]}. Waiting on: {refs}."
            + (f" {len(unknown)} of these could not be read by this run and "
               "are counted as still in the way, not as cleared."
               if unknown else ""),
            f"{len(standing)} dependency claim(s) on {_label(row)}, strongest "
            f"provenance {variant!r}",
            row, variant=variant))
    return Outcome(hits)


def merged_pull_requests(ctx, params):
    """Merged upstream work, as an execution signal and never as a risk.

    Not collected by this build: the walk records issues and their
    relationships, not pull requests. Reported as unobservable rather than
    quietly omitted, because "zero merged PRs" and "we did not look at pull
    requests" are the same number and opposite facts.
    """
    return Outcome(status=UNOBSERVABLE, reason=(
        "pull requests are not collected by this build, so no count of "
        "merged work exists. A zero here would be an artefact of the "
        "collector, not an observation about the release."))


#: The registry. A rule may name a key here and nothing else.
REGISTRY = {
    "committed-without-observable-execution":
        committed_without_observable_execution,
    "work-item-unassigned": work_item_unassigned,
    "item-without-estimate": item_without_estimate,
    "contradictory-status": contradictory_status,
    "undetermined-tracking-model": undetermined_tracking_model,
    "unreadable-items": unreadable_items,
    "collection-gaps": collection_gaps,
    "upstream-milestone-after-release": upstream_milestone_after_release,
    "stale-open-item": stale_open_item,
    "scope-changed-since-baseline": scope_changed_since_baseline,
    "blocked-work-item": blocked_work_item,
    "merged-pull-requests": merged_pull_requests,
}


#: Predicates that cannot answer from one run alone. Named here so the report
#: assembler knows to load history before evaluating, and so a reader can see
#: which rules need a few days before they say anything.
HISTORY_DEPENDENT = ("stale-open-item", "scope-changed-since-baseline")


def names():
    return tuple(sorted(REGISTRY))
