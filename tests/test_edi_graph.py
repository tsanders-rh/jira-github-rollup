#!/usr/bin/env python3
"""Tests for relationship provenance and the cross-system walk.

The central assertions are the ones that protect a constraint rather than a
feature: an upstream mapping cannot be constructed from an inference; a diamond
keeps both parents; a ceiling is a recorded gap and not a quiet truncation; an
inaccessible branch does not look like an empty one.

Every fixture is synthetic.
"""

from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fakejira  # noqa: E402
from edi import config as config_mod  # noqa: E402
from edi import model, relate, traverse  # noqa: E402
from edi.relate import RelationshipError, RelationshipSet, Surface  # noqa: E402
from edi.sources.github import GithubSource  # noqa: E402
from edi.sources.jira import JiraClient  # noqa: E402
from test_edi_sources import FakeResult, RecordingGh, minimal_document  # noqa: E402


def cfg(**overrides):
    document = minimal_document(**overrides)
    return config_mod.validate(document)


def _code_names(path):
    """Every identifier in a source file, with strings and comments dropped."""
    import ast

    with open(path, "r", encoding="utf-8") as handle:
        tree = ast.parse(handle.read(), filename=path)
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                               ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.alias):
            names.add(node.name.split(".")[0])
            if node.asname:
                names.add(node.asname)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.update(node.module.split("."))
    return names


# --- provenance -----------------------------------------------------------


class RelationshipProvenanceTest(unittest.TestCase):
    def test_every_edge_carries_kind_provenance_and_explicit(self):
        edge = relate.Relationship("jira:RHOAIENG-1234", "jira:RHOAIENG-1235",
                                   "parent", "jira-parent")
        self.assertEqual(edge.as_dict()["kind"], "parent")
        self.assertEqual(edge.as_dict()["provenance"], "jira-parent")
        self.assertEqual(edge.as_dict()["explicit"], 1)

    def test_explicit_is_derived_not_supplied(self):
        incidental = relate.Relationship("jira:RHOAIENG-1234",
                                         "gh:example-org/alpha#7",
                                         "cross_reference",
                                         "incidental-comment")
        self.assertFalse(incidental.explicit)
        self.assertEqual(incidental.as_dict()["explicit"], 0)

    def test_an_inferred_upstream_mapping_cannot_be_constructed(self):
        for provenance in ("incidental-description", "incidental-comment",
                           "github-timeline"):
            with self.assertRaises(RelationshipError, msg=provenance):
                relate.Relationship("jira:RHOAIENG-1234",
                                    "gh:example-org/alpha#7",
                                    "upstream_mapping", provenance)

    def test_every_explicit_provenance_can_carry_an_upstream_mapping(self):
        for provenance in model.EXPLICIT_PROVENANCE:
            edge = relate.Relationship("jira:RHOAIENG-1234",
                                       "gh:example-org/alpha#7",
                                       "upstream_mapping", provenance)
            self.assertTrue(edge.explicit)

    def test_unknown_kinds_and_provenances_are_refused(self):
        with self.assertRaises(RelationshipError):
            relate.Relationship("a", "b", "sort-of-related", "jira-parent")
        with self.assertRaises(RelationshipError):
            relate.Relationship("a", "b", "parent", "i-reckon")

    def test_an_item_cannot_parent_itself(self):
        with self.assertRaises(RelationshipError):
            relate.Relationship("jira:RHOAIENG-1234", "jira:RHOAIENG-1234",
                                "parent", "jira-parent")

    def test_no_fuzzy_matching_exists_in_the_package(self):
        # `jgr.util.similarity` is the obvious tool for guessing a mapping, so
        # its absence from this package is asserted over the source rather
        # than left to review. Comments and docstrings are excluded: prose
        # that explains why the thing is forbidden must stay allowed to name
        # it, or the test punishes the documentation and not the code.
        # `ratio` is deliberately not on the list. `SequenceMatcher.ratio` is
        # unreachable without naming `difflib` or the class, both banned
        # below, and banning the bare word costs the report its arithmetic
        # vocabulary — a done-of-observable ratio is not a fuzzy match.
        banned = ("similarity", "difflib", "SequenceMatcher", "fuzz",
                  "get_close_matches", "quick_ratio", "real_quick_ratio")
        offenders = []
        for folder, _, filenames in os.walk(os.path.join(ROOT, "edi")):
            if "__pycache__" in folder:
                continue
            for filename in sorted(filenames):
                if not filename.endswith(".py"):
                    continue
                path = os.path.join(folder, filename)
                for name in _code_names(path):
                    if name in banned:
                        offenders.append(f"{path}: {name}")
        self.assertEqual(offenders, [])


class RelationshipSetTest(unittest.TestCase):
    def test_the_same_edge_from_the_same_source_is_recorded_once(self):
        edges = RelationshipSet()
        edges.record("jira:A", "jira:B", "parent", "jira-parent")
        edges.record("jira:A", "jira:B", "parent", "jira-parent")
        self.assertEqual(len(edges), 1)

    def test_the_same_edge_from_two_sources_is_corroboration_not_a_duplicate(self):
        edges = RelationshipSet()
        edges.record("jira:A", "gh:example-org/alpha#7", "upstream_mapping",
                     "config-mapping")
        edges.record("jira:A", "gh:example-org/alpha#7", "upstream_mapping",
                     "labelled-web-link")
        self.assertEqual(len(edges), 2)

    def test_a_shared_child_keeps_every_parent(self):
        edges = RelationshipSet()
        edges.record("jira:EPIC-1", "jira:STORY-9", "parent", "jira-parent")
        edges.record("jira:EPIC-2", "jira:STORY-9", "parent", "jira-parent")
        edges.record("gh:example-org/alpha#1", "jira:STORY-9", "sub_issue",
                     "github-sub-issue")
        self.assertEqual(len(edges.parents_of("jira:STORY-9")), 3)

    def test_iteration_is_deterministic(self):
        edges = RelationshipSet()
        for target in ("jira:C", "jira:A", "jira:B"):
            edges.record("jira:ROOT", target, "parent", "jira-parent")
        first = [edge.target for edge in edges]
        self.assertEqual(first, sorted(first))


# --- normalization --------------------------------------------------------


class JiraNormalizationTest(unittest.TestCase):
    def test_a_parent_field_becomes_a_parent_edge(self):
        issue = {"key": "RHOAIENG-1235",
                 "fields": {"parent": {"key": "RHOAIENG-1234"}}}
        edges = relate.from_jira_issue(issue)
        self.assertEqual(
            [(edge.source, edge.target, edge.kind) for edge in edges],
            [("jira:RHOAIENG-1234", "jira:RHOAIENG-1235", "parent")],
        )

    def test_issue_links_keep_their_direction(self):
        issue = {
            "key": "RHOAIENG-1234",
            "fields": {
                "issuelinks": [
                    {"type": {"outward": "blocks"},
                     "outwardIssue": {"key": "RHOAIENG-1235"}},
                    {"type": {"inward": "is blocked by"},
                     "inwardIssue": {"key": "RHOAIENG-1236"}},
                ]
            },
        }
        kinds = {edge.target: edge.kind for edge in relate.from_jira_issue(issue)}
        self.assertEqual(kinds["jira:RHOAIENG-1235"], "blocks")
        self.assertEqual(kinds["jira:RHOAIENG-1236"], "blocked_by")

    def test_an_unrecognised_link_name_weakens_to_relates(self):
        issue = {
            "key": "RHOAIENG-1234",
            "fields": {"issuelinks": [
                {"type": {"outward": "is somehow adjacent to", "name": "Adjacency"},
                 "outwardIssue": {"key": "RHOAIENG-1235"}}
            ]},
        }
        edges = list(relate.from_jira_issue(issue))
        self.assertEqual(edges[0].kind, "relates")

    def test_an_upstream_section_produces_an_upstream_mapping(self):
        issue = {
            "key": "RHOAIENG-1234",
            "descriptionSections": [
                {"heading": "Upstream development",
                 "text": "https://github.com/example-org/alpha/issues/7"}
            ],
        }
        edges = list(relate.upstream_from_description(issue))
        self.assertEqual(len(edges), 1)
        self.assertEqual(edges[0].kind, "upstream_mapping")
        self.assertEqual(edges[0].target, "gh:example-org/alpha#7")
        self.assertTrue(edges[0].explicit)

    def test_a_link_elsewhere_in_the_description_is_only_a_cross_reference(self):
        issue = {
            "key": "RHOAIENG-1234",
            "descriptionSections": [
                {"heading": "Notes",
                 "text": "see https://github.com/example-org/alpha/issues/7"}
            ],
        }
        edges = list(relate.upstream_from_description(issue))
        self.assertEqual(edges[0].kind, "cross_reference")
        self.assertFalse(edges[0].explicit)

    def test_an_unsectioned_description_yields_nothing_explicit(self):
        issue = {"key": "RHOAIENG-1234",
                 "description": "https://github.com/example-org/alpha/issues/7"}
        edges = list(relate.upstream_from_description(issue))
        self.assertEqual([edge.kind for edge in edges], ["cross_reference"])

    def test_a_labelled_remote_link_is_an_upstream_mapping(self):
        links = [{"relationship": "Upstream work",
                  "object": {"url": "https://github.com/example-org/alpha/issues/7"}}]
        edges = list(relate.upstream_from_remote_links("RHOAIENG-1234", links))
        self.assertEqual(edges[0].kind, "upstream_mapping")
        self.assertEqual(edges[0].provenance, "labelled-web-link")

    def test_an_unlabelled_remote_link_is_not(self):
        links = [{"relationship": "mentioned in",
                  "object": {"url": "https://github.com/example-org/alpha/issues/7"}}]
        edges = list(relate.upstream_from_remote_links("RHOAIENG-1234", links))
        self.assertEqual(edges[0].kind, "cross_reference")

    def test_a_configured_mapping_names_its_approver(self):
        config = cfg(mappings=[{"jira": "RHOAIENG-1234",
                                "github": "example-org/alpha#7",
                                "approvedBy": "a.director"}])
        edges = list(relate.from_config_mappings(config))
        self.assertEqual(edges[0].kind, "upstream_mapping")
        self.assertEqual(edges[0].provenance, "config-mapping")
        self.assertIn("a.director", edges[0].detail)


class GithubNormalizationTest(unittest.TestCase):
    def test_sub_issues_become_sub_issue_edges(self):
        children = [{"number": 8, "repository": {"nameWithOwner": "example-org/alpha"}},
                    {"number": 9}]
        edges = list(relate.from_github_sub_issues("example-org/alpha", 7, children))
        self.assertEqual([edge.target for edge in edges],
                         ["gh:example-org/alpha#8", "gh:example-org/alpha#9"])
        self.assertTrue(all(edge.kind == "sub_issue" for edge in edges))

    def test_a_child_in_another_repo_keeps_its_own_repo(self):
        children = [{"number": 3,
                     "html_url": "https://github.com/upstream-org/gamma/issues/3"}]
        edges = list(relate.from_github_sub_issues("example-org/alpha", 7, children))
        self.assertEqual(edges[0].target, "gh:upstream-org/gamma#3")

    def test_a_cross_reference_is_never_a_closes(self):
        events = [{"event": "cross-referenced",
                   "source": {"issue": {
                       "number": 411,
                       "html_url": "https://github.com/example-org/alpha/issues/411"}}}]
        edges = list(relate.from_github_timeline("example-org/alpha", 7, events))
        self.assertEqual(edges[0].kind, "cross_reference")

    def test_a_declared_closing_reference_is_a_closes(self):
        edges = list(relate.from_pull_request(
            "example-org/alpha", 411,
            [{"number": 7, "repository": {"nameWithOwner": "example-org/alpha"}}],
        ))
        self.assertEqual(edges[0].kind, "closes")
        self.assertEqual(edges[0].source, "gh:example-org/alpha#411")
        self.assertEqual(edges[0].target, "gh:example-org/alpha#7")

    def test_the_two_kinds_coexist_without_merging(self):
        edges = RelationshipSet()
        relate.from_github_timeline(
            "example-org/alpha", 7,
            [{"event": "cross-referenced",
              "source": {"issue": {"number": 411, "repository":
                                   {"nameWithOwner": "example-org/alpha"}}}}],
            edges)
        relate.from_pull_request(
            "example-org/alpha", 411,
            [{"number": 7, "repository": {"nameWithOwner": "example-org/alpha"}}],
            edges)
        kinds = sorted(edge.kind for edge in edges)
        self.assertEqual(kinds, ["closes", "cross_reference"])


# --- tracking model -------------------------------------------------------


def surface(system, **kwargs):
    return Surface(system, **kwargs)


class TrackingModelTest(unittest.TestCase):
    def test_movement_in_both_systems_is_hybrid(self):
        answer = relate.derive_tracking_model(
            surface("jira", linked=True, observed=True, children=12, movement=True),
            surface("github", linked=True, observed=True, children=5, movement=True),
        )
        self.assertEqual(answer["model"], "hybrid")
        self.assertEqual(answer["confidence"], "high")

    def test_untouched_jira_children_do_not_make_github_work_hybrid(self):
        # The case that reshaped this design: a full Jira tree where nothing
        # has moved, and every commit landing against the GitHub epic.
        answer = relate.derive_tracking_model(
            surface("jira", linked=True, observed=True, children=28, movement=False),
            surface("github", linked=True, observed=True, children=9, movement=True),
        )
        self.assertEqual(answer["model"], "github-native")

    def test_jira_execution_without_a_github_link_is_not_a_deficiency(self):
        answer = relate.derive_tracking_model(
            surface("jira", linked=True, observed=True, children=14, movement=True),
            surface("github", linked=False),
        )
        self.assertEqual(answer["model"], "jira-native")
        # Medium, not high: unlinked upstream work can be not-found but not
        # ruled out.
        self.assertEqual(answer["confidence"], "medium")

    def test_an_unreadable_upstream_weakens_the_answer_rather_than_erasing_it(self):
        answer = relate.derive_tracking_model(
            surface("jira", linked=True, observed=True, children=14, movement=True),
            surface("github", linked=True, observed=False),
        )
        self.assertEqual(answer["model"], "jira-native")
        self.assertEqual(answer["confidence"], "low")

    def test_neither_system_readable_is_inaccessible(self):
        answer = relate.derive_tracking_model(
            surface("jira", linked=True, observed=False),
            surface("github", linked=True, observed=False),
        )
        self.assertEqual(answer["model"], "inaccessible")

    def test_structure_everywhere_and_movement_nowhere_is_not_established(self):
        answer = relate.derive_tracking_model(
            surface("jira", linked=True, observed=True, children=12, movement=False),
            surface("github", linked=True, observed=True, children=0, movement=False),
        )
        self.assertEqual(answer["model"], "not-established")

    def test_no_movement_and_an_unreadable_side_is_unknown(self):
        answer = relate.derive_tracking_model(
            surface("jira", linked=True, observed=True, children=3, movement=False),
            surface("github", linked=True, observed=False),
        )
        self.assertEqual(answer["model"], "unknown")

    def test_every_answer_is_in_the_vocabulary_and_carries_its_basis(self):
        answer = relate.derive_tracking_model(
            surface("jira", linked=True, observed=True, children=1, movement=True),
            surface("github", linked=False),
        )
        self.assertIn(answer["model"], model.TRACKING_MODELS)
        self.assertIn(answer["confidence"], model.CONFIDENCE)
        self.assertTrue(answer["basis"])


# --- traversal ------------------------------------------------------------


def jira_issue(key, issuetype="Story", status="To Do", category="new", **extra):
    return fakejira.issue(key, issuetype=issuetype, status=status,
                          category=category, **extra)


class TraverserHarness:
    """Shared setup. Deliberately not a `TestCase`, so the two suites below
    get the helper without also inheriting each other's scenarios."""

    SEED_JQL = 'fixVersion = "Example 3.7"'

    def build(self, world, document=None, gh_responses=None, gh=None):
        self.calls = fakejira.Calls()
        jira = JiraClient(base_url="https://example.atlassian.net", token="t",
                          transport=fakejira.transport(world, self.calls))
        config = config_mod.validate(document or minimal_document())
        self.gh = gh if gh is not None else RecordingGh(gh_responses)
        github = GithubSource(config, gh=self.gh)
        return traverse.Traverser(config, jira=jira, github=github)


class TraversalTest(TraverserHarness, unittest.TestCase):
    def test_a_single_seed_walks_two_levels(self):
        world = {
            "search": {self.SEED_JQL: [jira_issue("RHOAIENG-1234", "Epic")]},
            "children": {"RHOAIENG-1234": [jira_issue("RHOAIENG-1235"),
                                           jira_issue("RHOAIENG-1236")]},
        }
        walk = self.build(world).run()
        self.assertEqual(len(walk.nodes), 3)
        self.assertEqual(walk.completeness, "complete")
        self.assertEqual(len(walk.edges.parents_of("jira:RHOAIENG-1235")), 1)

    def test_several_seeds_across_projects_run_in_one_walk(self):
        document = minimal_document()
        document["jira"]["seeds"] = [
            {"id": "release-scope", "jql": self.SEED_JQL},
            {"id": "contributing", "jql": "project = OTHER",
             "role": "contributing"},
        ]
        world = {
            "search": {
                self.SEED_JQL: [jira_issue("RHOAIENG-1234", "Epic")],
                "project = OTHER": [jira_issue("OTHER-1", "Epic")],
            },
            "children": {},
        }
        walk = self.build(world, document).run()
        self.assertEqual(sorted(walk.nodes), ["jira:OTHER-1", "jira:RHOAIENG-1234"])
        self.assertEqual(walk.nodes["jira:OTHER-1"].roots, ["contributing"])

    def test_an_item_in_two_seeds_records_both_roots(self):
        document = minimal_document()
        document["jira"]["seeds"] = [
            {"id": "release-scope", "jql": self.SEED_JQL},
            {"id": "contributing", "jql": "project = OTHER",
             "role": "contributing"},
        ]
        shared = jira_issue("RHOAIENG-1234", "Epic")
        world = {"search": {self.SEED_JQL: [shared], "project = OTHER": [shared]},
                 "children": {}}
        walk = self.build(world, document).run()
        self.assertEqual(walk.nodes["jira:RHOAIENG-1234"].as_dict()["roots"],
                         ["contributing", "release-scope"])

    def test_a_diamond_is_visited_once_and_keeps_both_parents(self):
        world = {
            "search": {self.SEED_JQL: [jira_issue("RHOAIENG-1234", "Epic"),
                                       jira_issue("RHOAIENG-1235", "Epic")]},
            "children": {
                "RHOAIENG-1234": [jira_issue("RHOAIENG-1300")],
                "RHOAIENG-1235": [jira_issue("RHOAIENG-1300")],
            },
        }
        walk = self.build(world).run()
        self.assertEqual(len(walk.nodes), 3)
        self.assertEqual(sorted(walk.edges.parents_of("jira:RHOAIENG-1300")),
                         ["jira:RHOAIENG-1234", "jira:RHOAIENG-1235"])

    def test_a_cycle_terminates(self):
        world = {
            "search": {self.SEED_JQL: [jira_issue("RHOAIENG-1234", "Epic")]},
            "children": {
                "RHOAIENG-1234": [jira_issue("RHOAIENG-1235", "Epic")],
                "RHOAIENG-1235": [jira_issue("RHOAIENG-1234", "Epic")],
            },
        }
        walk = self.build(world).run()
        self.assertEqual(sorted(walk.nodes),
                         ["jira:RHOAIENG-1234", "jira:RHOAIENG-1235"])

    def test_the_depth_ceiling_is_configurable_and_recorded(self):
        document = minimal_document(traversal={"maxDepth": 1})
        world = {
            "search": {self.SEED_JQL: [jira_issue("RHOAIENG-1234", "Epic")]},
            "children": {
                "RHOAIENG-1234": [jira_issue("RHOAIENG-1235", "Epic")],
                "RHOAIENG-1235": [jira_issue("RHOAIENG-1236")],
            },
        }
        walk = self.build(world, document).run()
        self.assertEqual(len(walk.nodes), 2)
        self.assertEqual(walk.gaps_by_reason(), {"depth-ceiling": 1})
        self.assertTrue(walk.truncated)
        self.assertEqual(walk.completeness, "partial")

    def test_a_deeper_ceiling_reaches_further(self):
        document = minimal_document(traversal={"maxDepth": 3})
        world = {
            "search": {self.SEED_JQL: [jira_issue("RHOAIENG-1234", "Epic")]},
            "children": {
                "RHOAIENG-1234": [jira_issue("RHOAIENG-1235", "Epic")],
                "RHOAIENG-1235": [jira_issue("RHOAIENG-1236")],
            },
        }
        walk = self.build(world, document).run()
        self.assertEqual(len(walk.nodes), 3)
        self.assertEqual(walk.gaps, [])

    def test_the_breadth_ceiling_is_recorded_not_silent(self):
        document = minimal_document(traversal={"maxChildrenPerNode": 2})
        world = {
            "search": {self.SEED_JQL: [jira_issue("RHOAIENG-1234", "Epic")]},
            "children": {"RHOAIENG-1234": [jira_issue(f"RHOAIENG-13{n:02d}")
                                           for n in range(5)]},
        }
        walk = self.build(world, document).run()
        self.assertEqual(len(walk.nodes), 3)
        reasons = walk.gaps_by_reason()
        self.assertEqual(reasons["breadth-ceiling"], 1)
        self.assertIn("5 children", walk.gaps[0]["detail"])

    def test_the_node_ceiling_is_recorded_not_silent(self):
        document = minimal_document(traversal={"maxNodes": 3})
        world = {
            "search": {self.SEED_JQL: [jira_issue("RHOAIENG-1234", "Epic")]},
            "children": {"RHOAIENG-1234": [jira_issue(f"RHOAIENG-13{n:02d}")
                                           for n in range(6)]},
        }
        walk = self.build(world, document).run()
        self.assertEqual(len(walk.nodes), 3)
        self.assertIn("node-ceiling", walk.gaps_by_reason())

    def test_an_inaccessible_branch_records_a_gap_and_the_walk_continues(self):
        world = {
            "search": {self.SEED_JQL: [jira_issue("RHOAIENG-1234", "Epic"),
                                       jira_issue("RHOAIENG-1235", "Epic")]},
            "children": {"RHOAIENG-1235": [jira_issue("RHOAIENG-1300")]},
            "forbiddenChildren": ["RHOAIENG-1234"],
        }
        walk = self.build(world).run()
        self.assertIn("jira:RHOAIENG-1300", walk.nodes)
        self.assertEqual(walk.gaps_by_reason(), {"forbidden": 1})
        self.assertEqual(walk.completeness, "partial")

    def test_a_failed_seed_does_not_abort_the_other_seeds(self):
        document = minimal_document()
        document["jira"]["seeds"] = [
            {"id": "broken", "jql": "project = NOPE"},
            {"id": "release-scope", "jql": self.SEED_JQL},
        ]
        world = {"search": {self.SEED_JQL: [jira_issue("RHOAIENG-1234", "Epic")]},
                 "children": {},
                 "forbiddenSearch": ["project = NOPE"]}
        walk = self.build(world, document).run()
        self.assertIn("jira:RHOAIENG-1234", walk.nodes)
        self.assertEqual([gap["seed"] for gap in walk.gaps], ["broken"])
        self.assertEqual(walk.gaps[0]["reason"], "forbidden")

    def test_nothing_collected_at_all_is_a_failed_run(self):
        world = {"search": {}, "children": {}}
        walk = self.build(world).run()
        self.assertEqual(walk.nodes, {})
        self.assertEqual(walk.completeness, "failed")


class CrossSystemTraversalTest(TraverserHarness, unittest.TestCase):
    def test_an_upstream_mapping_is_followed_into_github(self):
        document = minimal_document(
            mappings=[{"jira": "RHOAIENG-1234", "github": "example-org/alpha#7",
                       "approvedBy": "a.director"}]
        )
        world = {"search": {self.SEED_JQL: [jira_issue("RHOAIENG-1234", "Epic")]},
                 "children": {}}
        responses = {
            ("issue_view", "example-org/alpha", "7"):
                FakeResult(True, {"number": 7, "title": "Upstream epic"}),
            ("sub_issues", "example-org/alpha", "7"):
                FakeResult(True, [{"number": 8,
                                   "repository": {"nameWithOwner": "example-org/alpha"}}]),
            ("issue_view", "example-org/alpha", 8):
                FakeResult(True, {"number": 8, "title": "A child"}),
            ("sub_issues", "example-org/alpha", 8): FakeResult(True, []),
            ("timeline", "example-org/alpha", "7"): FakeResult(True, []),
            ("timeline", "example-org/alpha", 8): FakeResult(True, []),
        }
        walk = self.build(world, document, gh_responses=responses).run()
        self.assertEqual(
            sorted(walk.nodes),
            ["gh:example-org/alpha#7", "gh:example-org/alpha#8",
             "jira:RHOAIENG-1234"],
        )
        self.assertEqual(walk.nodes["gh:example-org/alpha#8"].depth, 2)

    def test_the_github_seed_inherits_the_jira_root(self):
        document = minimal_document(
            mappings=[{"jira": "RHOAIENG-1234", "github": "example-org/alpha#7",
                       "approvedBy": "a.director"}]
        )
        world = {"search": {self.SEED_JQL: [jira_issue("RHOAIENG-1234", "Epic")]},
                 "children": {}}
        responses = {
            ("issue_view", "example-org/alpha", "7"): FakeResult(True, {"number": 7}),
            ("sub_issues", "example-org/alpha", "7"): FakeResult(True, []),
            ("timeline", "example-org/alpha", "7"): FakeResult(True, []),
        }
        walk = self.build(world, document, gh_responses=responses).run()
        self.assertEqual(walk.nodes["gh:example-org/alpha#7"].roots,
                         ["release-scope"])

    def test_an_upstream_mapping_in_the_description_is_followed(self):
        issue = jira_issue("RHOAIENG-1234", "Epic")
        issue["descriptionSections"] = [
            {"heading": "Upstream development",
             "text": "https://github.com/example-org/alpha/issues/7"}
        ]
        world = {"search": {self.SEED_JQL: [issue]}, "children": {}}
        responses = {
            ("issue_view", "example-org/alpha", "7"): FakeResult(True, {"number": 7}),
            ("sub_issues", "example-org/alpha", "7"): FakeResult(True, []),
            ("timeline", "example-org/alpha", "7"): FakeResult(True, []),
        }
        walk = self.build(world, gh_responses=responses).run()
        self.assertIn("gh:example-org/alpha#7", walk.nodes)
        edge = walk.edges.out_of("jira:RHOAIENG-1234", "upstream_mapping")[0]
        self.assertEqual(edge.provenance, "description-upstream-section")

    def test_an_incidental_mention_is_recorded_but_not_walked(self):
        issue = jira_issue("RHOAIENG-1234", "Epic")
        issue["descriptionSections"] = [
            {"heading": "Notes",
             "text": "see https://github.com/example-org/alpha/issues/7"}
        ]
        world = {"search": {self.SEED_JQL: [issue]}, "children": {}}
        walk = self.build(world).run()
        self.assertEqual(list(walk.nodes), ["jira:RHOAIENG-1234"])
        self.assertEqual(self.gh.calls, [])
        edges = walk.edges.out_of("jira:RHOAIENG-1234", "cross_reference")
        self.assertEqual(len(edges), 1)

    def test_an_unreadable_upstream_epic_is_a_node_with_a_gap(self):
        document = minimal_document(
            mappings=[{"jira": "RHOAIENG-1234", "github": "example-org/alpha#7",
                       "approvedBy": "a.director"}]
        )
        world = {"search": {self.SEED_JQL: [jira_issue("RHOAIENG-1234", "Epic")]},
                 "children": {}}
        responses = {
            ("issue_view", "example-org/alpha", "7"):
                FakeResult(False, error="HTTP 403: SAML", status="forbidden"),
        }
        walk = self.build(world, document, gh_responses=responses).run()
        node = walk.nodes["gh:example-org/alpha#7"]
        self.assertEqual(node.access, "forbidden")
        self.assertIn("forbidden", walk.gaps_by_reason())
        # It is a node, not an absence, and it was not expanded.
        self.assertEqual(
            [call[0] for call in self.gh.calls], ["issue_view"]
        )

    def test_an_upstream_repo_outside_the_allow_list_is_a_gap_not_a_request(self):
        document = minimal_document(
            mappings=[{"jira": "RHOAIENG-1234", "github": "other-org/secret#7",
                       "approvedBy": "a.director"}]
        )
        world = {"search": {self.SEED_JQL: [jira_issue("RHOAIENG-1234", "Epic")]},
                 "children": {}}
        walk = self.build(world, document).run()
        self.assertEqual(self.gh.calls, [])
        self.assertIn("not-configured", walk.gaps_by_reason())
        self.assertEqual(walk.nodes["gh:other-org/secret#7"].access,
                         "not-configured")


if __name__ == "__main__":
    unittest.main()
