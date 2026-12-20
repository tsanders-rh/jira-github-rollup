"""The rule schema, the prohibited-rule guard, and the version stamp.

A rule is a declaration, not a program. It names a predicate this package
implements and supplies that predicate's parameters, and the engine runs
nothing it does not recognize. That is a deliberate limit and it is worth
being plain about what it buys and what it costs.

**What it buys.** A predicate is Python with a test behind it, so a rule
cannot contain an expression nobody has ever evaluated. A JSON expression
language would be code in a costume: unreviewed, untested, and able to say
things the vocabulary in `edi/model.py` was built to keep out.

**What it costs.** Tuning a rule, scoping it, disabling it or adding a second
one with different parameters is a configuration change. Asking a question of
a *new shape* is a code change — a predicate plus its test.

Two guards run at load and both refuse rather than warn:

- **Only registered predicates run.** An unknown predicate name is an error,
  not a rule that silently never fires. A rule that cannot fire is worse than
  no rule, because the reader believes it is being checked.
- **Prohibited subjects are rejected outright.** Capacity, utilization,
  velocity, individual productivity, commit counts and lines of code are not
  things this platform measures, and a rule that names one is refused at load
  with the term quoted back. The scan reads the whole rule document, not just
  the predicate, because the claim a finding makes is in its action text as
  much as in its condition.
"""

from __future__ import annotations

import re

from .. import model
from .._jgr import util as _util
from ..errors import ConfigError, Problem

ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")

#: What a rule's confidence rests on, and the confidence that follows from it.
#: A rule declares the basis and never the level, so no rule can call itself
#: `high` on an absence that was never observed.
CONFIDENCE_BASIS = {
    "direct-observation": "high",
    "observed-absence": "medium",
    "configuration": "high",
    "partial-observation": "low",
}

#: Terms a rule may not contain, anywhere in its document. Each is a thing the
#: platform was asked not to measure, or a claim it was asked not to make.
#: Matched case-insensitively against whole words and phrases.
PROHIBITED_TERMS = (
    "capacity",
    "utilization",
    "utilisation",
    "velocity",
    "throughput per",
    "lines of code",
    "commit count",
    "commits per",
    "commit volume",
    "productivity",
    "individual performance",
    "burndown",
    "burn-down",
    "forecast",
    "projected date",
    "predicted completion",
)

_PROHIBITED_RE = tuple(
    (term, re.compile(r"(?<![a-z])" + re.escape(term) + r"(?![a-z])", re.I))
    for term in PROHIBITED_TERMS
)

#: Why each is refused, so the message teaches rather than scolds.
_WHY = {
    "capacity": "capacity is not derivable from issue counts, and the "
                "platform was asked not to infer it",
    "utilization": "see capacity",
    "utilisation": "see capacity",
    "velocity": "a rate over past collections is a forecast in disguise",
    "throughput per": "per-person rates are individual measurement",
    "lines of code": "not a measure of delivery",
    "commit count": "not a measure of delivery",
    "commits per": "per-person rates are individual measurement",
    "commit volume": "not a measure of delivery",
    "productivity": "individual measurement",
    "individual performance": "individual measurement",
    "burndown": "a projection, and this build makes none",
    "burn-down": "a projection, and this build makes none",
    "forecast": "this build reports what is observed, never what it expects",
    "projected date": "see forecast",
    "predicted completion": "see forecast",
}

REQUIRED = ("id", "category", "severity", "confidenceBasis", "predicate",
            "owner", "action")

#: The one owner value that is not a person, resolved per release at
#: evaluation time. The rule file shipped in this package names no-one.
RELEASE_OWNER = "releaseOwner"


class Rule:
    """One validated rule. Immutable once built."""

    __slots__ = ("id", "category", "severity", "confidence_basis", "predicate",
                 "params", "owner", "action", "attention", "enabled",
                 "description", "source")

    def __init__(self, document, source="default"):
        self.id = document["id"]
        self.category = document["category"]
        self.severity = document["severity"]
        self.confidence_basis = document["confidenceBasis"]
        predicate = document["predicate"]
        self.predicate = predicate["name"]
        self.params = dict(predicate.get("params") or {})
        self.owner = document["owner"]
        self.action = document["action"]
        # Declared, never inferred: whether this needs somebody to choose or
        # is work a team already owns is a property of the question the rule
        # asks, not of how its title happens to be worded.
        self.attention = document.get("attention") or model.DEFAULT_ATTENTION
        self.enabled = document.get("enabled", True)
        self.description = document.get("description") or ""
        self.source = source

    @property
    def confidence(self):
        """Derived, never declared. See `CONFIDENCE_BASIS`."""
        return CONFIDENCE_BASIS[self.confidence_basis]

    @property
    def version(self):
        """A hash of this rule alone.

        Per rule, not per rule set: when one rule's definition changes, the
        findings that need re-deriving are that rule's, and invalidating the
        rest would throw away history for no reason.
        """
        return _util.sha256(self.as_dict())

    def as_dict(self):
        return {
            "id": self.id,
            "category": self.category,
            "severity": self.severity,
            "confidenceBasis": self.confidence_basis,
            "confidence": self.confidence,
            "predicate": {"name": self.predicate, "params": self.params},
            "owner": self.owner,
            "action": self.action,
            "attention": self.attention,
            "enabled": self.enabled,
            "description": self.description,
        }


class RuleSet:
    """The effective rules for one release, and their collective version."""

    def __init__(self, rules):
        self.rules = list(rules)

    def __iter__(self):
        return iter(self.rules)

    def __len__(self):
        return len(self.rules)

    @property
    def enabled(self):
        return [rule for rule in self.rules if rule.enabled]

    @property
    def version(self):
        """Hashes the whole effective set, disabled rules included.

        Disabled rules are in the hash on purpose: turning a rule off changes
        what the report checked, and a reader comparing two runs needs that to
        be visible rather than inferred from an absence.
        """
        return _util.sha256([rule.as_dict() for rule in self.rules])

    def by_id(self, rule_id):
        for rule in self.rules:
            if rule.id == rule_id:
                return rule
        return None

    def as_dict(self):
        return {"version": self.version,
                "rules": [rule.as_dict() for rule in self.rules]}


def merge(defaults, overrides, path="rules"):
    """The shipped rules, with a release's own entries laid over them.

    One mechanism rather than three. Every entry in `overrides` is matched to
    a default by `id`:

    - **A known id partially overrides it.** Named keys replace; `predicate`
      is merged so `{"predicate": {"params": {"days": 21}}}` retunes one
      parameter without restating the predicate or the other parameters.
      `{"id": "...", "enabled": false}` switches a rule off, and the rule
      stays in the set, in the report, marked disabled.
    - **An unknown id is a new rule** and is validated in full. Partially
      specifying one is an error rather than a rule built out of defaults,
      because the fields a half-written rule would be missing are the owner
      and the action.

    Order follows the defaults, then any new rules in the order written.

    Returns `(documents, paths)`. The paths are what a later validation
    failure is reported against, so a bad severity in a release's own file is
    reported at `rules[0]` where the author can see it rather than at the
    position the merged rule happened to land in.
    """
    by_id = {}
    where_by_id = {}
    order = []
    for index, document in enumerate(defaults):
        by_id[document["id"]] = dict(document)
        where_by_id[document["id"]] = f"{DEFAULTS_PATH}[{index}]"
        order.append(document["id"])

    problems = []
    for index, document in enumerate(overrides):
        where = f"{path}[{index}]"
        if not isinstance(document, dict):
            problems.append(Problem(where, "must be an object"))
            continue
        rule_id = document.get("id")
        if not isinstance(rule_id, str) or not rule_id.strip():
            problems.append(Problem(
                f"{where}.id", "is required and must be a string",
                "an entry overrides the shipped rule with the same id, or "
                "defines a new one; either way it is addressed by id"))
            continue
        if rule_id in by_id:
            by_id[rule_id] = _overlay(by_id[rule_id], document)
        else:
            by_id[rule_id] = dict(document)
            order.append(rule_id)
        where_by_id[rule_id] = where
    if problems:
        raise ConfigError(problems)
    return ([by_id[rule_id] for rule_id in order],
            [where_by_id[rule_id] for rule_id in order])


#: What a problem in the shipped rule file is reported against. It should
#: never be seen outside this package's own tests; if a user sees it, the
#: build shipped a rule that does not validate.
DEFAULTS_PATH = "<default rules>"


def _overlay(base, document):
    merged = dict(base)
    for key, value in document.items():
        if key == "predicate" and isinstance(value, dict):
            predicate = dict(base.get("predicate") or {})
            params = dict(predicate.get("params") or {})
            params.update(value.get("params") or {})
            predicate.update({k: v for k, v in value.items() if k != "params"})
            predicate["params"] = params
            merged["predicate"] = predicate
        else:
            merged[key] = value
    return merged


def validate(documents, known_predicates, path="rules", paths=None):
    """Build a `RuleSet`, reporting every problem at once.

    `known_predicates` is passed in rather than imported so the registry and
    the validator cannot disagree about what exists. `paths` overrides where
    each document is reported from — see `merge`.
    """
    problems = []
    rules = []
    seen = {}
    for index, document in enumerate(documents):
        where = paths[index] if paths else f"{path}[{index}]"
        if not isinstance(document, dict):
            problems.append(Problem(where, "must be an object"))
            continue
        found = _problems(document, where, known_predicates, seen)
        problems.extend(found)
        if not found:
            rules.append(Rule(document))
    if problems:
        raise ConfigError(problems)
    return RuleSet(rules)


def _problems(document, where, known_predicates, seen):
    out = []
    for field in REQUIRED:
        value = document.get(field)
        if value is None or (isinstance(value, str) and not value.strip()):
            out.append(Problem(
                f"{where}.{field}", "is required and must not be empty",
                _REQUIRED_HINT.get(field)))
    if out:
        return out

    rule_id = document["id"]
    if not isinstance(rule_id, str) or not ID_RE.match(rule_id):
        out.append(Problem(f"{where}.id", f"{rule_id!r} is not a rule id",
                           "lower-case letters, digits and hyphens"))
    elif rule_id in seen:
        out.append(Problem(f"{where}.id",
                           f"{rule_id!r} is already defined at {seen[rule_id]}",
                           "a later rule with the same id replaces an earlier "
                           "one only across sources, not within one list"))
    else:
        seen[rule_id] = where

    for field, allowed in (("category", model.FINDING_CATEGORIES),
                           ("severity", model.SEVERITIES),
                           ("confidenceBasis", tuple(CONFIDENCE_BASIS))):
        value = document[field]
        if value not in allowed:
            out.append(Problem(f"{where}.{field}",
                               f"{value!r} is not one of "
                               + ", ".join(allowed)))

    # Optional, unlike the three above, and validated anyway: a misspelled
    # attention would default to `task` and put something needing a decision
    # on the list of things somebody else is already doing.
    if document.get("attention") is not None \
            and document["attention"] not in model.ATTENTION:
        out.append(Problem(
            f"{where}.attention",
            f"{document['attention']!r} is not one of "
            + ", ".join(model.ATTENTION),
            "`decision` is a choice nobody else can make, `task` is work a "
            f"team already owns; omitted means {model.DEFAULT_ATTENTION}"))

    predicate = document["predicate"]
    if not isinstance(predicate, dict) or not predicate.get("name"):
        out.append(Problem(f"{where}.predicate",
                           "must be an object with a `name`",
                           'for example {"name": "work-item-unassigned"}'))
    elif predicate["name"] not in known_predicates:
        out.append(Problem(
            f"{where}.predicate.name",
            f"{predicate['name']!r} is not a predicate this build implements",
            "available: " + ", ".join(sorted(known_predicates))
            + ". A new kind of question is a code change — a predicate and "
              "its test — not a configuration change."))
    elif not isinstance(predicate.get("params", {}), dict):
        out.append(Problem(f"{where}.predicate.params", "must be an object"))
    else:
        out.extend(_variant_problems(predicate.get("params") or {},
                                     f"{where}.predicate.params"))

    out.extend(prohibited_problems(document, where))
    return out


#: Params that map a predicate's variant onto something this package has a
#: fixed vocabulary for. Validated here rather than at evaluation time: a
#: typo in one of these produces a finding carrying a value nothing else in
#: the report uses, which is worse than a rule that refuses to load.
_BY_VARIANT = (("severityByVariant", model.SEVERITIES),
               ("confidenceByVariant", tuple(CONFIDENCE_BASIS)))


def _variant_problems(params, where):
    out = []
    for field, allowed in _BY_VARIANT:
        mapping = params.get(field)
        if mapping is None:
            continue
        if not isinstance(mapping, dict):
            out.append(Problem(f"{where}.{field}",
                               "must be an object mapping a variant to "
                               + "one of " + ", ".join(allowed)))
            continue
        for variant in sorted(mapping):
            if mapping[variant] not in allowed:
                out.append(Problem(
                    f"{where}.{field}.{variant}",
                    f"{mapping[variant]!r} is not one of "
                    + ", ".join(allowed)))
    return out


_REQUIRED_HINT = {
    "owner": "a finding nobody owns is a finding nobody acts on; name a "
             "person or a rotation address",
    "action": "a finding with no recommended action is an observation, and "
              "observations belong in the progress section",
    "confidenceBasis": "one of " + ", ".join(CONFIDENCE_BASIS)
                       + "; the confidence level is derived from it",
}


def prohibited_problems(document, where):
    """Scan a whole rule document for a subject this platform will not report."""
    out = []
    for field, text in sorted(_strings(document)):
        for term, pattern in _PROHIBITED_RE:
            if pattern.search(text):
                out.append(Problem(
                    f"{where}.{field}" if field else where,
                    f"names {term!r}, which this platform does not measure",
                    _WHY[term]))
    return out


def _strings(value, prefix=""):
    """Every string in a nested document, with the path that reached it."""
    out = []
    if isinstance(value, dict):
        for key, child in value.items():
            out.append((f"{prefix}{key}" if prefix else key, str(key)))
            out.extend(_strings(child, f"{prefix}{key}."))
    elif isinstance(value, (list, tuple)):
        for index, child in enumerate(value):
            out.extend(_strings(child, f"{prefix.rstrip('.')}[{index}]."))
    elif isinstance(value, str):
        out.append((prefix.rstrip("."), value))
    return out
