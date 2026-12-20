"""The walk: from seed queries to the whole observable release graph.

One breadth-first walk over both systems. Crossing from a Jira epic to its
GitHub upstream and back down into GitHub sub-issues is an ordinary step, not a
special case, because an item's identity (`edi.model.item_id`) already spans
both systems and the frontier does not care which one a node came from.

Three things this is careful about.

**It stops, and says why.** Depth, breadth and total-node ceilings all come
from configuration — there is no hardcoded 1 and no hardcoded 3 — and hitting
any of them records a `collection_gap` naming the ceiling and the node. A walk
that quietly truncates produces a report that is wrong in the one direction
nobody checks.

**A cycle is finite and a diamond is not a duplicate.** Nodes are visited and
expanded exactly once, keyed by id. Edges are not deduplicated by endpoint: an
item reachable from three parents keeps all three edges, because discarding two
of them would reassign shared work to whichever epic was expanded first.

**Unreadable is not empty.** Every failed read becomes a gap with its reason,
and the node is still recorded carrying its access state. Nothing in here turns
a 403 into "no children".
"""

from __future__ import annotations

from . import model, relate

#: The Jira fields the walk needs. Requested explicitly so responses stay small
#: and so a site with hundreds of custom fields does not pour them into cache.
JIRA_FIELDS = (
    "summary", "status", "issuetype", "parent", "assignee", "priority",
    "fixVersions", "labels", "created", "updated", "resolutiondate",
    "issuelinks", "subtasks",
    # Read for one reason: `edi.depend` scans it for a blocking clause. It is
    # not stored, not hashed by `evidence._content_digest`, and not shown —
    # only the clause a dependency was read out of reaches the report. A
    # description is untrusted text that gets matched against two regexes.
    "description",
)


def jira_fields(config):
    """The field list for one release, including its configured custom fields.

    A site's estimate field and its "blocked reason" field are both custom
    ids that differ per Jira instance, so they come from `jira.fields` in the
    config rather than from a constant here.
    """
    extra = [value for value in sorted(set(config.jira_fields.values()))
             if value and value not in JIRA_FIELDS]
    return list(JIRA_FIELDS) + extra


class Node:
    """One observed work item, plus how well we could see it."""

    __slots__ = ("item_id", "system", "key", "repo", "depth", "access",
                 "payload", "roots", "kind", "expanded")

    def __init__(self, item_id, system, key, repo=None, depth=0, access="ok",
                 payload=None, kind="unknown"):
        self.item_id = item_id
        self.system = system
        self.key = key
        self.repo = repo
        self.depth = depth
        self.access = access
        self.payload = payload
        self.kind = kind
        self.expanded = False
        #: Every seed this node was reached from. A list, because an item that
        #: serves two release seeds belongs to both and the membership table
        #: has to be able to say so.
        self.roots = []

    def as_dict(self):
        return {
            "itemId": self.item_id,
            "system": self.system,
            "key": str(self.key),
            "repo": self.repo,
            "depth": self.depth,
            "access": self.access,
            "kind": self.kind,
            "roots": sorted(set(self.roots)),
        }


class Walk:
    """The result of one traversal: nodes, edges, gaps and what it cost."""

    def __init__(self):
        self.nodes = {}
        self.edges = relate.RelationshipSet()
        self.gaps = []
        self.requests = {"jira": 0, "github": 0}
        self.truncated = False

    def gap(self, subject, reason, detail=None, seed=None):
        if reason not in model.GAP_REASONS:
            raise ValueError(f"unknown gap reason {reason!r}")
        self.gaps.append({"subject": subject, "reason": reason,
                          "detail": detail, "seed": seed})
        if reason in ("depth-ceiling", "breadth-ceiling", "node-ceiling"):
            self.truncated = True

    def gaps_by_reason(self):
        counts = {}
        for entry in self.gaps:
            counts[entry["reason"]] = counts.get(entry["reason"], 0) + 1
        return counts

    def unreachable(self):
        return [node for node in self.nodes.values() if node.access != "ok"]

    @property
    def completeness(self):
        """`complete` only when nothing at all was missed.

        A ceiling counts as a gap. Without that, a truncated walk and a small
        release are indistinguishable in the report.
        """
        if not self.nodes:
            return "failed"
        return "complete" if not self.gaps else "partial"


class Traverser:
    """Breadth-first over both systems, bounded by the release's config."""

    def __init__(self, config, jira=None, github=None):
        self.config = config
        self.jira = jira
        self.github = github
        self.policy = config.traversal
        self.fields = jira_fields(config)

    # --- entry point ------------------------------------------------------

    def run(self, seeds=None):
        walk = Walk()
        # Configured mappings are edges before the walk starts, so a seed epic
        # can cross to its upstream on the first expansion.
        relate.from_config_mappings(self.config, walk.edges)

        frontier = []
        for seed in (seeds if seeds is not None else self.config.seeds):
            frontier.extend(self._expand_seed(seed, walk))

        self._walk(frontier, walk)
        return walk

    # --- seeds ------------------------------------------------------------

    def _expand_seed(self, seed, walk):
        """Run one seed's JQL and turn each hit into a depth-0 node."""
        seed_id = seed.get("id")
        if self.jira is None or not self.jira.configured:
            walk.gap(f"seed:{seed_id}", "not-configured",
                     "no Jira client is configured", seed_id)
            return []

        result = self.jira.search(seed["jql"], fields=self.fields)
        walk.requests["jira"] = self.jira.requests_used
        if not result.ok:
            walk.gap(f"seed:{seed_id}", _jira_gap_reason(result),
                     result.detail, seed_id)
            return []
        if result.truncated:
            walk.gap(f"seed:{seed_id}", "breadth-ceiling",
                     result.detail or "the search did not return every result",
                     seed_id)

        queued = []
        for issue in result.data or []:
            node = self._record_jira(issue, 0, walk)
            if node is None:
                continue
            node.roots.append(seed_id)
            if not node.expanded:
                node.expanded = True
                queued.append(node)
        return queued

    # --- the walk ---------------------------------------------------------

    def _walk(self, frontier, walk):
        max_depth = self.policy["maxDepth"]

        while frontier:
            node = frontier.pop(0)

            if node.depth >= max_depth:
                # Only a gap if there might have been something below it.
                if self._may_have_children(node):
                    walk.gap(node.item_id, "depth-ceiling",
                             f"stopped at depth {node.depth} of {max_depth}")
                continue

            if node.access != "ok":
                continue

            for child in self._children_of(node, walk):
                child.roots.extend(node.roots)
                if not child.expanded:
                    child.expanded = True
                    frontier.append(child)

    def _may_have_children(self, node):
        if node.access != "ok":
            return False
        if node.system == "jira":
            return node.kind != "sub-task"
        return node.kind != "pull_request"

    def _children_of(self, node, walk):
        if node.system == "jira":
            return self._jira_children(node, walk)
        return self._github_children(node, walk)

    def _at_node_ceiling(self, walk, subject):
        if len(walk.nodes) < self.policy["maxNodes"]:
            return False
        walk.gap(subject, "node-ceiling",
                 f"the walk reached its ceiling of {self.policy['maxNodes']} nodes")
        return True

    # --- Jira -------------------------------------------------------------

    def _jira_children(self, node, walk):
        queued = []
        issue = node.payload or {}

        relate.from_jira_issue(issue, walk.edges)
        relate.upstream_from_description(issue, walk.edges)

        if self.policy["followJiraRemoteLinks"]:
            self._jira_remote_links(node, walk)

        if self.policy["followJiraChildren"]:
            queued.extend(self._jira_descendants(node, walk))

        queued.extend(self._cross_to_github(node, walk))
        return queued

    def _jira_remote_links(self, node, walk):
        result = self.jira.remote_links(node.key)
        walk.requests["jira"] = self.jira.requests_used
        if not result.ok:
            walk.gap(f"{node.item_id} remote links", _jira_gap_reason(result),
                     result.detail)
            return
        relate.upstream_from_remote_links(node.key, result.data or [], walk.edges)

    def _jira_descendants(self, node, walk):
        """Children by parent link, read with one JQL rather than N reads."""
        result = self.jira.search(
            f'parent = "{node.key}" ORDER BY key',
            fields=self.fields,
        )
        walk.requests["jira"] = self.jira.requests_used
        if not result.ok:
            walk.gap(node.item_id, _jira_gap_reason(result),
                     f"children of {node.key}: {result.detail}")
            return []

        children = list(result.data or [])
        limit = self.policy["maxChildrenPerNode"]
        if len(children) > limit:
            walk.gap(node.item_id, "breadth-ceiling",
                     f"{len(children)} children, reading the first {limit}")
            children = children[:limit]

        queued = []
        for child in children:
            child_node = self._record_jira(child, node.depth + 1, walk)
            if child_node is None:
                continue
            # The edge is recorded whether or not the child is new, so a child
            # shared by two epics keeps both parents.
            walk.edges.record(node.item_id, child_node.item_id, "parent",
                              "jira-parent", "parent field")
            queued.append(child_node)
        return queued

    def _record_jira(self, issue, depth, walk):
        key = issue.get("key")
        if not key:
            walk.gap("jira:<unkeyed>", "unparseable", "a search hit had no key")
            return None
        item = model.item_id("jira", key)
        existing = walk.nodes.get(item)
        if existing is not None:
            existing.depth = min(existing.depth, depth)
            if existing.payload is None and issue.get("fields"):
                existing.payload = issue
            return existing
        if self._at_node_ceiling(walk, item):
            return None
        node = Node(item, "jira", key, depth=depth, payload=issue,
                    kind=_jira_kind(issue))
        walk.nodes[item] = node
        return node

    # --- crossing to GitHub -----------------------------------------------

    def _cross_to_github(self, node, walk):
        """Follow every explicit upstream mapping out of this Jira issue.

        Only `upstream_mapping` edges are followed. A `cross_reference` is
        recorded and reported but never traversed: walking into every
        repository anyone ever mentioned on an issue is how a collection
        becomes an unbounded crawl, and an incidental mention is not a claim
        that the work lives there.
        """
        queued = []
        for edge in walk.edges.out_of(node.item_id, "upstream_mapping"):
            target = _split_github_id(edge.target)
            if target is None:
                continue
            repo, number = target
            child = self._record_github(repo, number, node.depth + 1, walk)
            if child is not None:
                queued.append(child)
        return queued

    # --- GitHub -----------------------------------------------------------

    def _record_github(self, repo, number, depth, walk):
        item = model.item_id("github", number, repo=repo)
        existing = walk.nodes.get(item)
        if existing is not None:
            existing.depth = min(existing.depth, depth)
            return existing
        if self.github is None:
            walk.gap(item, "not-configured", "no GitHub source is configured")
            return None
        if self._at_node_ceiling(walk, item):
            return None

        payload, access = self.github.issue(repo, number)
        walk.requests["github"] = self.github.requests_used
        self._absorb_source_gaps(walk)

        node = Node(item, "github", number, repo=repo, depth=depth,
                    access=access,
                    payload=payload if access == "ok" else None,
                    kind=_github_kind(payload) if access == "ok" else "unknown")
        walk.nodes[item] = node
        return node

    def _github_children(self, node, walk):
        queued = []

        if self.policy["followGithubSubIssues"]:
            children, access = self.github.sub_issues(node.repo, node.key)
            walk.requests["github"] = self.github.requests_used
            self._absorb_source_gaps(walk)
            if access == "ok":
                limit = self.policy["maxChildrenPerNode"]
                if len(children) > limit:
                    walk.gap(node.item_id, "breadth-ceiling",
                             f"{len(children)} sub-issues, reading the first {limit}")
                    children = children[:limit]
                relate.from_github_sub_issues(node.repo, node.key, children,
                                              walk.edges)
                for child in children:
                    if child.get("number") is None:
                        continue
                    child_repo = relate.repo_of(child) or node.repo
                    child_node = self._record_github(child_repo, child["number"],
                                                     node.depth + 1, walk)
                    if child_node is not None:
                        queued.append(child_node)

        if self.policy["followGithubTimeline"]:
            events, access = self.github.timeline(node.repo, node.key)
            walk.requests["github"] = self.github.requests_used
            self._absorb_source_gaps(walk)
            if access == "ok":
                # Recorded, never traversed — see `_cross_to_github`.
                relate.from_github_timeline(node.repo, node.key, events, walk.edges)

        return queued

    def _absorb_source_gaps(self, walk):
        """Move the GitHub adapter's gap list onto the walk, once each."""
        while self.github.gaps:
            entry = self.github.gaps.pop(0)
            walk.gap(entry["subject"], entry["reason"], entry["detail"])


# --- helpers --------------------------------------------------------------


def _jira_gap_reason(result):
    if result.access == "forbidden":
        return "forbidden"
    if result.access == "missing":
        return "missing"
    if result.detail and "429" in str(result.detail):
        return "rate-limited"
    return "transport-error"


_JIRA_KINDS = {
    "outcome": "outcome",
    "feature": "feature",
    "epic": "epic",
    "story": "story",
    "task": "task",
    "sub-task": "sub-task",
    "subtask": "sub-task",
    "bug": "task",
    "spike": "task",
}


def _jira_kind(issue):
    name = ((issue.get("fields") or {}).get("issuetype") or {}).get("name") or ""
    return _JIRA_KINDS.get(name.strip().lower(), "unknown")


def _github_kind(payload):
    if isinstance(payload, dict) and payload.get("pull_request"):
        return "pull_request"
    return "issue"


def _split_github_id(item_id):
    """`gh:org/repo#12` -> `("org/repo", "12")`."""
    if not item_id.startswith("gh:"):
        return None
    repo, _, number = item_id[3:].rpartition("#")
    if not repo or not number:
        return None
    return repo, number
