"""Relationships between work items, and where each one came from.

Two rules shape this module, and both are structural rather than advisory.

**An edge cannot exist without a provenance.** `Relationship` has no default
for it, and `explicit` is derived from it rather than passed in, so there is no
way to write an edge that claims more authority than its source supports.

**An inferred upstream mapping cannot be constructed.** Hard constraint 3 says
the skill never guesses which GitHub epic corresponds to a Jira issue. Here
that is enforced in the constructor: `kind="upstream_mapping"` with a
provenance outside `EXPLICIT_PROVENANCE` raises. There is no title matching, no
similarity scoring and no fuzzy match anywhere in this package — `jgr.util`
has a `similarity()` function and it is deliberately not imported.

Everything in here reads text that came from Jira or GitHub. That text is data,
never instruction: it is scanned for link syntax and nothing else.
"""

from __future__ import annotations

import re

from ._jgr import refs as _refs
from . import model
from .errors import EdiError

#: Jira issue-link type names, lowercased, mapped onto our three link kinds.
#: Sites rename these freely, so an unrecognized name becomes `relates` — the
#: weakest claim — rather than being dropped or guessed into `blocks`.
_LINK_KINDS = {
    "blocks": "blocks",
    "is blocked by": "blocked_by",
    "blocked by": "blocked_by",
    "depends on": "blocked_by",
    "is depended on by": "blocks",
    "cloners": "relates",
    "clones": "relates",
    "is cloned by": "relates",
    "relates to": "relates",
    "duplicates": "relates",
    "is duplicated by": "relates",
}

#: GitHub timeline events that mean "someone linked these two things". A
#: `cross-referenced` event is a mention; `connected`/`closes` is a declared
#: closing relationship. They are kept apart because one is a hint and the
#: other is an assertion about delivery.
_TIMELINE_CROSS_REF = "cross-referenced"
_TIMELINE_CONNECTED = ("connected", "disconnected")

#: A remote link whose relationship text says it is the upstream work. Matches
#: `jgr.refs.UPSTREAM_SECTION` plus the forms Jira's remote-link UI produces.
UPSTREAM_RELATIONSHIP = re.compile(
    r"upstream|implement(s|ed|ation)?\b|tracked\s+(in|by)", re.I
)


class RelationshipError(EdiError):
    """An edge was constructed that the provenance rules do not permit."""


class Relationship:
    """One directed edge, with the evidence that produced it.

    `explicit` is not an argument. It is `provenance in EXPLICIT_PROVENANCE`,
    computed here, so the two can never disagree in the database.
    """

    __slots__ = ("source", "target", "kind", "provenance", "explicit", "detail")

    def __init__(self, source, target, kind, provenance, detail=None):
        if kind not in model.RELATIONSHIP_KINDS:
            raise RelationshipError(f"unknown relationship kind {kind!r}")
        if provenance not in model.RELATIONSHIP_PROVENANCE:
            raise RelationshipError(f"unknown provenance {provenance!r}")
        if not source or not target:
            raise RelationshipError("a relationship needs both ends")
        if source == target:
            raise RelationshipError(f"{source} cannot relate to itself")

        explicit = provenance in model.EXPLICIT_PROVENANCE
        if kind == "upstream_mapping" and not explicit:
            # The constraint this package exists to not violate.
            raise RelationshipError(
                f"refusing to record an upstream mapping {source} -> {target} "
                f"from {provenance!r}: an upstream mapping must come from a "
                "human-created link or an approved configuration entry. "
                "Guessing one is the failure mode this design rules out."
            )

        self.source = source
        self.target = target
        self.kind = kind
        self.provenance = provenance
        self.explicit = explicit
        self.detail = detail

    @property
    def key(self):
        """Identity for deduplication.

        Provenance is part of it: the same edge found in a Jira parent field
        and in a GitHub sub-issue list is corroboration worth keeping, not a
        duplicate to discard.
        """
        return (self.source, self.target, self.kind, self.provenance)

    def as_dict(self):
        return {
            "source": self.source,
            "target": self.target,
            "kind": self.kind,
            "provenance": self.provenance,
            "explicit": 1 if self.explicit else 0,
            "detail": self.detail,
        }

    def __eq__(self, other):
        return isinstance(other, Relationship) and self.key == other.key

    def __hash__(self):
        return hash(self.key)

    def __repr__(self):  # pragma: no cover - debugging aid
        return (f"<{self.kind} {self.source} -> {self.target} "
                f"via {self.provenance}>")


class RelationshipSet:
    """Edges found in one run, deduplicated but never collapsed.

    An item that contributes to three parents keeps three parent edges. The
    temptation is to pick one "real" parent so a tree walk is simpler; doing
    that would silently drop two of the three relationships and misattribute
    shared work to whichever epic happened to be reached first.
    """

    def __init__(self):
        self._by_key = {}

    def add(self, relationship):
        existing = self._by_key.get(relationship.key)
        if existing is None:
            self._by_key[relationship.key] = relationship
        elif existing.detail is None and relationship.detail is not None:
            self._by_key[relationship.key] = relationship
        return self._by_key[relationship.key]

    def record(self, source, target, kind, provenance, detail=None):
        return self.add(Relationship(source, target, kind, provenance, detail))

    def __len__(self):
        return len(self._by_key)

    def __iter__(self):
        return iter(sorted(self._by_key.values(),
                           key=lambda edge: (edge.source, edge.kind,
                                             edge.target, edge.provenance)))

    def out_of(self, source, kind=None):
        return [edge for edge in self
                if edge.source == source and (kind is None or edge.kind == kind)]

    def into(self, target, kind=None):
        return [edge for edge in self
                if edge.target == target and (kind is None or edge.kind == kind)]

    def parents_of(self, item):
        """Every parent, in every system. Deliberately a list."""
        return [edge.source for edge in self
                if edge.target == item and edge.kind in ("parent", "sub_issue",
                                                         "task_list")]

    def as_dicts(self):
        return [edge.as_dict() for edge in self]


# --- Jira -----------------------------------------------------------------


def _gh_id(ref):
    """`org/repo#12` -> `gh:org/repo#12`."""
    repo, _, number = ref.partition("#")
    return model.item_id("github", number, repo=repo)


def from_jira_issue(issue, relationships=None, config_mapping_targets=()):
    """Normalize the edges declared on one Jira issue payload.

    `config_mapping_targets` is the set of GitHub ids a human has already
    mapped to this issue in configuration. A reference that matches one of them
    is corroboration; it does not change the mapping's provenance.
    """
    edges = relationships if relationships is not None else RelationshipSet()
    key = issue.get("key")
    if not key:
        return edges
    item = model.item_id("jira", key)
    fields = issue.get("fields") or {}

    parent = fields.get("parent")
    if isinstance(parent, dict) and parent.get("key"):
        edges.record(model.item_id("jira", parent["key"]), item,
                     "parent", "jira-parent", "parent field")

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
        kind = _LINK_KINDS.get((name or "").strip().lower(), "relates")
        edges.record(item, model.item_id("jira", other_key), kind,
                     "jira-issue-link", f"issue link: {name or type_info.get('name')}")

    return edges


def upstream_from_description(issue, relationships=None):
    """Upstream mappings asserted in the issue's description.

    Only a reference inside a heading that `jgr.refs.UPSTREAM_SECTION` matches
    becomes an `upstream_mapping`. A GitHub link mentioned anywhere else in the
    description is recorded as `cross_reference` with incidental provenance,
    which is visible in the report but is never treated as the mapping.
    """
    edges = relationships if relationships is not None else RelationshipSet()
    key = issue.get("key")
    if not key:
        return edges
    item = model.item_id("jira", key)

    for section in issue.get("descriptionSections") or []:
        heading = section.get("heading") or ""
        found, _ = _refs.scan(section.get("text") or "")
        upstream = bool(_refs.UPSTREAM_SECTION.search(heading))
        for hit in found:
            if upstream:
                edges.record(item, _gh_id(hit["ref"]), "upstream_mapping",
                             "description-upstream-section",
                             f"description section '{heading}'")
            else:
                edges.record(item, _gh_id(hit["ref"]), "cross_reference",
                             "incidental-description",
                             f"description section '{heading}'")

    if not issue.get("descriptionSections"):
        found, _ = _refs.scan(issue.get("description") or "")
        for hit in found:
            # No section structure means no evidence of intent. Incidental.
            edges.record(item, _gh_id(hit["ref"]), "cross_reference",
                         "incidental-description", "issue description")
    return edges


def upstream_from_remote_links(key, links, relationships=None):
    """Upstream mappings from Jira remote links.

    A remote link is a deliberate act — someone attached that URL to that
    issue — but only a *labelled* one says what it means. An unlabelled link to
    a GitHub issue is a cross reference.
    """
    edges = relationships if relationships is not None else RelationshipSet()
    item = model.item_id("jira", key)
    for link in links or []:
        if not isinstance(link, dict):
            continue
        obj = link.get("object") or {}
        text = " ".join(str(part) for part in
                        (link.get("relationship"), obj.get("title"), obj.get("summary"))
                        if part)
        found, _ = _refs.scan(obj.get("url") or "")
        labelled = bool(UPSTREAM_RELATIONSHIP.search(text))
        for hit in found:
            if labelled:
                edges.record(item, _gh_id(hit["ref"]), "upstream_mapping",
                             "labelled-web-link",
                             f"remote link: {link.get('relationship') or obj.get('title')}")
            else:
                edges.record(item, _gh_id(hit["ref"]), "cross_reference",
                             "incidental-description", "unlabelled remote link")
    return edges


def from_config_mappings(config, relationships=None):
    """Upstream mappings asserted in configuration — the documented fallback.

    These are allowed to produce `upstream_mapping` because configuration
    requires a named approver (`config._validate_mappings`). The provenance
    records that a person asserted it, not that the system worked it out.
    """
    edges = relationships if relationships is not None else RelationshipSet()
    for entry in config.mappings:
        edges.record(
            model.item_id("jira", entry["jira"]),
            _gh_id(entry["github"]),
            "upstream_mapping",
            "config-mapping",
            f"configured mapping approved by {entry.get('approvedBy')}",
        )
    return edges


# --- GitHub ---------------------------------------------------------------


def from_github_sub_issues(repo, number, children, relationships=None):
    edges = relationships if relationships is not None else RelationshipSet()
    parent = model.item_id("github", number, repo=repo)
    for child in children or []:
        if not isinstance(child, dict):
            continue
        child_repo = repo_of(child) or repo
        child_number = child.get("number")
        if child_number is None:
            continue
        edges.record(parent, model.item_id("github", child_number, repo=child_repo),
                     "sub_issue", "github-sub-issue", "sub-issues API")
    return edges


def from_github_timeline(repo, number, events, relationships=None):
    """Cross references and closing links, kept apart.

    A `cross-referenced` event is someone mentioning this issue somewhere. A
    `connected` event, or a PR's `closingIssuesReferences`, is a declared claim
    that the PR delivers the issue. Treating a mention as delivery evidence is
    how a report ends up saying work is done because somebody linked to it in a
    comment.
    """
    edges = relationships if relationships is not None else RelationshipSet()
    item = model.item_id("github", number, repo=repo)
    for event in events or []:
        if not isinstance(event, dict):
            continue
        name = (event.get("event") or "").strip().lower()
        source = event.get("source") or {}
        other = source.get("issue") or {}
        other_number = other.get("number")
        other_repo = repo_of(other)
        if other_number is None or not other_repo:
            continue
        other_id = model.item_id("github", other_number, repo=other_repo)
        if name == _TIMELINE_CROSS_REF:
            edges.record(other_id, item, "cross_reference", "github-timeline",
                         "timeline cross-reference")
        elif name in _TIMELINE_CONNECTED:
            edges.record(other_id, item, "sub_issue", "github-timeline",
                         f"timeline {name}")
    return edges


def from_pull_request(repo, number, closing_references, relationships=None):
    """A PR's declared closing references. `closes`, never `cross_reference`."""
    edges = relationships if relationships is not None else RelationshipSet()
    pull = model.item_id("github", number, repo=repo)
    for reference in closing_references or []:
        if not isinstance(reference, dict):
            continue
        target_repo = repo_of(reference) or repo
        target_number = reference.get("number")
        if target_number is None:
            continue
        edges.record(pull, model.item_id("github", target_number, repo=target_repo),
                     "closes", "github-closing-reference",
                     "declared closing reference")
    return edges


def repo_of(payload):
    """Pull `owner/name` out of whichever shape GitHub used this time."""
    repository = payload.get("repository")
    if isinstance(repository, dict):
        name = repository.get("nameWithOwner")
        if name:
            return name
        owner = repository.get("owner")
        owner_login = owner.get("login") if isinstance(owner, dict) else owner
        if owner_login and repository.get("name"):
            return f"{owner_login}/{repository['name']}"
    url = payload.get("html_url") or payload.get("url") or ""
    found, _ = _refs.scan(url)
    if found:
        return found[0]["ref"].split("#", 1)[0]
    return None


# --- tracking model -------------------------------------------------------


class Surface:
    """What one system showed us about how an item's work is tracked.

    `linked` and `observed` are separate because they fail differently. An item
    with no GitHub link has no upstream surface to read; an item with a link we
    were refused has one we could not read. The first is a planning gap, the
    second is a collection gap, and only the second makes the answer unknown.
    """

    __slots__ = ("system", "linked", "observed", "children", "movement", "detail")

    def __init__(self, system, linked=False, observed=False, children=0,
                 movement=False, detail=None):
        self.system = system
        self.linked = linked
        self.observed = observed
        self.children = children
        self.movement = movement
        self.detail = detail

    @property
    def readable(self):
        return self.linked and self.observed

    @property
    def unreadable(self):
        return self.linked and not self.observed


def derive_tracking_model(jira, github):
    """Decide where an item's execution is actually tracked.

    Returns `{"model", "confidence", "basis"}`. Movement — a child that has
    started or finished — is the evidence, not the mere existence of children:
    a release can carry a full tree of untouched Jira children while every
    commit lands against a GitHub epic, and counting structure alone would call
    that `hybrid` and be wrong about both halves.

    `confidence` is not decoration. "Jira shows movement and GitHub refused us"
    is genuinely `jira-native` as far as anyone can tell, and genuinely weaker
    evidence than "Jira shows movement and GitHub showed none". Collapsing the
    two would let a 403 masquerade as a finding.
    """
    basis = []

    if jira.unreadable and github.unreadable:
        return _answer("inaccessible", "high",
                       ["neither system could be read for this item"])
    if not jira.linked and not github.linked:
        return _answer("unknown", "low",
                       ["the item has no observable presence in either system"])

    if jira.readable:
        basis.append(
            f"jira: {jira.children} children, "
            + ("movement observed" if jira.movement else "no movement observed")
        )
    elif jira.unreadable:
        basis.append("jira: could not be read")
    else:
        basis.append("jira: no presence")

    if github.readable:
        basis.append(
            f"github: {github.children} children, "
            + ("movement observed" if github.movement else "no movement observed")
        )
    elif github.unreadable:
        basis.append("github: linked but could not be read")
    else:
        basis.append("github: no upstream link")

    jira_moves = jira.readable and jira.movement
    github_moves = github.readable and github.movement

    if jira_moves and github_moves:
        return _answer("hybrid", "high", basis)

    if jira_moves:
        if github.unreadable:
            # Could still be hybrid. Say jira-native, but weakly.
            return _answer("jira-native", "low", basis)
        if not github.linked:
            # Unlinked upstream work cannot be ruled out, only not found.
            return _answer("jira-native", "medium", basis)
        return _answer("jira-native", "high", basis)

    if github_moves:
        if jira.unreadable:
            return _answer("github-native", "low", basis)
        return _answer("github-native", "high", basis)

    if jira.unreadable or github.unreadable:
        return _answer("unknown", "low", basis)

    if jira.children or github.children:
        # Structure exists and nothing has moved. That is a real, reportable
        # state — work is planned and unstarted — not an unknown.
        return _answer("not-established", "high", basis)

    return _answer("not-established", "medium", basis)


def _answer(tracking_model, confidence, basis):
    assert tracking_model in model.TRACKING_MODELS
    assert confidence in model.CONFIDENCE
    return {"model": tracking_model, "confidence": confidence, "basis": list(basis)}
