"""One collection: run the walk, normalize what it found, hand it to the store.

This is the layer that turns raw payloads into the vocabulary in `edi.model`,
and it is where most of the "unknown is never zero" discipline actually bites.
Three places in particular:

- An item we could not read gets `status_category = "unknown"`, never `todo`.
- An epic's tracking model comes from `relate.derive_tracking_model`, which
  needs to know the difference between "GitHub showed nothing" and "GitHub
  refused us"; the surfaces assembled here preserve that.
- Commitment is `unknown` unless the configuration says how to decide. Being
  in a fix version is not being committed to.

Raw payloads go to the cache under `$JGR_HOME`, never to stdout.
"""

from __future__ import annotations

from . import depend, evidence, model, paths, relate, traverse
from ._jgr import cache as _cache
from ._jgr import util as _util

#: Status buckets that mean somebody has done something to the item. Used to
#: decide where execution is actually happening, so `not_planned` is excluded:
#: closing an issue as not planned is scope leaving, not work occurring.
MOVED = ("in_progress", "done")

#: What the walk appends to an item id when the gap is in one of its link
#: surfaces rather than in the item itself. Each one tells us a different half
#: of the item went unread, and conflating them with a clean read is how a 403
#: becomes a planning gap against somebody's epic.
_SURFACE_SUFFIXES = {
    " remote links": "github",
    " sub-issues": "github",
    " timeline": "github",
    " checks": "github",
}


def unread_surfaces(gaps, nodes):
    """`{(item_id, "jira" | "github")}` — the surfaces that went unread.

    A refused child query means the Jira side of an item was not fully seen; a
    refused remote-links read means the GitHub side was not. Neither is the
    same as looking and finding nothing, and `derive_tracking_model` needs the
    difference to answer `unknown` instead of `not-established`.
    """
    unread = set()
    for gap in gaps:
        subject = gap["subject"]
        for suffix, side in _SURFACE_SUFFIXES.items():
            if subject.endswith(suffix):
                unread.add((subject[: -len(suffix)], side))
                break
        else:
            node = nodes.get(subject)
            if node is not None:
                unread.add((subject, node.system))
    return unread


class Collection:
    """Everything one run observed, in the shape the store writes."""

    def __init__(self, release_id, config_version, run_id, trigger="manual"):
        self.release_id = release_id
        self.config_version = config_version
        self.run_id = run_id
        self.trigger = trigger
        self.started_at = None
        self.finished_at = None
        self.completeness = "failed"
        self.nodes = []
        self.edges = relate.RelationshipSet()
        self.dependencies = depend.DependencySet()
        self.gaps = []
        self.requests = {"jira": 0, "github": 0}
        self.states = {}
        self.memberships = []
        self.truncated = False
        self.note = None

    @property
    def items_observed(self):
        return sum(1 for node in self.nodes if node["access"] == "ok")

    @property
    def items_unreachable(self):
        return sum(1 for node in self.nodes if node["access"] != "ok")

    def gaps_by_reason(self):
        counts = {}
        for gap in self.gaps:
            counts[gap["reason"]] = counts.get(gap["reason"], 0) + 1
        return counts

    def summary(self):
        """The freshness and completeness block, in one place.

        Every report format renders this and none of them may omit it, so it
        is built once here rather than three times downstream.
        """
        return {
            "runId": self.run_id,
            "releaseId": self.release_id,
            "configVersion": self.config_version,
            "trigger": self.trigger,
            "startedAt": self.started_at,
            "collectedAt": self.finished_at,
            "completeness": self.completeness,
            "itemsObserved": self.items_observed,
            "itemsUnreachable": self.items_unreachable,
            "gapCount": len(self.gaps),
            "gapsByReason": self.gaps_by_reason(),
            "requests": dict(self.requests),
            "truncated": bool(self.truncated),
        }


def new_run_id(now=None):
    """Sortable, and distinct for several runs on the same day.

    Seconds plus a short random suffix. A date-stamped id would make the
    second collection of the morning overwrite the first, and seconds alone
    would do the same to two runs started together. Retrying a specific run
    is done by passing its id back in, not by hoping the clock repeats.
    """
    import binascii
    import os as _os

    suffix = binascii.hexlify(_os.urandom(2)).decode("ascii")
    return "run-" + _util.stamp(now or _util.utcnow()) + "-" + suffix


class Collector:
    def __init__(self, config, jira=None, github=None, cache=None):
        self.config = config
        self.jira = jira
        self.github = github
        self.cache = cache

    def run(self, trigger="manual", run_id=None, now=None):
        started = now or _util.utcnow()
        collection = Collection(
            self.config.release_id,
            self.config.version_hash,
            run_id or new_run_id(started),
            trigger=trigger,
        )
        collection.started_at = _util.iso(started)

        walk = traverse.Traverser(self.config, jira=self.jira,
                                  github=self.github).run()

        collection.nodes = [node.as_dict() for node in walk.nodes.values()]
        collection.edges = walk.edges
        collection.gaps = list(walk.gaps)
        collection.requests = dict(walk.requests)
        collection.truncated = walk.truncated
        collection.completeness = walk.completeness

        milestone_fingerprint = _util.canonical(self.config.milestones)
        unread = unread_surfaces(walk.gaps, walk.nodes)
        for item_id, node in walk.nodes.items():
            collection.states[item_id] = self._state_of(
                node, walk, milestone_fingerprint, unread
            )
        collection.memberships = self._memberships(walk)
        collection.dependencies = self._dependencies(walk)
        collection.finished_at = _util.iso(_util.utcnow())

        if self.cache is not None:
            self._cache_payloads(walk)
        return collection

    # --- per-item state ---------------------------------------------------

    def _state_of(self, node, walk, milestone_fingerprint, unread=frozenset()):
        if node.system == "jira":
            state = self._jira_state(node)
        else:
            state = self._github_state(node)

        if node.access != "ok":
            # Everything below is a claim about the item. We could not read
            # it, so the only honest bucket is unknown.
            state["statusCategory"] = "unknown"
            state["trackingModel"] = "inaccessible"
            state["trackingConfidence"] = "high"
        elif node.system == "github":
            # Nothing to derive. An item we read out of GitHub is tracked in
            # GitHub; the interesting question is only ever asked of the Jira
            # item that claims it.
            state["trackingModel"] = "github-native"
            state["trackingConfidence"] = "high"
        else:
            answer = self._tracking_model(node, walk, unread)
            state["trackingModel"] = answer["model"]
            state["trackingConfidence"] = answer["confidence"]

        state["evidenceHash"] = evidence.evidence_hash(
            node.payload,
            relationships=walk.edges.out_of(node.item_id)
            + walk.edges.into(node.item_id),
            milestone=milestone_fingerprint,
        )
        # The same payload without its surroundings. Stored beside the
        # evidence hash rather than derived from it, because a comparison
        # asking "did this item change" must not see a new child as one.
        state["contentHash"] = evidence.content_hash(node.payload)
        return state

    def _jira_state(self, node):
        fields = (node.payload or {}).get("fields") or {}
        status = fields.get("status") or {}
        category_key = (status.get("statusCategory") or {}).get("key")
        base = self.config.jira_base_url or ""
        estimate_field = self.config.jira_fields.get("estimate")
        return {
            "title": fields.get("summary"),
            "url": f"{base}/browse/{node.key}" if base else None,
            "statusName": status.get("name"),
            "statusCategory": model.jira_status_category(
                category_key, status.get("name"), self.config.status_overrides
            ),
            # The resolution, kept raw. A Jira issue in the done category with
            # no resolution is closed with nothing recorded about why, and the
            # rollup reports that separately from a completed one.
            "statusReason": (fields.get("resolution") or {}).get("name")
            if isinstance(fields.get("resolution"), dict) else None,
            "issueType": (fields.get("issuetype") or {}).get("name")
            if isinstance(fields.get("issuetype"), dict) else None,
            "labels": fields.get("labels") or [],
            # Raw, and kept per run: an item moving between fix versions is a
            # release-target change whether or not it is still in scope under
            # today's seeds, and membership alone cannot show that.
            "fixVersions": _version_names(fields.get("fixVersions")),
            "assignee": _display_name(fields.get("assignee")),
            "priority": (fields.get("priority") or {}).get("name"),
            "estimate": _number(fields.get(estimate_field)) if estimate_field
            else None,
        }

    def _github_state(self, node):
        payload = node.payload or {}
        return {
            "title": payload.get("title"),
            "url": payload.get("url") or payload.get("html_url"),
            "statusName": payload.get("state"),
            "statusCategory": model.github_status_category(
                payload.get("state"),
                payload.get("stateReason") or payload.get("state_reason"),
            ),
            "statusReason": payload.get("stateReason")
            or payload.get("state_reason"),
            "issueType": _github_type(payload),
            "labels": _label_names(payload.get("labels")),
            # A GitHub milestone is the nearest thing GitHub has to a fix
            # version, and it moves for the same reasons, so it is compared
            # the same way rather than given a column of its own.
            "fixVersions": _milestone_names(payload.get("milestone")),
            # The upstream due date, kept because a milestone landing after
            # the release milestone is the one upstream fact that can be
            # checked rather than asserted.
            "milestoneDue": _milestone_due(payload.get("milestone")),
            "assignee": _first_login(payload.get("assignees")),
            "priority": None,
            "estimate": None,
        }

    def _tracking_model(self, node, walk, unread=frozenset()):
        """Assemble both surfaces for one Jira item and ask `relate` to judge."""
        jira_children = [walk.nodes[edge.target]
                         for edge in walk.edges.out_of(node.item_id, "parent")
                         if edge.target in walk.nodes]
        upstream = [edge.target for edge in
                    walk.edges.out_of(node.item_id, "upstream_mapping")]
        github_children = []
        upstream_readable = False
        upstream_unread = (node.item_id, "github") in unread
        for target in upstream:
            upstream_node = walk.nodes.get(target)
            if upstream_node is None:
                continue
            if upstream_node.access != "ok" or (target, "github") in unread:
                upstream_unread = True
            if upstream_node.access == "ok":
                upstream_readable = True
                github_children.append(upstream_node)
                github_children.extend(
                    walk.nodes[edge.target]
                    for edge in walk.edges.out_of(target, "sub_issue")
                    if edge.target in walk.nodes
                )

        jira_surface = relate.Surface(
            "jira",
            # This method is only reached for a Jira node we read successfully.
            linked=True,
            # ...but its children may not have been. A refused child query is
            # not an item with no children.
            observed=(node.item_id, "jira") not in unread,
            children=len(jira_children),
            # The item's own status counts. An epic that is itself in progress
            # or done is execution happening in Jira, whatever its children
            # look like — without this, a finished epic with one stale open
            # child reads as "no observable execution".
            movement=self._moved(node)
            or any(self._moved(child) for child in jira_children),
        )
        github_surface = relate.Surface(
            "github",
            # A failed remote-links read means a link may exist and we could
            # not tell. That is `linked and not observed` — unreadable — which
            # weakens the answer rather than ruling GitHub out.
            linked=bool(upstream) or upstream_unread,
            observed=upstream_readable and not upstream_unread,
            children=len(github_children),
            movement=any(self._moved(child) for child in github_children),
        )
        return relate.derive_tracking_model(jira_surface, github_surface)

    def _moved(self, node):
        if node.access != "ok":
            return False
        if node.system == "jira":
            fields = (node.payload or {}).get("fields") or {}
            status = fields.get("status") or {}
            bucket = model.jira_status_category(
                (status.get("statusCategory") or {}).get("key"),
                status.get("name"), self.config.status_overrides)
        else:
            payload = node.payload or {}
            bucket = model.github_status_category(
                payload.get("state"),
                payload.get("stateReason") or payload.get("state_reason"))
        return bucket in MOVED

    # --- dependencies -----------------------------------------------------

    def _dependencies(self, walk):
        """What each readable item says it is waiting on, from three sources.

        Only readable nodes are scanned. An item we were refused has no text
        to read, and recording no dependency for it would be a claim this run
        is not entitled to make — which is why `derive_blocked` reports a
        blocked state of `unknown` for those rather than "not blocked".
        """
        deps = depend.DependencySet()
        blocked_field = self.config.jira_fields.get("blocked")

        for node in walk.nodes.values():
            if node.access != "ok":
                continue
            payload = node.payload or {}
            if node.system == "jira":
                fields = payload.get("fields") or {}
                depend.from_jira_issue_links(payload, deps)
                depend.from_jira_text(node.key, _text(fields.get("description")),
                                      "description", deps)
                if blocked_field:
                    depend.from_jira_text(
                        node.key, _text(fields.get(blocked_field)),
                        f"field {blocked_field}", deps)
            else:
                depend.from_github_body(node.repo, node.key,
                                        _text(payload.get("body")), deps)

        return deps.resolve(set(walk.nodes))

    # --- membership -------------------------------------------------------

    def _memberships(self, walk):
        """Why each item counts as part of this release, per role.

        An item reached from two seeds with different roles gets two rows. The
        release-level total deduplicates by item; the roles are kept so the
        report can say that a story is both directly committed scope and
        shared with another release rather than silently picking one.
        """
        roles = {seed["id"]: seed.get("role", "direct")
                 for seed in self.config.seeds}
        seed_commitment = {seed["id"]: seed.get("commitment")
                           for seed in self.config.seeds}
        rules = self.config.commitment_rules

        rows = {}
        for node in walk.nodes.values():
            for seed_id in sorted(set(node.roots)) or [None]:
                # A seed's own hits carry that seed's declared role. Anything
                # reached by walking down from one is contributing work, and is
                # kept out of the headline scope count on purpose.
                if node.depth == 0:
                    role = roles.get(seed_id, "direct")
                    provenance = "seed-query"
                else:
                    role = "contributing"
                    provenance = "parent-of-member"
                commitment = self._commitment(node, seed_commitment.get(seed_id),
                                              rules)
                key = (node.item_id, role)
                if key in rows:
                    continue
                rows[key] = {
                    "itemId": node.item_id,
                    "role": role,
                    "provenance": provenance,
                    "commitment": commitment,
                    "seedId": seed_id,
                }
        return [rows[key] for key in sorted(rows)]

    def _commitment(self, node, seed_commitment, rules):
        """Classification, with `unknown` as the honest default.

        Order: an explicit label, then the seed's declared commitment, then a
        configured fix-version implication, then the configured default. The
        fix-version step is off unless someone turned it on — "it is in the
        release" and "we committed to it" are different statements and the
        whole point of this field is to stop the first being read as the
        second.
        """
        if node.system == "jira" and node.access == "ok":
            labels = ((node.payload or {}).get("fields") or {}).get("labels") or []
            for label in labels:
                if label in rules["labels"]:
                    return rules["labels"][label]
        if seed_commitment:
            return seed_commitment
        if rules["fixVersionImplies"] and self._in_fix_version(node):
            return rules["fixVersionImplies"]
        return rules["default"]

    def _in_fix_version(self, node):
        if node.system != "jira" or node.access != "ok":
            return False
        versions = ((node.payload or {}).get("fields") or {}).get("fixVersions") or []
        names = {version.get("name") for version in versions
                 if isinstance(version, dict)}
        return self.config.name in names or self.config.release_id in names

    # --- cache ------------------------------------------------------------

    def _cache_payloads(self, walk):
        """Raw payloads to disk, never to stdout."""
        for item_id, node in walk.nodes.items():
            if node.payload is None:
                continue
            self.cache.put(node.system, item_id, node.payload)


def _text(value):
    """Whatever a field holds, as something scannable.

    Jira Cloud returns a description as an Atlassian Document Format tree;
    the same site's REST v2 returns a string. Rather than modelling ADF, every
    `"text"` leaf is pulled out in document order and joined with newlines —
    which is all `edi.depend` needs, because it reads clauses and references
    and understands no formatting. A node shape this does not recognize
    contributes nothing rather than its `repr`.
    """
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    out = []

    def walk(node):
        if isinstance(node, str):
            out.append(node)
        elif isinstance(node, dict):
            if isinstance(node.get("text"), str):
                out.append(node["text"])
            for child in node.get("content") or []:
                walk(child)
            # A hard break or a list item is a clause boundary, and the
            # scanner splits on newlines, so the structure has to survive.
            if node.get("type") in ("paragraph", "listItem", "heading",
                                    "hardBreak"):
                out.append("\n")
        elif isinstance(node, list):
            for child in node:
                walk(child)

    walk(value)
    return "".join(out)


def _display_name(person):
    if not isinstance(person, dict):
        return None
    return person.get("displayName") or person.get("name") or person.get("login")


def _github_type(payload):
    """GitHub's own issue type where the repository uses them, else the shape.

    `pull_request` is a type as far as classification is concerned: a release
    that wants PRs in their own work-type bucket should be able to say so
    without a second mechanism.
    """
    issue_type = payload.get("issueType") or payload.get("type")
    if isinstance(issue_type, dict):
        return issue_type.get("name")
    if isinstance(issue_type, str):
        return issue_type
    return "pull_request" if payload.get("pull_request") else None


def _label_names(labels):
    """GitHub labels arrive as objects or as bare strings, depending on the
    endpoint. Both end up as a list of names."""
    out = []
    for label in labels or []:
        if isinstance(label, dict) and label.get("name"):
            out.append(label["name"])
        elif isinstance(label, str):
            out.append(label)
    return out


def _version_names(versions):
    """Jira fix versions, as names."""
    return [version["name"] for version in versions or []
            if isinstance(version, dict) and version.get("name")]


def _milestone_due(milestone):
    """A GitHub milestone's due date as `YYYY-MM-DD`, or None.

    None means no date was set *or* no milestone was set. The two are the
    same thing for the question this feeds: nothing to compare a release
    milestone against.
    """
    if not isinstance(milestone, dict):
        return None
    raw = milestone.get("dueOn") or milestone.get("due_on")
    return str(raw)[:10] if raw else None


def _milestone_names(milestone):
    """A GitHub milestone, as a one-element list or an empty one."""
    if isinstance(milestone, dict) and milestone.get("title"):
        return [milestone["title"]]
    if isinstance(milestone, str) and milestone:
        return [milestone]
    return []


def _first_login(people):
    for person in people or []:
        if isinstance(person, dict) and person.get("login"):
            return person["login"]
    return None


def _number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def open_store(config, path=None):
    """The database for this release, created with restrictive permissions."""
    from .store import Store

    return Store(path or paths.database(config.release_id, create=True))


def open_cache(config, root=None):
    """The raw-payload cache for this release. Disposable, and never printed."""
    return _cache.Cache(
        config.release_id,
        root=root or paths.cache_dir(config.release_id, create=True),
    )
