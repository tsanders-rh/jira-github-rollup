"""The report: one tally, four renderings, cross-checked against each other.

Nothing in here decides whether a release is at risk. Phase 0 reports what the
data establishes and what it does not, which means two finding categories —
`planning-gap` and `data-quality` — and a risk section that says plainly it was
not assessed rather than rendering empty and green.

`briefing` is the same run in six short sections. It is a projection of the
report structure and never a second reading of the data, so the two cannot
disagree about a number.
"""

from . import briefing
from .assemble import FORMATS, ReportError, build, render_all, write
from .render import cross_check

__all__ = ["build", "render_all", "write", "cross_check", "briefing",
           "FORMATS", "ReportError"]
