"""One evaluation of the rule set over one stored run.

Two callers need the same answer from the same rules. `edi collect` advances
the finding lifecycle with it; `edi report` renders it. Two call sites each
assembling their own `rules.Context` would be two chances for the risk section
and the stored findings to disagree about what a run showed — which is the
exact disagreement the lifecycle exists to make visible, and so the last place
it should be able to originate.

Nothing here writes. The assessment is a pure function of the rows already in
the store, which is also why `edi report` can re-derive it for a run collected
weeks ago and get the same findings the lifecycle recorded at the time.
"""

from __future__ import annotations

from . import compare as compare_mod
from . import rules as rules_mod


class Assessment:
    """One run's rows and what the rule set made of them.

    The rows are carried rather than re-queried by the caller: the report
    needs the same `states` the rules saw, and a second query against a
    database another process is writing is a second answer.
    """

    __slots__ = ("run", "states", "gaps", "memberships", "relationships",
                 "dependencies", "changes", "ruleset", "findings", "statuses")

    def __init__(self, run, states, gaps, memberships, relationships,
                 dependencies, changes, ruleset, findings, statuses):
        self.run = run
        self.states = states
        self.gaps = gaps
        self.memberships = memberships
        self.relationships = relationships
        self.dependencies = dependencies
        self.changes = changes
        self.ruleset = ruleset
        self.findings = findings
        self.statuses = statuses

    @property
    def readable(self):
        """The items this run actually read.

        The lifecycle's third resolution condition. An item that was forbidden,
        missing or errored this run cannot have its findings closed by this
        run, because nothing looked at it.
        """
        return {row["item_id"] for row in self.states if row["access"] == "ok"}

    @property
    def evaluated(self):
        """The ids of the rules that ran against data they could read."""
        return {entry["id"] for entry in self.statuses
                if entry["status"] == rules_mod.EVALUATED}


def run_rules(store, config, run, baseline=None, now=None):
    """Read one run and evaluate the release's rule set against it."""
    run_id = run["run_id"]
    states = store.states(run_id)
    gaps = store.gaps(run_id)
    memberships = store.memberships(config.release_id)
    relationships = store.relationships(run_id)
    dependencies = store.dependencies(run_id)
    changes = compare_mod.build(store, config, run, spec=baseline)

    ruleset = config.rules
    context = rules_mod.Context(
        config, run, states, memberships, relationships, gaps, changes,
        dependencies=dependencies,
        history=rules_mod.load_history(store, config.release_id, run,
                                       rules_mod.history_days(ruleset)),
        now=now)
    found, statuses = rules_mod.evaluate(ruleset, context)
    return Assessment(run, states, gaps, memberships, relationships,
                      dependencies, changes, ruleset, found, statuses)
