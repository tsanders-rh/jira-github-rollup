"""Where to look first — an ordering of findings, and never a score.

This module adds no detection. Every entry on the focus list is a finding
that already appears elsewhere in the report, carrying its own severity, its
own confidence and the provenance it rests on; all that happens here is that
they are put in an order and the top few are named. Two things follow from
that and both are deliberate:

- **Nothing is collapsed.** There is no release health number, no traffic
  light and no total. A rank is a position in a list of individual problems,
  which a reader can disagree with by reading the next one down.
- **Nothing is stored.** Focus areas are derived from the findings and the
  lifecycle already in the database, every time the report is built. A second
  stored copy would be a thing that can disagree with the findings it came
  from, and it would be the copy somebody quotes.

**Ranking.** Severity is weighted and multiplied by a *band* of how long the
finding has been open, not by the number of days. Days are not a unit of
severity: the difference between 30 and 31 days is nothing, the difference
between three days and three weeks is the whole point, and a continuous
product lets a trivial finding that nobody closed outrank a critical one
detected this morning. The bands are wide enough that severity still decides
most orderings, and both inputs are carried on every entry so the position is
reconstructable rather than asserted.

**A finding this run could not re-check does not escalate.** Its age factor
is pinned to the lowest band however long it has been parked. A problem
nobody can see is not getting more urgent by the day — it is getting staler,
which is a data-confidence fact and is reported as one. Without this, the
findings about items that left the release, which can never resolve, would
slowly take over the top of the list.

**The decision/task tag is the rule's**, resolved from the current rule set
when the report is built rather than frozen onto the finding when it was
first detected. Retagging a rule retags its open findings, which is what
somebody who retagged it meant.
"""

from __future__ import annotations

from .. import model
from . import findings as findings_mod

#: Severity as a number. Each step doubles, so a band of age can move a
#: finding past the severity below it but never past two.
SEVERITY_WEIGHT = {"critical": 16, "high": 8, "medium": 4, "low": 2, "info": 1}

#: `(at least this many days open, factor, what to call it)`, widest first.
AGE_BANDS = (
    (28, 4, "open 28 days or more"),
    (14, 3, "open 14 days or more"),
    (7, 2, "open 7 days or more"),
    (0, 1, "open less than 7 days"),
)

#: What an unrecorded duration scores. The lowest band, never the highest: a
#: finding whose age nobody recorded must not be ranked as though it were the
#: oldest thing on the list.
UNKNOWN_AGE = (1, "duration unknown")

#: What a finding this run could not re-check scores, whatever its age.
PARKED_AGE = (1, "not re-checked by this run, so its age does not escalate it")

#: The tag for a finding whose rule is no longer in the set — a release that
#: deleted a rule it had written. Nobody can say which team owns a check that
#: does not exist, so it goes to the person who can decide whether it should.
ORPHANED_ATTENTION = "decision"

#: How many areas are listed when the release config does not say.
DEFAULT_LIMIT = 5

#: Spelled here rather than imported from `edi/lifecycle.py`, which imports
#: this package. It is one of `model.FINDING_STATES`, and the assertion that
#: it still is lives in this module's tests.
ACKNOWLEDGED = "acknowledged"


def age_factor(days_open, observable=True):
    """`(factor, label)` for one finding's duration."""
    if not observable:
        return PARKED_AGE
    if days_open is None:
        return UNKNOWN_AGE
    for threshold, factor, label in AGE_BANDS:
        if days_open >= threshold:
            return (factor, label)
    return UNKNOWN_AGE


def build(found, carried, ruleset, limit=DEFAULT_LIMIT):
    """The focus list for one run.

    `found` is this run's findings as the report carries them — each with the
    state and duration the lifecycle recorded. `carried` is the findings on
    the books that this run could not re-check; they are ranked too, because
    a problem nobody could look at is still a problem, and dropping them from
    the list is how a collection failure comes to read as a quiet week.
    """
    considered = []
    excluded = {"acknowledged": 0}
    for finding in found:
        if finding.get("state") == ACKNOWLEDGED:
            # Accepted by a human. Still in the risk table, deliberately off
            # the list of things to look at: somebody has already looked.
            excluded["acknowledged"] += 1
            continue
        considered.append(_area(finding, ruleset, observable=True))
    for entry in carried:
        if entry.get("state") == ACKNOWLEDGED:
            excluded["acknowledged"] += 1
            continue
        considered.append(_area(entry, ruleset, observable=False))

    considered.sort(key=_order)
    areas = considered[:max(int(limit), 0)]
    for rank, area in enumerate(areas, start=1):
        area["rank"] = rank
    counts = {name: 0 for name in model.ATTENTION}
    for area in areas:
        counts[area["attention"]] += 1
    return {
        "limit": limit,
        "considered": len(considered),
        "listed": len(areas),
        "excluded": excluded,
        "byAttention": counts,
        "parked": sum(1 for area in areas if not area["observable"]),
        "areas": areas,
    }


def _area(entry, ruleset, observable):
    severity = entry["severity"]
    factor, band = age_factor(entry.get("daysOpen"), observable)
    rule = ruleset.by_id(entry["ruleId"]) if entry.get("ruleId") else None
    return {
        "rank": None,
        "findingId": entry["findingId"],
        "ruleId": entry.get("ruleId"),
        "attention": rule.attention if rule else ORPHANED_ATTENTION,
        "category": entry["category"],
        "severity": severity,
        "confidence": entry.get("confidence"),
        "state": entry["state"],
        # False means this run did not look. The entry is ranked on what was
        # last known about it, and says so.
        "observable": observable,
        "daysOpen": entry.get("daysOpen"),
        "ageBand": band,
        "severityWeight": SEVERITY_WEIGHT[severity],
        "ageFactor": factor,
        "weight": SEVERITY_WEIGHT[severity] * factor,
        "title": entry["title"],
        "subject": entry.get("subject"),
        "subjectUrl": entry.get("subjectUrl"),
        "why": entry.get("detail") or entry.get("provenance")
        or "no detail recorded",
        "nextStep": entry.get("action") or "no action recorded",
        "owner": entry.get("owner") or findings_mod.UNASSIGNED,
    }


def _order(area):
    """Weight, then severity, then observability, then age, then the title.

    Every tie-break after the weight is there to make the order total: two
    reports built from the same database must list the same five things in
    the same sequence, or the ranking is noise. A finding this run could see
    comes before one it could not at the same weight, and a known duration
    before an unknown one.
    """
    days = area["daysOpen"]
    return (-area["weight"],
            findings_mod.SEVERITY_ORDER[area["severity"]],
            0 if area["observable"] else 1,
            0 if days is not None else 1,
            -(days or 0),
            area["title"] or "",
            area["findingId"])
