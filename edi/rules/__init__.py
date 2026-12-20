"""The deterministic rule engine: declarations in, findings and statuses out.

No model is consulted anywhere under this package. A rule is a JSON object
naming a predicate implemented in `predicates.py`; `catalog.py` validates it
and refuses the subjects this platform does not measure; `engine.py` runs it
against one collection and reports the status of every rule, including the
ones that could not run.

    from edi import rules
    ruleset = rules.build(config.document.get("rules"))
    ctx = rules.Context(config, run, states, memberships,
                        relationships, gaps, changes)
    found, statuses = rules.evaluate(ruleset, ctx)

`build()` is the whole public entry point. It loads the rules shipped with
this package, lays a release's own entries over them, and raises `ConfigError`
listing every problem at once.
"""

from __future__ import annotations

import json
import os

from .catalog import Rule, RuleSet, merge, validate
from .engine import Context, evaluate, history_days, load_history
from .predicates import (EVALUATED, INSUFFICIENT_HISTORY, UNOBSERVABLE,
                         REGISTRY, STATUSES, names)

__all__ = ["Rule", "RuleSet", "Context", "build", "defaults", "evaluate",
           "history_days", "load_history", "merge", "validate", "names",
           "REGISTRY", "STATUSES", "EVALUATED", "UNOBSERVABLE",
           "INSUFFICIENT_HISTORY", "DEFAULTS_PATH"]

from .catalog import DEFAULTS_PATH  # noqa: E402  (re-exported for callers)

_DEFAULTS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              "default_rules.json")


def defaults():
    """The rules shipped with this package, as plain documents.

    Read from disk on each call rather than cached at import: it is a few
    kilobytes, and a cached copy is one more thing that can be mutated by a
    caller and then surprise the next one.
    """
    with open(_DEFAULTS_FILE, "r", encoding="utf-8") as handle:
        return json.load(handle)


def build(overrides=None, path="rules"):
    """The effective rule set for a release. Raises `ConfigError` on any problem."""
    documents, paths = merge(defaults(), list(overrides or ()), path=path)
    return validate(documents, names(), paths=paths)
