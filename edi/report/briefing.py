"""The daily briefing: the same run, short enough to read standing up.

The briefing is a *projection* of the report, not a second look at the data.
Every number in it is read out of the structure `tally` produced; this module
performs no arithmetic, holds no threshold and asks no model anything. A
briefing is therefore complete and useful with no assessor configured, which
is the point — nothing in it waits on an inference.

Three rules hold it together:

- **Six sections, in one order, never merged.** What the data shows, what
  changed, what is at risk, what is blocked, where to look first, how much of
  this to believe. There is no composite score and no colour that stands for
  the release; collapsing six answers into one is the thing this whole design
  refuses.
- **The text is built once.** A section carries its lines as strings, and the
  four renderers lay those strings out without composing any of their own.
  That is what makes `cross_check` able to assert every line verbatim in every
  format rather than approximately.
- **Every summary claim names where it came from.** A claim carries a dotted
  path into the report, and `build` resolves that path as it writes the claim.
  A claim whose source has gone is a `ReportError` at build time rather than a
  sentence on a page that nothing backs.

**The word budget.** The summary stops when the next claim would take it over
`SUMMARY_WORDS`, and names what it dropped. It never truncates a sentence: a
claim is a whole statement with a number in it, and half of one is worse than
a pointer to the section that carries it.
"""

from __future__ import annotations

import csv
import html
import io
import json

from .. import model
from . import render as render_mod
from .assemble import ReportError, write_rendered
from .tally import STATUS_LABELS, STATUS_ORDER

#: `(key, heading)`, in the order they render. The order is fixed here and
#: asserted by `cross_check`: a reader who learns where the blockers are
#: should find them in the same place tomorrow.
SECTIONS = (
    ("progress", "What the data shows"),
    ("change", "What changed"),
    ("risk", "What is at risk"),
    ("blockers", "What is blocked"),
    ("focus", "Where to look first"),
    ("confidence", "How much of this to believe"),
)

#: The summary's budget, in words. A briefing nobody finishes is a report.
SUMMARY_WORDS = 120

#: How many individual changes and findings a section lists before the rest
#: become a count with a pointer to the full report.
CHANGE_LINES = 8
FINDING_LINES = 8

#: Format name -> (renderer, file extension). The same four the report has:
#: a briefing that existed only as prose could not be diffed or loaded.
FORMATS = {}


def build(report):
    """One briefing, derived from one already-assembled report."""
    # The summary first, so that a report missing a block a claim names fails
    # on the claim — with the path in the message — rather than on whichever
    # section happened to read that block first.
    summary = _summary(report)
    sections = [
        _progress(report),
        _change(report),
        _risk(report),
        _blockers(report),
        _focus(report),
        _confidence(report),
    ]
    return {
        "release": report["release"],
        "collection": report["collection"],
        "summary": summary,
        "sections": sections,
        "generatedAt": report["generatedAt"],
    }


# --- the summary ----------------------------------------------------------


def _summary(report):
    """Claims in priority order, cut at the budget rather than mid-sentence."""
    candidates = _claims(report)
    claims = []
    omitted = []
    words = 0
    for claim in candidates:
        length = len(claim["text"].split())
        if claims and words + length > SUMMARY_WORDS:
            # Everything after the first that does not fit, so the summary
            # reads in priority order rather than skipping to whatever
            # happened to be short.
            omitted = candidates[len(claims):]
            break
        claims.append(claim)
        words += length
    return {
        "budgetWords": SUMMARY_WORDS,
        "words": words,
        "claims": claims,
        "omitted": [{"key": claim["key"], "source": claim["source"]}
                    for claim in omitted],
        "note": _summary_note(len(claims), words, omitted),
    }


def _summary_note(listed, words, omitted):
    tail = ""
    if omitted:
        tail = (f" {len(omitted)} further claim(s) did not fit and are in the "
                "sections below: " + ", ".join(claim["key"] for claim in omitted)
                + ".")
    return (f"{listed} claim(s), {words} word(s) against a budget of "
            f"{SUMMARY_WORDS}. Every claim names the part of the collected "
            f"run it was read from.{tail}")


def _claims(report):
    """Every claim the summary could make, most consequential first.

    Each claim reads its numbers *through* its own source path, so the
    resolution is not a separate assertion that could drift from the
    sentence. A claim naming `tally.blockers` in a build where that block has
    been renamed fails here, rather than reaching the page as a sentence with
    nothing behind it — which would read exactly like one with everything
    behind it.
    """
    out = []

    # First only when it is true, because a caveat that prints every morning
    # stops being read on the morning it matters.
    block = _at(report, "collection")
    if block["completeness"] != "complete":
        out.append(_claim(
            "collection", "collection",
            f"This run was {block['completeness']}: {block['gapCount']} "
            f"gap(s), {block['itemsUnreachable']} item(s) unreachable. "
            "Counts below are a floor, not a total."))

    progress = _at(report, "tally.progress")
    scope = _at(report, "tally.scope")
    out.append(_claim(
        "progress", "tally.progress",
        "Done, of what was observable: "
        f"{render_mod.ratio_text(progress['doneOfObservable'])}, "
        f"across {scope['direct']} item(s) in direct scope."))

    out.append(_claim("change", "changes",
                      _change_claim(_at(report, "changes"))))

    categories = _at(report, "findingsByCategory")
    counts = _at(report, "rules.counts")
    risks = sum(categories[name] for name in render_mod.RISK_CATEGORIES)
    out.append(_claim(
        "risk", "rules.counts",
        f"{risks} delivery-risk finding(s), from {counts['evaluated']} rule(s) "
        f"that could run and {counts['unobservable']} that could not."))

    blockers = _at(report, "tally.blockers")
    out.append(_claim(
        "blockers", "tally.blockers",
        f"{blockers['blockedDirect']} item(s) in direct scope are waiting on "
        f"unfinished work and {blockers['unknownDirect']} on something this "
        "run could not read."))

    focus = _at(report, "focus")
    out.append(_claim(
        "focus", "focus.byAttention",
        f"{focus['listed']} finding(s) are listed under where to look first: "
        f"{focus['byAttention']['decision']} need a decision, "
        f"{focus['byAttention']['task']} are work a team already owns."))

    return out


def _change_claim(changes):
    if changes["baseline"]["state"] != model.BASELINE_AVAILABLE:
        return ("Nothing is compared: there is no baseline run to compare "
                "against, so no change is claimed either way.")
    if not changes["material"]:
        return (f"Nothing material changed since the baseline, out of "
                f"{changes['total']} recorded difference(s).")
    return (f"{changes['material']} material change(s) since the baseline, "
            f"of {changes['total']} recorded.")


def _claim(key, source, text):
    return {"key": key, "source": source, "text": text}


def _at(report, path):
    cursor = report
    for step in path.split("."):
        if not isinstance(cursor, dict) or step not in cursor:
            raise ReportError(
                f"the briefing claims {path!r} as its source and the report "
                "has no such block; a claim with no source is not a claim")
        cursor = cursor[step]
    return cursor


# --- the sections ---------------------------------------------------------


def _section(key, title, note, lines=(), empty=None):
    """A section has lines or a sentence saying why it has none. Never both,
    and never neither: a heading followed by nothing reads as good news."""
    lines = list(lines)
    if not lines and not empty:
        raise ReportError(f"the briefing's {key} section is empty and says "
                          "nothing about why")
    return {"key": key, "title": title, "note": note,
            "lines": lines if lines else [],
            "empty": None if lines else empty}


def _line(text, subject=None, url=None):
    return {"text": text, "subject": subject, "url": url}


def _progress(report):
    tally = report["tally"]
    progress = tally["progress"]
    scope = tally["scope"]
    counted = ", ".join(f"{STATUS_LABELS[name]} {progress['byStatus'][name]}"
                        for name in STATUS_ORDER)
    lines = [
        _line("Done, of what was observable: "
              f"{render_mod.ratio_text(progress['doneOfObservable'])}."),
        _line(f"Direct scope by status: {counted}."),
        _line(f"Direct scope {scope['direct']}, contributing work "
              f"{scope['contributing']}, reached but not current release "
              f"scope {scope['unattributed']}."),
        _line(f"Could not be read: {progress['unobservable']} — counted as "
              "unknown, never as not started."),
    ]
    return _section(
        "progress", "What the data shows",
        "Direct release scope only. Contributing work reached by the walk is "
        "counted separately and is not in these numbers.",
        lines,
        empty="No item is in direct release scope for this run.")


def _change(report):
    changes = report["changes"]
    note = render_mod.baseline_text(changes)
    if changes["baseline"]["state"] != model.BASELINE_AVAILABLE:
        return _section(
            "change", "What changed", note,
            empty="Nothing is compared against, so nothing is reported as "
                  "changed. This is the first run, or the baseline could not "
                  "be resolved — not a quiet day.")

    material = [change for change in changes["changes"] if change["material"]]
    lines = [_line(render_mod.change_row(changes))]
    for change in material[:CHANGE_LINES]:
        lines.append(_line(
            f"{change['kind']}: {change['key']} — {change['title'] or 'no title'} "
            f"({render_mod.change_movement(change)})",
            subject=change["key"], url=change.get("url")))
    if len(material) > CHANGE_LINES:
        lines.append(_line(f"{len(material) - CHANGE_LINES} further material "
                           "change(s) are in the full report."))
    if not material:
        lines.append(_line(
            "Nothing material changed. A briefing is still written on a day "
            "when nothing moved: an absent briefing and a quiet one read the "
            "same, and only one of them means the collection ran."))
    if changes["notAssessed"]:
        lines.append(_line(
            "Not assessed — seen at the baseline, not observed by this run, "
            "and not reported as removed: "
            f"{render_mod.not_assessed_text(changes)}."))
    for caveat in changes["caveats"]:
        lines.append(_line(caveat))
    return _section("change", "What changed", note, lines)


def _risk(report):
    found = render_mod.findings_in(report, render_mod.RISK_CATEGORIES)
    lines = [_line(finding_text(finding), subject=finding["subject"],
                   url=finding["subjectUrl"])
             for finding in found[:FINDING_LINES]]
    if len(found) > FINDING_LINES:
        lines.append(_line(f"{len(found) - FINDING_LINES} further delivery-risk "
                           "finding(s) are in the full report."))
    return _section(
        "risk", "What is at risk", render_mod.risk_note(report), lines,
        empty="No delivery-risk finding fired in what this run could observe. "
              "The rules that could not run are listed under how much of this "
              "to believe.")


def _blockers(report):
    lines = [_line(render_mod.blocker_text(entry, blocker),
                   subject=entry["label"], url=entry.get("url"))
             for entry, blocker in render_mod.blocked_entries(report)]
    return _section(
        "blockers", "What is blocked", render_mod.blocker_note(report), lines,
        empty="Nothing in direct scope is recorded as waiting on unfinished "
              "work. That is a statement about recorded dependencies, not "
              "about whether anything is actually in the way.")


def _focus(report):
    lines = [_line(render_mod.focus_text(area), subject=area["subject"],
                   url=area["subjectUrl"])
             for area in report["focus"]["areas"]]
    return _section(
        "focus", "Where to look first", render_mod.focus_note(report), lines,
        empty=render_mod.focus_empty(report))


def _confidence(report):
    tally = report["tally"]
    block = report["collection"]
    lines = [
        _line(f"Freshness: {render_mod.freshness_text(tally['freshness'])}."),
        _line("Estimate coverage: "
              f"{render_mod.ratio_text(tally['estimation']['coverage'])} — a "
              "planning-confidence measure, not a schedule signal."),
        _line(f"Gaps by reason: {render_mod.inline_counts(block['gapsByReason'])}."),
        _line(render_mod.lifecycle_note(report)),
    ]
    for entry in report["lifecycle"]["carried"]:
        lines.append(_line(render_mod.carried_text(entry)))
    for entry in render_mod.unrun_rules(report):
        lines.append(_line(render_mod.rule_status_text(entry)))
    confidence = render_mod.findings_in(report,
                                        render_mod.CONFIDENCE_CATEGORIES)
    for finding in confidence[:FINDING_LINES]:
        lines.append(_line(finding_text(finding), subject=finding["subject"],
                           url=finding["subjectUrl"]))
    if len(confidence) > FINDING_LINES:
        lines.append(_line(f"{len(confidence) - FINDING_LINES} further planning "
                           "or data-quality finding(s) are in the full report."))
    return _section(
        "confidence", "How much of this to believe",
        f"Collection {block['completeness']}, {block['itemsObserved']} item(s) "
        f"observed, {block['itemsUnreachable']} unreachable. A rule that could "
        "not run is not a rule that passed.",
        lines)


def finding_text(finding):
    """One finding as one line, asserted verbatim in both prose formats.

    Severity, duration and the next step travel together. A briefing line
    carrying a severity and no action is a line that makes somebody open the
    full report to find out what to do, which is the thing a briefing is for.
    """
    subject = finding["subject"] or "no single subject"
    return (f"{finding['severity']} — {finding['title']} ({subject}), open "
            f"{render_mod.age_text(finding['daysOpen'])}, "
            f"{finding['confidence']} confidence. {finding['action']}")


# --- Markdown -------------------------------------------------------------


def markdown(briefing):
    block = briefing["collection"]
    lines = [
        f"# {briefing['release']['name']} — delivery briefing",
        "",
        f"Run `{block['runId']}`, collected {block['collectedAt']}, "
        f"completeness **{block['completeness']}**.",
        "",
        "## In brief",
        "",
    ]
    lines += [f"- {claim['text']}" for claim in briefing["summary"]["claims"]]
    lines += ["", briefing["summary"]["note"]]
    for index, section in enumerate(briefing["sections"], start=1):
        lines += ["", f"## {index}. {section['title']}", "", section["note"], ""]
        if section["lines"]:
            lines += [f"- {entry['text']}" for entry in section["lines"]]
        else:
            lines.append(section["empty"])
    return "\n".join(lines).rstrip() + "\n"


# --- HTML -----------------------------------------------------------------


def html_text(briefing):
    esc = html.escape
    block = briefing["collection"]
    out = [
        "<!DOCTYPE html>", '<html lang="en">', "<head>",
        '<meta charset="utf-8">',
        f"<title>{esc(briefing['release']['name'])} — delivery briefing</title>",
        "<style>",
        "body{font:15px/1.5 -apple-system,Helvetica,Arial,sans-serif;"
        "margin:2rem auto;max-width:50rem;padding:0 1rem}",
        ".block{background:#f6f6f6;padding:.75rem 1rem;border-left:4px solid #888}",
        "</style>", "</head>", "<body>",
        f"<h1>{esc(briefing['release']['name'])} — delivery briefing</h1>",
        f"<p>Run <code>{esc(block['runId'])}</code>, collected "
        f"{esc(str(block['collectedAt']))}, completeness "
        f"<strong>{esc(block['completeness'])}</strong>.</p>",
        "<h2>In brief</h2>",
        "<ul>" + "".join(f"<li>{esc(claim['text'])}</li>"
                         for claim in briefing["summary"]["claims"]) + "</ul>",
        f'<p class="block">{esc(briefing["summary"]["note"])}</p>',
    ]
    for index, section in enumerate(briefing["sections"], start=1):
        out.append(f"<h2>{index}. {esc(section['title'])}</h2>")
        out.append(f'<p class="block">{esc(section["note"])}</p>')
        if section["lines"]:
            out.append("<ul>" + "".join(f"<li>{esc(entry['text'])}</li>"
                                        for entry in section["lines"]) + "</ul>")
        else:
            out.append(f"<p>{esc(section['empty'])}</p>")
    out += ["</body>", "</html>"]
    return "\n".join(out) + "\n"


# --- JSON -----------------------------------------------------------------


def json_text(briefing):
    return json.dumps(briefing, indent=2, ensure_ascii=False,
                      sort_keys=True) + "\n"


# --- CSV ------------------------------------------------------------------

#: One row per line of prose, with the run repeated on every row for the same
#: reason the report's CSV repeats it: the export is the artifact most likely
#: to be mailed on, and a preamble is the first thing a parser drops.
#:
#: `kind` is `claim`, `note` or `line`; `empty` is the sentence a section
#: prints instead of lines, and it is a row rather than an absence so that a
#: section can never vanish from the export.
CSV_COLUMNS = ("run_id", "collected_at", "completeness", "section", "kind",
               "subject", "url", "text")


def csv_text(briefing):
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=CSV_COLUMNS, lineterminator="\n")
    writer.writeheader()
    block = briefing["collection"]
    prefix = {"run_id": block["runId"],
              "collected_at": block["collectedAt"] or render_mod.UNKNOWN,
              "completeness": block["completeness"]}
    for row in csv_rows(briefing):
        writer.writerow(dict(prefix, **row))
    return buffer.getvalue()


def csv_rows(briefing):
    """Every row the CSV carries, in the order it carries them.

    Shared with `cross_check`, so the check compares the export against the
    same sequence that produced it rather than against a second opinion of
    what the briefing says.
    """
    rows = []
    for claim in briefing["summary"]["claims"]:
        rows.append({"section": "summary", "kind": "claim", "subject": claim["key"],
                     "url": "", "text": claim["text"]})
    rows.append({"section": "summary", "kind": "note", "subject": "", "url": "",
                 "text": briefing["summary"]["note"]})
    for section in briefing["sections"]:
        rows.append({"section": section["key"], "kind": "note", "subject": "",
                     "url": "", "text": section["note"]})
        if section["lines"]:
            for entry in section["lines"]:
                rows.append({"section": section["key"], "kind": "line",
                             "subject": entry["subject"] or "",
                             "url": entry["url"] or "", "text": entry["text"]})
        else:
            rows.append({"section": section["key"], "kind": "empty",
                         "subject": "", "url": "", "text": section["empty"]})
    return rows


# --- the check ------------------------------------------------------------


def cross_check(briefing, rendered):
    """Prove the four renderings of the briefing cannot disagree."""
    problems = []

    order = [section["key"] for section in briefing["sections"]]
    if order != [key for key, _ in SECTIONS]:
        problems.append(
            f"the briefing's sections are in the order {order}, not the fixed "
            f"{[key for key, _ in SECTIONS]}")

    summary = briefing["summary"]
    words = sum(len(claim["text"].split()) for claim in summary["claims"])
    if words != summary["words"]:
        problems.append(f"the summary counts {summary['words']} word(s) and "
                        f"its claims are {words}")
    if summary["words"] > SUMMARY_WORDS and len(summary["claims"]) > 1:
        problems.append(f"the summary runs to {summary['words']} word(s) "
                        f"against a budget of {SUMMARY_WORDS}")
    for section in briefing["sections"]:
        if bool(section["lines"]) == bool(section["empty"]):
            problems.append(
                f"the briefing's {section['key']} section has "
                + ("both lines and an empty sentence" if section["lines"]
                   else "neither lines nor an empty sentence"))

    for name in ("markdown", "html"):
        for text in _every_text(briefing):
            wanted = html.escape(text) if name == "html" else text
            if wanted not in rendered[name]:
                problems.append(
                    f"the {name} briefing does not carry: {text[:70]}")

    loaded = json.loads(rendered["json"])
    if loaded != json.loads(json.dumps(briefing)):
        problems.append("the JSON briefing is not the structure the other "
                        "formats were rendered from")

    rows = list(csv.DictReader(io.StringIO(rendered["csv"])))
    wanted = csv_rows(briefing)
    if len(rows) != len(wanted):
        problems.append(f"the CSV briefing has {len(rows)} row(s) and the "
                        f"briefing has {len(wanted)} line(s)")
    else:
        for row, expected in zip(rows, wanted):
            if row["text"] != expected["text"] or \
                    row["section"] != expected["section"]:
                problems.append(
                    f"the CSV briefing's {row['section']} row does not match "
                    f"the {expected['section']} line: {expected['text'][:50]}")
                break
    return problems


def _every_text(briefing):
    out = [claim["text"] for claim in briefing["summary"]["claims"]]
    out.append(briefing["summary"]["note"])
    for section in briefing["sections"]:
        out.append(section["note"])
        out.extend(entry["text"] for entry in section["lines"])
        if section["empty"]:
            out.append(section["empty"])
    return out


# --- rendering and writing ------------------------------------------------


FORMATS.update({
    "markdown": (markdown, "md"),
    "html": (html_text, "html"),
    "json": (json_text, "json"),
    "csv": (csv_text, "csv"),
})


def render_all(briefing, formats=None):
    """Render every format and cross-check them. Raises on disagreement."""
    wanted = list(formats or FORMATS)
    unknown = [name for name in wanted if name not in FORMATS]
    if unknown:
        raise ReportError("unknown briefing format(s): " + ", ".join(unknown))
    # All four every time, whatever was asked for, so the check runs on the
    # whole set rather than on the subset somebody wanted today.
    rendered = {name: FORMATS[name][0](briefing) for name in FORMATS}
    problems = cross_check(briefing, rendered)
    if problems:
        raise ReportError("the briefing renderings disagree: "
                          + "; ".join(problems))
    return {name: rendered[name] for name in wanted}


def write(briefing, folder, formats=None, stem=None):
    """Write the requested formats to disk. Nothing is sent anywhere else."""
    rendered = render_all(briefing, formats)
    stem = stem or f"{briefing['collection']['runId']}-briefing"
    return write_rendered(rendered, folder, stem,
                          {name: FORMATS[name][1] for name in FORMATS})
