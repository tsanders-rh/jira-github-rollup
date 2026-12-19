"""The report: one tally, four renderings, cross-checked against each other.

Nothing in here decides whether a release is at risk. Phase 0 reports what the
data establishes and what it does not, which means two finding categories —
`planning-gap` and `data-quality` — and a risk section that says plainly it was
not assessed rather than rendering empty and green.
"""

from .assemble import FORMATS, ReportError, build, render_all, write
from .render import cross_check

__all__ = ["build", "render_all", "write", "cross_check", "FORMATS",
           "ReportError"]
