"""Errors that are meant to be read by a person, not by a stack trace reader."""

from __future__ import annotations


class EdiError(Exception):
    """Base for everything this package raises deliberately."""


class Problem:
    """One validation failure, with the JSON path that reached it.

    Lives here rather than in `config` because the rule catalog reports the
    same way, and a reader fixing a file should not be able to tell which
    validator produced which line.
    """

    __slots__ = ("path", "message", "hint")

    def __init__(self, path, message, hint=None):
        self.path = path
        self.message = message
        self.hint = hint

    def __repr__(self):  # pragma: no cover - debugging aid
        return f"Problem({self.path!r}, {self.message!r})"


class ConfigError(EdiError):
    """A release configuration is unusable.

    Carries the failures as structured items so the CLI can print all of them
    at once. Fixing configuration one error per run is its own small misery.
    """

    def __init__(self, problems):
        self.problems = list(problems)
        super().__init__(self.render())

    def render(self) -> str:
        lines = [
            "the release configuration is not valid "
            f"({len(self.problems)} problem{'' if len(self.problems) == 1 else 's'}):"
        ]
        for problem in self.problems:
            lines.append(f"  {problem.path}: {problem.message}")
            if problem.hint:
                lines.append(f"    hint: {problem.hint}")
        return "\n".join(lines)


class WriteAttemptError(EdiError):
    """Something tried to reach a mutating API.

    This is a programming error, not a runtime condition. It exists so that the
    read-only guarantee fails loudly at the call site rather than depending on
    the credential to refuse.
    """


class TransportError(EdiError):
    """A source could not be reached at all, as distinct from refusing a read."""
