"""What counts as a change to a work item.

The skill hashes issue content and reuses an assessment when the hash is
unchanged. That is right for the skill and wrong here: a release moves when a
PR merges, when CI goes red, when a relationship appears, and when a milestone
shifts — none of which touches the issue's own fields. Hashing only issue
content would leave a report stating yesterday's position while every piece of
evidence under it had changed.

So `evidence_hash` covers five components, and each is canonicalized
independently so the hash is stable against ordering and against the parts of
a payload nobody reads.
"""

from __future__ import annotations

from ._jgr import util as _util

#: The components, in the order they appear in the hashed structure. Named so
#: a report can say which one moved rather than only that something did.
COMPONENTS = ("content", "pulls", "checks", "relationships", "milestone")


def _content_digest(issue):
    """The fields whose change is a change to the item.

    Deliberately not the whole payload: `updated` ticks when someone adds a
    watcher, and a hash that moves on noise defeats incremental collection as
    thoroughly as one that never moves defeats correctness.
    """
    if not isinstance(issue, dict):
        return None
    fields = issue.get("fields")
    if isinstance(fields, dict):
        status = fields.get("status") or {}
        return {
            "summary": fields.get("summary"),
            "status": status.get("name"),
            "statusCategory": ((status.get("statusCategory") or {}).get("key")),
            "issuetype": (fields.get("issuetype") or {}).get("name"),
            "assignee": (fields.get("assignee") or {}).get("accountId"),
            "priority": (fields.get("priority") or {}).get("name"),
            "resolution": fields.get("resolutiondate"),
            "labels": sorted(fields.get("labels") or []),
            "fixVersions": sorted(
                version.get("name") for version in (fields.get("fixVersions") or [])
                if isinstance(version, dict) and version.get("name")
            ),
            "parent": (fields.get("parent") or {}).get("key"),
        }
    # GitHub
    return {
        "title": issue.get("title"),
        "state": issue.get("state"),
        "stateReason": issue.get("stateReason") or issue.get("state_reason"),
        "labels": sorted(_label_names(issue.get("labels"))),
        "assignees": sorted(_logins(issue.get("assignees"))),
        "milestone": _milestone_name(issue.get("milestone")),
        "closedAt": issue.get("closedAt") or issue.get("closed_at"),
    }


def _label_names(labels):
    out = []
    for label in labels or []:
        out.append(label.get("name") if isinstance(label, dict) else str(label))
    return [name for name in out if name]


def _logins(people):
    out = []
    for person in people or []:
        out.append(person.get("login") if isinstance(person, dict) else str(person))
    return [name for name in out if name]


def _milestone_name(milestone):
    if isinstance(milestone, dict):
        return milestone.get("title") or milestone.get("name")
    return milestone


def _pull_digest(pulls):
    """State and merge point only. A PR's description is not delivery."""
    digest = []
    for pull in pulls or []:
        if not isinstance(pull, dict):
            continue
        digest.append({
            "id": pull.get("url") or pull.get("number"),
            "state": pull.get("state"),
            "isDraft": pull.get("isDraft"),
            "mergedAt": pull.get("mergedAt") or pull.get("merged_at"),
            "closedAt": pull.get("closedAt") or pull.get("closed_at"),
        })
    return sorted(digest, key=_util.canonical)


def _check_digest(checks):
    digest = []
    for check in checks or []:
        if not isinstance(check, dict):
            continue
        digest.append({
            "name": check.get("name"),
            "workflow": check.get("workflow"),
            "bucket": check.get("bucket") or check.get("state"),
        })
    return sorted(digest, key=_util.canonical)


def _relationship_digest(relationships):
    """Identity and provenance, not detail text.

    An edge appearing or disappearing is a change. Someone rewording the
    heading it was found under is not.
    """
    digest = []
    for edge in relationships or []:
        if hasattr(edge, "key"):
            source, target, kind, provenance = edge.key
        elif isinstance(edge, dict):
            source = edge.get("source")
            target = edge.get("target")
            kind = edge.get("kind")
            provenance = edge.get("provenance")
        else:
            continue
        digest.append([source, target, kind, provenance])
    return sorted(digest)


def components(issue=None, pulls=(), checks=(), relationships=(), milestone=None):
    """The hashable structure, exposed so a test can name what moved."""
    return {
        "content": _content_digest(issue),
        "pulls": _pull_digest(pulls),
        "checks": _check_digest(checks),
        "relationships": _relationship_digest(relationships),
        "milestone": milestone,
    }


def evidence_hash(issue=None, pulls=(), checks=(), relationships=(),
                  milestone=None):
    """One hash over everything whose change makes the item worth re-reading."""
    return _util.sha256(components(issue, pulls, checks, relationships, milestone))


def content_hash(issue=None):
    """A hash over the item's own fields, and nothing about its surroundings.

    Kept apart from `evidence_hash` because the two answer different
    questions. "Is this worth re-reading" is yes when a child appears; "did
    this item change" is not, and a comparison that used the evidence hash
    would report a content change on every parent of every new child.
    """
    return _util.sha256(_content_digest(issue))


def stale(previous_hash, current_hash):
    """Whether an item must be re-read.

    No previous hash means stale. The asymmetry is deliberate: skipping an
    item we have never seen would make an empty database look like a stable
    release, and the cost of being wrong in this direction is one extra read.
    """
    if not previous_hash:
        return True
    return previous_hash != current_hash


def changed_components(before, after):
    """Which components differ between two `components()` structures.

    Reported rather than reduced to a boolean, because "the PR state moved"
    and "someone renamed the epic" lead to different paragraphs.
    """
    before = before or {}
    after = after or {}
    return [name for name in COMPONENTS
            if _util.canonical(before.get(name)) != _util.canonical(after.get(name))]
