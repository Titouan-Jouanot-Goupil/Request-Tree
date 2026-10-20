"""Geometry of the tree: labels must never sit on top of a node or each other.

This lived in the browser before, where a label could only be nudged around a
layout that was already fixed -- and in a single-column chain there is nowhere
to nudge to, so labels ended up drawn over the node cards. Checking it here
means it can be checked for every possible selection.
"""
import pytest

from app.graph import (
    BAND_PADDING,
    LABEL_HEIGHT,
    NODE_HEIGHT,
    NODE_WIDTH,
    build_view,
    _label_width,
)


def rects(view):
    labels = [
        (
            label["x"] - _label_width(label["text"]) / 2,
            label["y"] - LABEL_HEIGHT / 2,
            label["x"] + _label_width(label["text"]) / 2,
            label["y"] + LABEL_HEIGHT / 2,
            label["text"],
        )
        for label in view["labels"]
    ]
    nodes = [
        (node["x"], node["y"], node["x"] + NODE_WIDTH, node["y"] + NODE_HEIGHT, f"#{node['id']}")
        for node in view["nodes"]
    ]
    return labels, nodes


def overlap(a, b):
    return min(a[2], b[2]) - max(a[0], b[0]) > 0 and min(a[3], b[3]) - max(a[1], b[1]) > 0


def collisions(view):
    labels, nodes = rects(view)
    label_label = [
        (a[4], b[4])
        for i, a in enumerate(labels)
        for b in labels[i + 1 :]
        if overlap(a, b)
    ]
    label_node = [(a[4], n[4]) for a in labels for n in nodes if overlap(a, n)]
    return label_label, label_node


@pytest.mark.parametrize(
    "name", ["saml.har", "oauth.har", "form.har", "plain.har", "chrome.har"]
)
def test_no_label_collides_with_anything_for_any_target(load, name):
    entries, graph, _ = load(name)
    for target in range(len(entries)):
        for mandatory in (False, True):
            for static in (True, False):
                view = build_view(
                    graph, target, mandatory_only=mandatory, include_static=static
                )
                label_label, label_node = collisions(view)
                assert not label_label, f"{name} #{target}: labels overlap {label_label[:3]}"
                assert not label_node, f"{name} #{target}: label over node {label_node[:3]}"


def test_every_drawn_edge_has_exactly_one_label(load):
    entries, graph, _ = load("saml.har")
    target = next(i for i, e in enumerate(entries) if "/portal/Agenda.aspx" in e.url)
    view = build_view(graph, target)
    pairs = {(edge["from"], edge["to"]) for edge in view["edges"]}
    labelled = [(label["from"], label["to"]) for label in view["labels"]]
    assert sorted(labelled) == sorted(pairs)
    assert len(labelled) == len(set(labelled)), "one label per pair, not per signal"


def test_label_counts_the_other_reasons(load):
    entries, graph, _ = load("saml.har")
    target = next(i for i, e in enumerate(entries) if "/portal/Agenda.aspx" in e.url)
    view = build_view(graph, target)
    for label in view["labels"]:
        reasons = [
            e for e in view["edges"] if e["from"] == label["from"] and e["to"] == label["to"]
        ]
        if len(reasons) > 1:
            assert label["text"].endswith(f"+{len(reasons) - 1}")
        else:
            assert "+" not in label["text"]


def test_rows_stretch_to_fit_their_labels(load):
    """A gap carrying several labels has to be taller than an empty one."""
    entries, graph, _ = load("saml.har")
    target = next(i for i, e in enumerate(entries) if "/portal/Agenda.aspx" in e.url)
    view = build_view(graph, target)

    tops = sorted({node["y"] for node in view["nodes"]})
    gaps = [b - a - NODE_HEIGHT for a, b in zip(tops, tops[1:])]
    assert gaps, "need at least two layers to compare"
    for gap in gaps:
        assert gap >= LABEL_HEIGHT + 2 * BAND_PADDING or gap >= 26


def test_labels_sit_between_the_rows_they_belong_to(load):
    entries, graph, _ = load("saml.har")
    target = next(i for i, e in enumerate(entries) if "/portal/Agenda.aspx" in e.url)
    view = build_view(graph, target)
    node_y = {node["id"]: node["y"] for node in view["nodes"]}
    for label in view["labels"]:
        assert label["y"] > node_y[label["from"]] + NODE_HEIGHT - 1, label
