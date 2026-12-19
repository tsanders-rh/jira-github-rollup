"""The vocabulary: the closed sets of values the rest of the package uses.

Every set here includes a value for "we do not know", and that is the point.
A schema that cannot express ignorance forces the collector to guess, and a
guess that reaches a table cell is indistinguishable from a fact.
"""

from __future__ import annotations

# --- systems and items ----------------------------------------------------

SYSTEMS = ("jira", "github")

KINDS = (
    "outcome",
    "feature",
    "epic",
    "story",
    "task",
    "sub-task",
    "issue",
    "pull_request",
    "unknown",
)

#: How an item's implementation work is actually tracked, as observed.
#:
#: Six values because the release this was built against uses at least three of
#: them at once: ten epics track execution in Jira, one tracks it upstream in
#: GitHub with its Jira children untouched, and one shows movement in neither.
#: A collector that assumes a single model is confidently wrong about most of
#: the release, which is the failure this whole design exists to avoid.
TRACKING_MODELS = (
    "jira-native",
    "github-native",
    "hybrid",
    "unknown",
    "inaccessible",
    "not-established",
)

#: Normalized status buckets. `unknown` is used when access failed and is never
#: mapped to `todo` — an item we could not read is not an item that has not
#: started.
STATUS_CATEGORIES = ("todo", "in_progress", "done", "not_planned", "unknown")

#: How well one read went. `not-configured` is separate from `error` because
#: it is a scope decision rather than a failure: the item is real, we chose not
#: to reach for it, and the report should say that rather than imply a fault.
ACCESS = ("ok", "forbidden", "missing", "error", "not-configured")

# --- release scope --------------------------------------------------------

COMMITMENTS = ("committed", "stretch", "deferred", "out-of-scope", "unknown")

#: Why an item is in a release's scope. Recorded rather than assumed, because
#: membership derived from parentage and membership declared by a fix version
#: are different claims with different reliability.
MEMBERSHIP_PROVENANCE = (
    "fixversion",
    "parent-of-member",
    "config",
    "jira-field",
    "label",
    "seed-query",
)

#: What part an item plays. `direct` is committed release scope; the rest are
#: contributing work that must not be silently folded into the headline total.
MEMBERSHIP_ROLES = ("direct", "contributing", "shared", "dependency")

MILESTONE_KINDS = ("working-target", "committed")

MILESTONE_SOURCES = ("config", "jira-fixversion", "github-milestone", "unknown")

# --- relationships --------------------------------------------------------

RELATIONSHIP_KINDS = (
    "parent",
    "sub_issue",
    "task_list",
    "blocks",
    "blocked_by",
    "relates",
    "upstream_mapping",
    "cross_reference",
    "closes",
)

#: Ordered best-first, mirroring `jgr.refs.SOURCE_RANK`. The first four are
#: human-created assertions; the rest are incidental mentions.
RELATIONSHIP_PROVENANCE = (
    "config-mapping",
    "jira-parent",
    "jira-issue-link",
    "description-upstream-section",
    "labelled-web-link",
    "github-sub-issue",
    "github-task-list",
    "github-closing-reference",
    "github-timeline",
    "incidental-description",
    "incidental-comment",
)

#: Provenances that count as a human having asserted the edge. Hard constraint
#: 3 forbids an inferred upstream mapping, and `relate.py` enforces it against
#: this tuple rather than against a comment.
EXPLICIT_PROVENANCE = (
    "config-mapping",
    "jira-parent",
    "jira-issue-link",
    "description-upstream-section",
    "labelled-web-link",
    "github-sub-issue",
    "github-task-list",
    "github-closing-reference",
)

#: Three states, not two. `absent` means we looked and it was gone; the edge was
#: removed. `unobservable` means we could not look. Collapsing them would make
#: every refused read indistinguishable from a descoping.
RELATIONSHIP_STATES = ("present", "absent", "unobservable")

# --- collection -----------------------------------------------------------

RUN_COMPLETENESS = ("complete", "partial", "failed")

RUN_TRIGGERS = ("manual", "scheduled")

#: Why something was not collected. Each is recoverable information for the
#: reader: a ceiling is a configuration choice, a 403 is an access problem, and
#: a 429 is a scheduling problem. Reporting them as one "error" loses that.
GAP_REASONS = (
    "forbidden",
    "missing",
    "rate-limited",
    "depth-ceiling",
    "breadth-ceiling",
    "node-ceiling",
    "transport-error",
    "not-configured",
    "unparseable",
)

# --- findings -------------------------------------------------------------

#: Five categories, never summed. A data-quality finding and a confirmed risk
#: are different kinds of claim, and a count that mixes them tells the reader
#: nothing they can act on.
FINDING_CATEGORIES = (
    "confirmed-risk",
    "potential-risk",
    "blocker",
    "planning-gap",
    "data-quality",
)

SEVERITIES = ("critical", "high", "medium", "low", "info")

CONFIDENCE = ("high", "medium", "low")

#: `unobservable` is the load-bearing one: a finding whose subject could not be
#: re-read this run is parked there, never resolved. Treating silence as
#: resolution would make a collection failure look like progress.
FINDING_STATES = ("open", "acknowledged", "resolved", "reopened", "unobservable")

#: Typed, not a signed delta. Scope leaving a release is not completion, and a
#: tracking-system migration is not work disappearing.
CHANGE_KINDS = (
    "committed-added",
    "committed-removed",
    "stretch-added",
    "stretch-removed",
    "decomposition",
    "tracking-migration",
    "ownership",
    "priority",
    "release-target",
    "acceptance-criteria",
    "status",
    "other",
)


def item_id(system: str, key: str, repo: str = None) -> str:
    """Stable cross-system identity for a work item.

    `jira:RHOAIENG-1234` or `gh:example-org/alpha#12`. One namespace so a
    relationship table can hold an edge whose ends live in different systems
    without a discriminator column per end.
    """
    if system == "jira":
        return f"jira:{key}"
    if system == "github":
        if not repo:
            raise ValueError("a GitHub item id needs a repository")
        return f"gh:{repo}#{key}"
    raise ValueError(f"unknown system {system!r}")


#: Jira's own three-bucket categorization. Site workflows rename statuses
#: freely but the category key is stable, so this is the one mapping that does
#: not need configuring.
_JIRA_CATEGORY = {
    "new": "todo",
    "indeterminate": "in_progress",
    "done": "done",
    "undefined": "unknown",
}


def jira_status_category(category_key, status_name=None, overrides=None) -> str:
    """Bucket a Jira status from its category key, with a config override.

    The raw status name is always stored alongside the bucket; this is only for
    aggregation. An unrecognized category returns `unknown` rather than `todo`,
    because a workflow this code has not seen is not evidence that nothing has
    happened.

    `overrides` maps a raw status name to a bucket, for the site that resolves
    "Won't Do" into the `done` category but does not mean it was delivered.
    """
    if overrides and status_name and status_name in overrides:
        return overrides[status_name]
    if not category_key:
        return "unknown"
    return _JIRA_CATEGORY.get(str(category_key).strip().lower(), "unknown")


def github_status_category(state, state_reason=None) -> str:
    """Bucket a GitHub issue state.

    `not_planned` is kept distinct from `done`: an issue closed as not planned
    is scope that went away, and counting it as delivered would overstate
    progress in exactly the direction nobody checks.
    """
    if not state:
        return "unknown"
    value = str(state).strip().lower()
    if value == "open":
        return "todo"
    if value == "closed":
        if state_reason and str(state_reason).strip().lower() == "not_planned":
            return "not_planned"
        return "done"
    return "unknown"
