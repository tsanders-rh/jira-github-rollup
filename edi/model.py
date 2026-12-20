"""The vocabulary: the closed sets of values the rest of the package uses.

Every set here includes a value for "we do not know", and that is the point.
A schema that cannot express ignorance forces the collector to guess, and a
guess that reaches a table cell is indistinguishable from a fact.
"""

from __future__ import annotations

import re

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

# --- dependencies ---------------------------------------------------------

#: Which way the dependency runs, from the source item's point of view.
#: `blocked_by` is the one management acts on; `blocks` is kept because the
#: same declared link read from the other end is the same fact, and dropping
#: it would make the direction depend on which item the walk reached first.
DEPENDENCY_DIRECTIONS = ("blocked_by", "blocks")

#: Where a dependency came from, best first. The three sources are genuinely
#: different claims and the ladder is the reason this is a vocabulary:
#:
#: - `jira-issue-link` — someone chose a link type in Jira. The relationship
#:   and the target are both declared.
#: - `github-body-reference` — a GitHub reference (`org/repo#12`, `#12`) next
#:   to blocking words in a body. The target is unambiguous, because it is
#:   GitHub's own reference syntax; the relationship is prose.
#: - `jira-text` — an issue key next to blocking words in a description or a
#:   configured field. Neither the relationship nor the target is declared.
DEPENDENCY_PROVENANCE = (
    "jira-issue-link",
    "github-body-reference",
    "jira-text",
)

#: The only provenance in which a human chose the relationship itself. The
#: report says *declared blocked* for these and *mentioned as blocked* for the
#: rest, and the acceptance criterion is that the two never read alike.
DECLARED_DEPENDENCY_PROVENANCE = ("jira-issue-link",)

#: Confidence follows provenance and nothing else. Derived rather than stored,
#: so there is exactly one copy of this judgement and a row written last month
#: cannot carry a value this build would no longer assign.
_DEPENDENCY_CONFIDENCE = {
    "jira-issue-link": "high",
    "github-body-reference": "medium",
    "jira-text": "low",
}

#: The same three as `RELATIONSHIP_STATES`, and they answer the same question:
#: did this run see the edge. Whether the edge's *target* resolved to an item
#: is a different question, answered by `dependency.target_id` being null, and
#: the two are kept apart — a dependency on something outside the collected
#: scope was observed perfectly well.
DEPENDENCY_STATES = ("present", "absent", "unobservable")


def dependency_confidence(provenance):
    """How much a dependency's provenance supports it.

    Raises on an unknown provenance rather than defaulting. A source this
    build does not recognize has no confidence to assign, and guessing `low`
    would put an unreviewed extraction into the report at a stated confidence.
    """
    try:
        return _DEPENDENCY_CONFIDENCE[provenance]
    except KeyError:
        raise ValueError(f"unknown dependency provenance {provenance!r}")


def dependency_declared(provenance):
    """Whether a human chose the relationship, not merely wrote near it."""
    return provenance in DECLARED_DEPENDENCY_PROVENANCE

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

#: What a finding asks of the person reading it. Two values, because the
#: question a director has about a focus list is which entries need them and
#: which are already somebody's work: a `decision` is a choice nobody else can
#: make, a `task` is work a team already owns. A rule declares which it is —
#: the distinction is never guessed from the wording of a title.
ATTENTION = ("decision", "task")

#: What a rule that does not declare one is taken to mean. The quieter of the
#: two on purpose: a focus list where everything demands the director's
#: attention is a list that gets skimmed, and the rules shipped with this
#: package all state theirs.
DEFAULT_ATTENTION = "task"

#: Typed, not a signed delta, and ordered the way a reader wants them: scope
#: first, then what we can still see, then what moved, then wording.
#:
#: Three distinctions are the reason this is a vocabulary rather than a count.
#: Scope leaving a release is `removed` and is never completion. An item we
#: stopped being able to read is `access-lost` and is never `removed`. An item
#: that came back is `reopened` and is not merely another `status-changed`,
#: because the two call for different conversations.
#:
#: What kind of scope moved is not encoded here: a change carries the item's
#: role and commitment, so "a committed item was removed" is a query over two
#: fields rather than a combinatorial list of kinds.
CHANGE_KINDS = (
    "added",
    "removed",
    "access-lost",
    "access-restored",
    "reopened",
    "status-changed",
    "parent-changed",
    "fix-version-changed",
    "reassigned",
    "reprioritized",
    "content-changed",
)


#: What a comparison can say about its own baseline. `no-baseline` and
#: `unavailable` are kept apart: the first means the history does not reach
#: back at all, the second that it does but not as far as the request. Only
#: one of them is a reason to collect more often.
BASELINE_AVAILABLE = "available"
BASELINE_UNAVAILABLE = "unavailable"
NO_BASELINE = "no-baseline"
BASELINE_STATES = (BASELINE_AVAILABLE, BASELINE_UNAVAILABLE, NO_BASELINE)

#: Baselines a comparison can be asked for by name. Beside these, a spec may
#: be `<n>-days` (a rolling window), a `YYYY-MM-DD` date (the last run on or
#: before that day) or a run id (that exact run).
BASELINE_NAMES = ("previous", "yesterday", "first")

_DAYS_RE = re.compile(r"^(\d+)-days?$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_RUN_RE = re.compile(r"^run-[A-Za-z0-9._:-]+$")


def baseline_kind(spec):
    """Classify a baseline spec, or return `None` if it is not one.

    One grammar, used by the configuration validator and by the comparison, so
    a spec that validates is a spec that resolves.
    """
    if not isinstance(spec, str):
        return None
    text = spec.strip()
    if text in BASELINE_NAMES:
        return text
    if _DAYS_RE.match(text):
        return "days"
    if _DATE_RE.match(text):
        return "date"
    if _RUN_RE.match(text):
        return "run"
    return None


def baseline_days(spec):
    """The `n` in `<n>-days`, or None."""
    match = _DAYS_RE.match(spec.strip()) if isinstance(spec, str) else None
    return int(match.group(1)) if match else None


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
