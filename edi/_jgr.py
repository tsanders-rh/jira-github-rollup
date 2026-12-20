"""Make the skill's `jgr` package importable from `edi`.

The skill lives at `.claude/skills/jira-github-rollup/scripts/jgr/` because
that is where Claude Code expects it, not because it is a good import path.
This module is the one place that knows that, so the rest of `edi` can write
`from ._jgr import ghclient` and nothing else has to care.

Reuse runs strictly one way: `edi` imports `jgr`, never the reverse. The skill
keeps working with no `edi` installed, which is what "do not rewrite the
existing skill" means in practice.
"""

from __future__ import annotations

import os
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS_DIR = os.path.join(
    REPO_ROOT, ".claude", "skills", "jira-github-rollup", "scripts"
)

if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

from jgr import cache, ghclient, metrics, refs, util  # noqa: E402,F401
