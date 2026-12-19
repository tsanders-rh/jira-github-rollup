"""Engineering Delivery Intelligence.

A read-only collector and reporter for release delivery state across Jira and
GitHub. Separate from the `jira-github-rollup` skill in `.claude/skills/`, which
it does not modify and does not depend on for anything except the already-tested
read-only `gh` wrapper.

Two properties are structural rather than conventional, and both are tested:

- **Nothing here writes to Jira or GitHub.** The Jira client exposes no mutating
  verb; the GitHub adapter refuses any subcommand outside a read allow-list
  before `gh` is invoked. This is application behaviour. It is a different
  guarantee from credential permission, and it does not depend on one.
- **Unobservable is not absent.** A read that failed, a branch that was refused
  and a ceiling that was hit are recorded as gaps. They never become zero, never
  become "removed", and never resolve a finding.
"""

from __future__ import annotations

__version__ = "0.1.0"
