"""Exporting a selection back out as a .har."""
import json

from app import har, replay
from app.graph import DependencyGraph, build_view

from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures"


def test_export_keeps_entries_verbatim_and_in_order(load):
    entries, graph, _ = load("saml.har")
    log = json.loads((FIXTURES / "saml.har").read_text())["log"]
    target = next(i for i, e in enumerate(entries) if "Agenda.aspx" in e.url)
    view = build_view(graph, target)

    document = replay.as_har(log, view["spine"], entries[target].url, "chain")
    exported = document["log"]["entries"]

    assert len(exported) == len(view["spine"])
    assert [e["request"]["url"] for e in exported] == [
        entries[i].url for i in sorted(view["spine"])
    ]
    # verbatim: the original entry objects, not a reconstruction
    assert exported[0] is log["entries"][sorted(view["spine"])[0]]


def test_exported_har_reimports_to_the_same_chain(load, tmp_path):
    """The strongest check: feed the export back in and get the same answer."""
    entries, graph, _ = load("saml.har")
    log = json.loads((FIXTURES / "saml.har").read_text())["log"]
    target = next(i for i, e in enumerate(entries) if "Agenda.aspx" in e.url)
    view = build_view(graph, target)

    document = replay.as_har(log, view["requiredSet"], entries[target].url, "required")
    raw = json.dumps(document).encode()

    reparsed, _ = har.parse(raw)
    regraph = DependencyGraph(reparsed, document["log"]["entries"])
    new_target = next(i for i, e in enumerate(reparsed) if "Agenda.aspx" in e.url)
    review = build_view(regraph, new_target)

    assert review["rootLabel"] == view["rootLabel"]
    assert len(review["spine"]) == len(view["spine"])
    assert [reparsed[i].url for i in review["spine"]] == [
        entries[i].url for i in view["spine"]
    ]


def test_export_carries_only_the_pages_it_references(load):
    entries, graph, _ = load("saml.har")
    log = dict(json.loads((FIXTURES / "saml.har").read_text())["log"])
    log["pages"] = [{"id": "page_1", "title": "x"}, {"id": "page_2", "title": "y"}]
    document = replay.as_har(log, [0, 1], entries[0].url, "chain")
    assert document["log"]["pages"] == []  # the fixture's entries have no pageref


def test_export_is_self_describing(load):
    entries, graph, _ = load("oauth.har")
    log = json.loads((FIXTURES / "oauth.har").read_text())["log"]
    document = replay.as_har(log, [0, 1], entries[8].url, "The mandatory chain")
    comment = document["log"]["comment"]
    assert "The mandatory chain" in comment
    assert entries[8].url in comment
    assert "2 of 9" in comment
    assert document["log"]["creator"]["name"] == "request-tree"


def test_out_of_range_ids_are_ignored(load):
    entries, graph, _ = load("plain.har")
    log = json.loads((FIXTURES / "plain.har").read_text())["log"]
    document = replay.as_har(log, [0, 99, -1], entries[0].url, "x")
    assert len(document["log"]["entries"]) == 1
