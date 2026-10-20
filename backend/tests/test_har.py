"""Normalization of the HAR dialects we have to ingest."""
from pathlib import Path

import pytest

from app import har


def test_plain_text_body_survives_an_empty_mime_type():
    """Only base64 decoding may be gated on the mime type.

    Regression: an aborted request (status 0) often reports an empty mimeType
    while still carrying the body that produced the next request's token.
    Requiring a textual mime for every body silently destroyed that edge.
    """
    entry = {"response": {"content": {"mimeType": "", "text": "SAMLResponse=abc"}}}
    assert har.body_text(entry) == "SAMLResponse=abc"


def test_base64_binary_body_is_skipped_but_base64_text_is_decoded():
    image = {"response": {"content": {"mimeType": "image/png", "encoding": "base64",
                                      "text": "iVBORw0KGgo="}}}
    assert har.body_text(image) == ""

    page = {"response": {"content": {"mimeType": "text/html", "encoding": "base64",
                                     "text": "PGh0bWw+aGk8L2h0bWw+"}}}
    assert har.body_text(page) == "<html>hi</html>"


def test_malformed_base64_does_not_raise():
    entry = {"response": {"content": {"mimeType": "text/html", "encoding": "base64",
                                      "text": "!!!not base64!!!"}}}
    assert har.body_text(entry) == ""


def test_aborted_entries_are_kept_and_their_bodies_stay_scannable(load):
    entries, graph, _ = load("saml.har")
    aborted = [e for e in entries if e.aborted]
    assert len(aborted) == 1 and aborted[0].status == 0
    # the engine must still see the body that carries the SAMLResponse
    assert "SAMLResponse" in graph.index.bodies[aborted[0].id]


def test_resource_type_prefers_sec_fetch_dest_then_chrome_then_mime():
    firefox = {"request": {"headers": [{"name": "Sec-Fetch-Dest", "value": "style"}]},
               "response": {"content": {"mimeType": "text/plain"}}}
    assert har.resource_type(firefox) == "style"

    chrome = {"request": {"headers": []}, "_resourceType": "stylesheet",
              "response": {"content": {"mimeType": "text/plain"}}}
    assert har.resource_type(chrome) == "style"

    bare = {"request": {"headers": []}, "response": {"content": {"mimeType": "image/gif"}}}
    assert har.resource_type(bare) == "image"


def test_json_post_bodies_are_walked_into_named_values():
    entry = {"request": {"postData": {"mimeType": "application/json",
                                      "text": '{"auth":{"token":"abc123xyz789"}}'}}}
    params = har.post_params(entry)
    assert {"name": "token", "value": "abc123xyz789", "fileName": None} in params


def test_urlencoded_post_without_params_is_parsed_from_text():
    entry = {"request": {"postData": {"mimeType": "application/x-www-form-urlencoded",
                                      "text": "a=1&b=two"}}}
    assert [p["name"] for p in har.post_params(entry)] == ["a", "b"]


def test_offsets_are_relative_to_the_first_request(load):
    entries, _, _ = load("form.har")
    assert entries[0].offsetMs == 0


def test_redirect_target_is_resolved_against_the_request_url():
    entry = {"request": {"url": "https://x.test/a/b"},
             "response": {"status": 302, "headers": [{"name": "Location", "value": "/c"}]}}
    assert har.redirect_target(entry) == "https://x.test/c"


@pytest.mark.parametrize("payload", [b"", b"not json", b"{}", b'{"log":{}}',
                                     b'{"log":{"entries":[]}}'])
def test_unusable_input_raises_a_clean_error(payload):
    with pytest.raises(har.HarParseError):
        har.parse(payload)


def test_bom_prefixed_har_is_accepted():
    body = b"\xef\xbb\xbf" + (Path(__file__).parent / "fixtures" / "plain.har").read_bytes()
    entries, _ = har.parse(body)
    assert len(entries) == 4


def test_entries_missing_optional_sections_do_not_raise():
    """Charles, Fiddler and mitmproxy each omit different optional fields."""
    minimal = b'{"log":{"entries":[{"request":{"url":"https://x.test/","method":"GET"}}]}}'
    entries, meta = har.parse(minimal)
    assert entries[0].status == 0 and entries[0].host == "x.test"
    assert meta["pages"] == []
