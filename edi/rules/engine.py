"""Running a rule set against one collection, and saying what it could not run.

The engine does three things and refuses a fourth.

1. It builds a `Context` — one read-only view of a run that every predicate
   shares, so two rules cannot disagree about what the collection observed.
2. It runs each enabled rule's predicate and turns its hits into findings,
   stamping the rule's id and version on each.
3. It reports the **status of every rule**, including the ones that produced
   nothing and the ones that could not run at all. A risk section that only
   lists hits cannot be read: a check that passed and a check that never
   happened look identical, and only one of them is reassuring.

The fourth, refused: it never decides a finding is resolved. Evaluation is
over one run. Whether a finding that fired last week and not today is fixed,
or merely out of sight, is a lifecycle question over the stored history and it
is answered elsewhere — never by this module's silence.
"""

from __future__ import annotations

from datetime import timedelta

from .._jgr import util as _util
from ..report import findings as findings_mod
from ..report import tally as tally_mod
from . import catalog as catalog_mod
from . import predicates as predicates_mod

#: A rule that is present but switched off. Not a predicate status: nothing
#: ran, so there is no outcome, only the fact that somebody turned it off.
DISABLED = "disabled"


class Context:
    """One run's observations, in the shape the predicates ask questions of.

    Built once per evaluation and never mutated by a predicate. The derived
    views — roles, commitments, the mapped-item set — are computed here rather
    than in each predicate so that "is this item direct scope" has exactly one
    answer across the whole rule set.
    """

    def __init__(self, config, run, states, memberships, relationships, gaps,
                 changes, dependencies=(), history=(), now=None):
        self.config = config
        self.run = run
        self.states = {row["item_id"]: row for row in states}
        self.relationships = list(relationships)
        self.dependencies = list(dependencies)
        self.gaps = list(gaps)
        self.changes = changes
        self.history = sorted(history, key=lambda entry: (entry["startedAt"],
                                                          entry["runId"]))
        self.now = now or _util.utcnow()
        self.roles = {}
        self.commitments = {}
        for row in memberships:
            self.roles.setdefault(row["item_id"], set()).add(row["role"])
            if row["role"] == "direct":
                self.commitments[row["item_id"]] = row["commitment"]
        self._mapped = tally_mod.mapped_ids(relationships)
        #: The same structure the report's blockers section is rendered from,
        #: for the reason `upstream_status` delegates: a rule that counted
        #: blockages its own way would let the risk section and the blockers
        #: section disagree about which items are waiting.
        self.blockers = tally_mod.blockers(
            self.dependencies, self.states,
            [item for item, held in self.roles.items() if "direct" in held],
            self.roles)

    def upstream_status(self, row):
        """`mapped`, `unassessable`, `gap` or `unobservable`, counted once.

        Delegates to `tally` on purpose. The distinction between a gap and an
        unassessable dimension is the one this platform is most often asked to
        get wrong, and it is not going to live in two places.
        """
        return tally_mod.upstream_status(row, self._mapped)

    def milestone_date(self, name):
        """A configured milestone's date, or None when it has none.

        None covers both "no such milestone" and "the date is not agreed".
        Both mean nothing can be compared against it, and a rule that treated
        an unknown date as a deadline would be inventing one.
        """
        entry = self.config.milestone(name) if name else None
        return (entry or {}).get("target")

    def history_window(self, days):
        """The loaded collections within `days` of this run, oldest first.

        Each entry is `{runId, startedAt, states}` with `states` keyed by item
        id. Bounded by what was loaded: see `history_days`, which is how the
        assembler knows how far back to read.
        """
        moment = _util.parse_iso(self.run["started_at"])
        if moment is None:
            return list(self.history)
        cutoff = _util.iso(moment - timedelta(days=days))
        return [entry for entry in self.history if entry["startedAt"] >= cutoff]


def history_days(ruleset):
    """How far back an evaluation of this rule set needs to read.

    Zero when no enabled rule asks for history, which is the common case and
    means the assembler issues no extra query at all.
    """
    wanted = 0
    for rule in ruleset.enabled:
        if rule.predicate not in predicates_mod.HISTORY_DEPENDENT:
            continue
        wanted = max(wanted, int(rule.params.get("days", 14)))
    return wanted


def load_history(store, release_id, run, days):
    """The stored states for every run in the window, in Context's shape."""
    if days <= 0:
        return []
    moment = _util.parse_iso(run["started_at"])
    since = _util.iso(moment - timedelta(days=days)) if moment else None
    grouped = {}
    for row in store.states_since(release_id, since):
        entry = grouped.setdefault(row["run_id"],
                                   {"runId": row["run_id"],
                                    "startedAt": row["started_at"],
                                    "states": {}})
        entry["states"][row["item_id"]] = row
    return sorted(grouped.values(),
                  key=lambda entry: (entry["startedAt"], entry["runId"]))


def evaluate(ruleset, ctx):
    """`(findings, rule_statuses)` for one run.

    Findings are sorted most severe first; the statuses keep the rule set's
    own order, because that is the order somebody wrote them in and a reader
    checking "did my rule run" should find it where they put it.
    """
    found = []
    statuses = []
    for rule in ruleset:
        if not rule.enabled:
            statuses.append(_status(rule, DISABLED, reason=(
                "switched off in the release configuration. It is listed "
                "rather than omitted so that a missing finding is visibly a "
                "choice and not an absence of the problem.")))
            continue
        outcome = predicates_mod.REGISTRY[rule.predicate](ctx, rule.params)
        statuses.append(_status(rule, outcome.status, reason=outcome.reason,
                                needs=outcome.needs, have=outcome.have,
                                count=len(outcome.hits)))
        for body in outcome.hits:
            found.append(_finding(rule, body, ctx))
    found.sort(key=lambda finding: (
        findings_mod.SEVERITY_ORDER[finding.severity],
        finding.category, finding.title))
    return found, statuses


def _status(rule, status, reason=None, needs=None, have=None, count=0):
    return {"id": rule.id, "predicate": rule.predicate,
            "category": rule.category, "severity": rule.severity,
            "confidence": rule.confidence, "version": rule.version,
            "description": rule.description, "status": status,
            "findings": count, "reason": reason, "needs": needs, "have": have}


def _finding(rule, body, ctx):
    severity = (rule.params.get("severityByVariant") or {}).get(
        body.get("variant"), rule.severity)
    # Confidence by variant is a basis, not a level, so the mapping from
    # "what this rests on" to "how much to believe it" stays in the one table
    # in `catalog`. A rule that could name the level directly could claim
    # high confidence for an observed absence.
    basis = (rule.params.get("confidenceByVariant") or {}).get(
        body.get("variant"))
    confidence = (catalog_mod.CONFIDENCE_BASIS[basis] if basis
                  else rule.confidence)
    return findings_mod.Finding(
        rule.category, severity, confidence, body["title"],
        body["detail"], body["provenance"], rule.action,
        owner=_owner(rule, body, ctx.config.ownership),
        subject_id=body["subjectId"], subject=body["subject"],
        subject_url=body["subjectUrl"], rule_id=rule.id,
        rule_version=rule.version, variant=body.get("variant"))


def _owner(rule, body, owners):
    """The most specific owner configured for this finding's subject.

    Item mapping first, then the rule's own owner. A rule may name
    `releaseOwner` instead of a person — a shipped rule file must not contain
    one — and that resolves against the release configuration, which may
    legitimately leave it unset. `Finding` says so rather than printing blank.
    """
    if owners["items"].get(body["subjectId"]):
        return owners["items"][body["subjectId"]]
    if rule.owner == RELEASE_OWNER:
        return owners["releaseOwner"]
    return rule.owner


#: The one owner value a rule may name that is not a person. Resolved against
#: the release configuration at evaluation time, so the rules shipped with this
#: package carry no names.
RELEASE_OWNER = "releaseOwner"
