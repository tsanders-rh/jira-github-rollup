"""What a finding is, and what it must carry to be one.

The detection itself is not here. It used to be: seven hand-written detectors
that each decided their own category, severity and wording. They now live in
`edi/rules/predicates.py`, named by declarative rules, for one reason — a
detector that is only reachable by editing Python is a detector nobody can
scope, retune or switch off for their own release, and a rule that silently
never fires is worse than no rule at all. This module is left holding the
shape every finding has to fit, which is the part that must not vary by who
detected it.

Three properties enforced here rather than trusted to the detector:

- **A conclusion names the observation it rests on.** No provenance, no
  finding; the constructor raises. This is what made it safe to drop the old
  blanket refusal of risk categories.
- **A finding carries what to do about it.** Something with no action is an
  observation, and observations belong in the progress section.
- **An identity that survives rewording.** `finding_id` is the rule, the
  subject and the variant. Editing a sentence must not open a second finding
  or close the first.
"""

from __future__ import annotations

from .. import model
from .._jgr import util as _util


class Finding:
    """One finding. Every field below is required for it to be actionable."""

    __slots__ = ("category", "severity", "confidence", "subject_id", "subject",
                 "subject_url", "title", "detail", "provenance", "action",
                 "owner", "state", "rule_id", "rule_version", "variant")

    def __init__(self, category, severity, confidence, title, detail,
                 provenance, action, owner=None, subject_id=None, subject=None,
                 subject_url=None, state="open", rule_id=None,
                 rule_version=None, variant=None):
        for value, allowed, label in (
            (category, model.FINDING_CATEGORIES, "finding category"),
            (severity, model.SEVERITIES, "severity"),
            (confidence, model.CONFIDENCE, "confidence"),
            (state, model.FINDING_STATES, "finding state"),
        ):
            if value not in allowed:
                raise ValueError(f"{value!r} is not a permitted {label}")
        # The guard that used to sit here refused every risk category outright,
        # because Phase 0 made no risk assertions. Rules make them now, so what
        # is enforced instead is the condition that made the refusal safe: a
        # finding states the observation it rests on and what to do about it.
        # A conclusion with neither is an opinion, whatever its category.
        if not (provenance and str(provenance).strip()):
            raise ValueError(
                f"the finding {title!r} carries no provenance. Every "
                "conclusion names the observation it rests on.")
        if not (action and str(action).strip()):
            raise ValueError(
                f"the finding {title!r} recommends no action. An observation "
                "with nothing to do about it belongs in the progress section.")
        self.category = category
        self.severity = severity
        self.confidence = confidence
        self.title = title
        self.detail = detail
        self.provenance = provenance
        self.action = action
        self.owner = owner
        self.subject_id = subject_id
        self.subject = subject
        self.subject_url = subject_url
        self.state = state
        self.rule_id = rule_id
        self.rule_version = rule_version
        self.variant = variant

    @property
    def finding_id(self):
        """Identity across runs: the rule, the subject and the variant.

        The wording stays out of it — rephrasing a finding must not open a
        second one, and a count that climbs because somebody edited a sentence
        is worse than no count. `variant` is in it because one rule can report
        several distinct things with no subject between them: three refused
        reads and two rate-limited ones are two findings, not one that keeps
        overwriting itself.

        A finding no rule produced falls back to its category and title, so
        the hand-written detectors and the rule engine cannot collide.
        """
        if self.rule_id:
            return _util.sha256([self.rule_id, self.subject_id or "",
                                 self.variant or ""])
        return _util.sha256([self.category, self.subject_id or "", self.title])

    def as_dict(self):
        return {
            "findingId": self.finding_id,
            "ruleId": self.rule_id,
            "ruleVersion": self.rule_version,
            "variant": self.variant,
            "category": self.category,
            "severity": self.severity,
            "confidence": self.confidence,
            "subjectId": self.subject_id,
            "subject": self.subject,
            "subjectUrl": self.subject_url,
            "title": self.title,
            "detail": self.detail,
            "provenance": self.provenance,
            "action": self.action,
            "owner": self.owner or UNASSIGNED,
            "state": self.state,
        }


#: What an unowned action says. Not a name this code invented, and not blank.
UNASSIGNED = "unassigned — set ownership.releaseOwner"

#: Most severe first. `model.SEVERITIES` is declared in that order, so sorting
#: by the index is the ordering and there is no second list to keep in step.
SEVERITY_ORDER = {name: index for index, name in enumerate(model.SEVERITIES)}


def by_category(found):
    """Grouped, never summed. Each category is a different kind of claim.

    Every category appears, including the empty ones. A reader needs to see
    that no blocker was detected; an absent key reads the same as a section
    nobody implemented.
    """
    grouped = {name: [] for name in model.FINDING_CATEGORIES}
    for finding in found:
        grouped[finding.category].append(finding)
    return grouped
