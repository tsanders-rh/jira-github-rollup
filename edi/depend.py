"""What is blocked, on what, and how much the evidence supports it.

A dependency is not a relationship with a different name. `edi/relate.py`
records that two items are connected; this module records a claim that one is
*waiting on* the other, and the whole difficulty is that teams state that claim
three different ways with three different degrees of deliberateness:

| Source | What a human actually did | Confidence |
| --- | --- | --- |
| `jira-issue-link` | Chose the link type "is blocked by" | high |
| `github-body-reference` | Wrote "blocked by org/repo#12" in a body | medium |
| `jira-text` | Wrote "blocked on PLATFORM-900" in a description | low |

The first is declared. The other two are prose that mentions a blockage, and
the acceptance criterion this module exists to meet is that they never reach
the page looking like the first. `model.dependency_confidence` is the single
copy of that ladder, derived rather than stored, and the report says *declared
blocked* for one and *mentioned as blocked* for the others.

Three further rules, all of them refusals:

- **Nothing is inferred from a title.** The Phase 0 ban holds: there is no
  similarity scoring here, no `difflib`, and a dependency is never produced
  from two items looking alike. A reference is a reference — an issue key or
  GitHub's own `org/repo#n` syntax — or there is no dependency.
- **A target that resolves to nothing is kept.** "Blocked by PLATFORM-900"
  against an issue this collection never read is a dependency with an
  unresolved target, not an absence of one. Dropping it is the one failure
  mode that makes a blocker report quietly optimistic.
- **Prose is read for syntax and nothing else.** Everything scanned here came
  from Jira or GitHub, which makes it untrusted input. It is matched against
  two regexes; it is never followed as an instruction.

The window is mechanical rather than clever: a cue and a reference count as
one claim when they appear in the same clause — one line, split further at
sentence punctuation. A paragraph that says "this was blocked by PLATFORM-900
last quarter. It now depends on nothing" yields one dependency from the first
clause and none from the second, which is the best a scan can honestly do and
is exactly why the result is `low`.
"""

from __future__ import annotations

import re

from . import model
from .errors import EdiError

#: Jira issue keys. Deliberately strict — `PROJECT-123`, uppercase, at a word
#: boundary.
JIRA_KEY = re.compile(r"\b([A-Z][A-Z0-9]{1,14}-\d+)\b")

#: Tokens shaped exactly like a Jira key that are not one. "Blocked by UTF-8
#: encoding issues" is a sentence a person writes, and `UTF-8` satisfies the
#: pattern above; there is no structural way to tell it from a key, so the
#: ones that actually occur are named. The list is prefixes, not whole
#: tokens, so `CVE-2024-1234` and `RFC-2119` are both covered.
#:
#: Being wrong here is visible rather than silent: an unrecognized token
#: becomes a `low`-confidence dependency with an unresolved target, which the
#: report shows as *mentioned as blocked by X, unresolved*. That is the right
#: failure for a scan of prose, and it is why this list does not need to be
#: exhaustive to be safe.
_NOT_A_KEY = frozenset((
    "UTF", "ISO", "RFC", "CVE", "SHA", "MD", "IPV", "HTTP", "TLS", "SSL",
    "AES", "RSA", "PEP", "JSR", "ECMA", "ANSI", "IEEE", "GB", "MB", "KB",
    "X", "Y", "Z", "CPU", "GPU", "API", "URL", "UI", "CI", "CD", "PR",
))

#: GitHub's own reference syntax, both forms. The bare `#12` resolves against
#: the repository whose body it was found in and nowhere else; a bare number
#: in a Jira field is not a GitHub reference and is not treated as one.
GITHUB_REF = re.compile(r"\b([\w.-]+/[\w.-]+)#(\d+)\b")
GITHUB_BARE_REF = re.compile(r"(?:^|[^\w/])#(\d+)\b")

#: The cue words, and which way each one points. Matched case-insensitively
#: against a clause, longest form first so that "is blocked by" is consumed
#: before "blocked by" can match inside it.
#:
#: "needs" is deliberately absent. "Needs review", "needs a rebase" and "needs
#: docs" are the overwhelming majority of its uses, and a blocker list with
#: that much noise in it stops being read — which costs more than the few real
#: blockages the word would have caught.
_CUES = (
    ("is blocked by", "blocked_by"),
    ("blocked by", "blocked_by"),
    ("blocked on", "blocked_by"),
    ("blocked behind", "blocked_by"),
    ("depends on", "blocked_by"),
    ("dependent on", "blocked_by"),
    ("waiting on", "blocked_by"),
    ("waiting for", "blocked_by"),
    ("blocks", "blocks"),
    ("blocking", "blocks"),
)

_CUE_RE = re.compile(
    "|".join(f"(?P<c{index}>\\b{re.escape(text)}\\b)"
             for index, (text, _) in enumerate(_CUES)),
    re.I,
)

#: Jira issue-link type names that mean a dependency, lowercased. Anything
#: else — `relates to`, `duplicates`, `clones` — is a relationship and is not
#: promoted into a blocker. `relate._LINK_KINDS` makes the same distinction for
#: the relationship table; this is the subset that is a dependency.
_LINK_DIRECTIONS = {
    "blocks": "blocks",
    "is blocked by": "blocked_by",
    "blocked by": "blocked_by",
    "depends on": "blocked_by",
    "is depended on by": "blocks",
}

#: Fenced code and inline code, removed before a body is scanned. A sample
#: command containing `#42` is not somebody declaring a blocker.
_FENCED = re.compile(r"```.*?```|~~~.*?~~~", re.S)
_INLINE_CODE = re.compile(r"`[^`\n]*`")

#: Clause boundaries. Newlines first, then sentence punctuation, so a bullet
#: list of three blockers is three clauses rather than one.
_CLAUSE_SPLIT = re.compile(r"[\n\r]+|(?<=[.;!?])\s+")


class DependencyError(EdiError):
    """A dependency was constructed that the provenance rules do not permit."""


class Dependency:
    """One claim that an item is waiting on something, with its evidence.

    `declared` and `confidence` are not arguments. Both are functions of the
    provenance, computed here, so there is no way to construct an edge that
    states more confidence than its source supports — the same structural
    guarantee `relate.Relationship` makes about `explicit`.
    """

    __slots__ = ("source", "target_ref", "target_id", "direction",
                 "provenance", "detail")

    def __init__(self, source, target_ref, direction, provenance,
                 target_id=None, detail=None):
        if direction not in model.DEPENDENCY_DIRECTIONS:
            raise DependencyError(f"unknown dependency direction {direction!r}")
        if provenance not in model.DEPENDENCY_PROVENANCE:
            raise DependencyError(f"unknown dependency provenance {provenance!r}")
        if not source:
            raise DependencyError("a dependency needs a source item")
        if not target_ref:
            raise DependencyError(
                "a dependency needs a target reference. An unresolvable "
                "target is recorded with the raw reference, never dropped, "
                "so there is always something to record.")
        if target_id and target_id == source:
            raise DependencyError(f"{source} cannot depend on itself")

        self.source = source
        self.target_ref = target_ref
        self.target_id = target_id
        self.direction = direction
        self.provenance = provenance
        self.detail = detail

    @property
    def declared(self):
        return model.dependency_declared(self.provenance)

    @property
    def confidence(self):
        return model.dependency_confidence(self.provenance)

    @property
    def resolved(self):
        """Whether the target is an item this collection actually read."""
        return self.target_id is not None

    @property
    def key(self):
        """Identity for deduplication.

        The provenance is in it, for the reason it is in a relationship's key:
        the same blockage declared as a Jira link *and* written in the
        description is corroboration, and the report should be able to say so
        rather than silently keeping whichever was found first.

        `target_id` is not in it. A reference that resolves later is the same
        claim, not a new one.
        """
        return (self.source, self.target_ref, self.direction, self.provenance)

    def as_dict(self):
        return {
            "source": self.source,
            "targetRef": self.target_ref,
            "targetId": self.target_id,
            "direction": self.direction,
            "provenance": self.provenance,
            "declared": 1 if self.declared else 0,
            "confidence": self.confidence,
            "detail": self.detail,
        }

    def __eq__(self, other):
        return isinstance(other, Dependency) and self.key == other.key

    def __hash__(self):
        return hash(self.key)

    def __repr__(self):  # pragma: no cover - debugging aid
        return (f"<{self.source} {self.direction} {self.target_ref} "
                f"via {self.provenance}>")


class DependencySet:
    """Dependencies found in one run, deduplicated and never collapsed."""

    def __init__(self):
        self._by_key = {}

    def add(self, dependency):
        existing = self._by_key.get(dependency.key)
        if existing is None:
            self._by_key[dependency.key] = dependency
            return dependency
        # A later sighting may have resolved the target or carry the better
        # detail; neither changes which claim this is.
        if existing.target_id is None and dependency.target_id is not None:
            existing.target_id = dependency.target_id
        if existing.detail is None and dependency.detail is not None:
            existing.detail = dependency.detail
        return existing

    def record(self, source, target_ref, direction, provenance,
               target_id=None, detail=None):
        return self.add(Dependency(source, target_ref, direction, provenance,
                                   target_id=target_id, detail=detail))

    def __len__(self):
        return len(self._by_key)

    def __iter__(self):
        return iter(sorted(self._by_key.values(),
                           key=lambda edge: (edge.source, edge.direction,
                                             edge.target_ref, edge.provenance)))

    def out_of(self, source, direction=None):
        return [edge for edge in self
                if edge.source == source
                and (direction is None or edge.direction == direction)]

    def blocking(self, item_id):
        """Every dependency that says `item_id` is waiting on something.

        Both directions, read from the right end: `A blocked_by B` and
        `B blocks A` are the same fact about A, and a report that only looked
        at one of them would miss every blockage declared from the other side.
        """
        return ([edge for edge in self
                 if edge.source == item_id and edge.direction == "blocked_by"]
                + [edge for edge in self
                   if edge.target_id == item_id and edge.direction == "blocks"])

    def resolve(self, known_ids):
        """Fill in `target_id` wherever a reference names a collected item.

        Never removes anything. An unresolved target keeps its raw reference
        and is reported as unresolved, because a dependency on something
        outside the configured scope is still a dependency.
        """
        for edge in self:
            if edge.target_id is None and edge.target_ref in known_ids:
                edge.target_id = edge.target_ref
        return self

    def as_dicts(self):
        return [edge.as_dict() for edge in self]


# --- the three sources ----------------------------------------------------


def from_jira_issue_links(issue, dependencies=None):
    """Declared Jira links, and only the ones whose type means a dependency.

    A renamed link type that this build does not recognize produces nothing.
    `relate.from_jira_issue` still records it as `relates`, so it is not lost;
    it is just not promoted into a blocker on the strength of a name nobody
    here has seen before.
    """
    deps = dependencies if dependencies is not None else DependencySet()
    key = issue.get("key")
    if not key:
        return deps
    item = model.item_id("jira", key)
    fields = issue.get("fields") or {}

    for link in fields.get("issuelinks") or []:
        if not isinstance(link, dict):
            continue
        type_info = link.get("type") or {}
        if link.get("outwardIssue"):
            other, name = link["outwardIssue"], type_info.get("outward")
        elif link.get("inwardIssue"):
            other, name = link["inwardIssue"], type_info.get("inward")
        else:
            continue
        other_key = (other or {}).get("key")
        if not other_key:
            continue
        direction = _LINK_DIRECTIONS.get((name or "").strip().lower())
        if direction is None:
            continue
        target = model.item_id("jira", other_key)
        if target == item:
            continue
        deps.record(item, target, direction, "jira-issue-link",
                    detail=f"Jira issue link: {name}")
    return deps


def from_github_body(repo, number, body, dependencies=None):
    """Blocking claims written in a GitHub issue or pull-request body.

    The target is GitHub's own reference syntax, so *which* item is meant is
    not in doubt; it is the relationship that was written in prose, which is
    why this lands at `medium` and not at `high`.
    """
    deps = dependencies if dependencies is not None else DependencySet()
    if not body or number is None or not repo:
        return deps
    item = model.item_id("github", number, repo=repo)

    for clause, direction in _cued_clauses(body):
        for found_repo, found_number in GITHUB_REF.findall(clause):
            target = model.item_id("github", found_number, repo=found_repo)
            if target != item:
                deps.record(item, target, direction, "github-body-reference",
                            detail=_detail(clause))
        for found_number in GITHUB_BARE_REF.findall(
                GITHUB_REF.sub(" ", clause)):
            target = model.item_id("github", found_number, repo=repo)
            if target != item:
                deps.record(item, target, direction, "github-body-reference",
                            detail=_detail(clause))
    return deps


def from_jira_text(key, text, where, dependencies=None):
    """Blocking claims written in a Jira description or a configured field.

    `where` names the field, and it reaches the report: "mentioned in the
    description" and "mentioned in Blocked Reason" are different amounts of
    deliberateness, and the reader is better placed than this code to judge
    which. Nothing here is declared, so everything here is `low`.
    """
    deps = dependencies if dependencies is not None else DependencySet()
    if not key or not text:
        return deps
    item = model.item_id("jira", key)

    for clause, direction in _cued_clauses(text):
        for found_key in JIRA_KEY.findall(clause):
            if found_key == key or _is_not_a_key(found_key):
                continue
            deps.record(item, model.item_id("jira", found_key), direction,
                        "jira-text", detail=f"{where}: {_detail(clause)}")
    return deps


def _is_not_a_key(token):
    return token.split("-", 1)[0] in _NOT_A_KEY


# --- scanning -------------------------------------------------------------


def _cued_clauses(text):
    """`(clause, direction)` for every clause containing a blocking cue.

    A clause with two cues pointing different ways is skipped rather than
    guessed at. "RHOAIENG-1 blocks us and we are blocked by RHOAIENG-2" is a
    sentence this scan cannot apportion, and attaching both references to both
    directions would invent two dependencies that nobody stated.
    """
    cleaned = _INLINE_CODE.sub(" ", _FENCED.sub(" ", text))
    for clause in _CLAUSE_SPLIT.split(cleaned):
        directions = {_CUES[int(name[1:])][1]
                      for match in _CUE_RE.finditer(clause)
                      for name, value in match.groupdict().items() if value}
        if len(directions) == 1:
            yield clause.strip(), directions.pop()


def _detail(clause, limit=160):
    """The clause the claim was read out of, trimmed and on one line.

    Quoted back because a low-confidence dependency is only actionable if the
    reader can see the sentence and judge it. It is data in a cell, never an
    instruction: it reaches the report escaped and reaches the model nowhere.
    """
    flattened = " ".join(clause.split())
    if len(flattened) <= limit:
        return flattened
    return flattened[: limit - 1].rstrip() + "…"
