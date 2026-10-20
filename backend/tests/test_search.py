"""Field-aware filtering."""
import pytest

from app import search
from app.search import Term


def ids(graph, entries, query):
    matched, _, _ = search.search(entries, graph.index.bodies, query)
    return matched


def where(graph, entries, query):
    _, _, matches = search.search(entries, graph.index.bodies, query)
    return matches


def test_bare_terms_filter_on_the_url(load):
    entries, graph, _ = load("form.har")
    assert ids(graph, entries, "orders") == [6]


def test_terms_are_anded(load):
    entries, graph, _ = load("saml.har")
    posts = ids(graph, entries, "method:POST")
    redirects = ids(graph, entries, "method:POST status:302")
    assert set(redirects) < set(posts)


def test_cookie_value_finds_every_request_carrying_it(load):
    entries, graph, _ = load("form.har")
    found = ids(graph, entries, "cookie-value:ab12cd34")
    assert found and all(
        any("ab12cd34" in c["value"] for c in entries[i].reqCookies) for i in found
    )


def test_cookie_name_and_value_are_distinguishable(load):
    entries, graph, _ = load("form.har")
    assert ids(graph, entries, "cookie-name:sid")
    assert ids(graph, entries, "cookie-name:ab12cd34") == []
    assert ids(graph, entries, "cookie:ab12cd34")  # either half


def test_body_field_and_value(load):
    entries, graph, _ = load("saml.har")
    assert ids(graph, entries, "body-field:SAMLResponse")
    assert ids(graph, entries, "body-field:password")
    assert ids(graph, entries, "body-value:student")


def test_set_cookie_matches_responses_that_mint_cookies(load):
    entries, graph, _ = load("form.har")
    found = ids(graph, entries, "set-cookie:sid")
    assert found == [3]


def test_headers_query_and_response_body(load):
    entries, graph, _ = load("form.har")
    assert ids(graph, entries, "header-name:X-CSRF-Token") == [6]
    assert ids(graph, entries, "header-value:kP9x2Qm4")
    assert ids(graph, entries, "response-body:csrf_token")

    entries, graph, _ = load("oauth.har")
    assert ids(graph, entries, "query-name:code_challenge")
    assert ids(graph, entries, "query-value:limit") == []
    assert ids(graph, entries, "query-name:limit")


def test_status_accepts_a_class(load):
    entries, graph, _ = load("saml.har")
    assert ids(graph, entries, "status:3xx") == [
        i for i, e in enumerate(entries) if 300 <= e.status < 400
    ]
    assert ids(graph, entries, "status:302") == ids(graph, entries, "status:3xx")


def test_negation_excludes(load):
    entries, graph, _ = load("form.har")
    everything = ids(graph, entries, "")
    without = ids(graph, entries, "-type:style")
    assert set(without) < set(everything)
    assert all(entries[i].resourceType != "style" for i in without)


def test_text_searches_everywhere_at_once(load):
    entries, graph, _ = load("form.har")
    assert ids(graph, entries, "text:kP9x2Qm4")  # the CSRF token, wherever it lives


def test_quoted_values_survive_spaces():
    terms = search.parse('header-value:"text/html, application/xml"')
    assert terms == [Term("header-value", "text/html, application/xml", False)]


def test_unknown_field_is_reported(load):
    entries, graph, _ = load("form.har")
    with pytest.raises(search.SearchError) as excinfo:
        ids(graph, entries, "nope:1")
    assert "unknown field" in str(excinfo.value)


def test_a_url_term_containing_a_scheme_is_not_mistaken_for_a_field():
    assert search.parse("https://x.test/a") == [Term("url", "https://x.test/a", False)]


def test_half_typed_quotes_do_not_raise():
    assert search.parse('cookie-value:"half') == [Term("cookie-value", '"half', False)]


def test_empty_query_matches_everything(load):
    entries, graph, _ = load("saml.har")
    assert ids(graph, entries, "   ") == list(range(len(entries)))


def test_search_is_case_insensitive(load):
    entries, graph, _ = load("saml.har")
    assert ids(graph, entries, "body-field:samlresponse") == ids(
        graph, entries, "BODY-FIELD:SAMLRESPONSE"
    )


# ------------------------------------------------- where did it actually match


def test_match_locations_name_the_field_and_quote_the_text(load):
    entries, graph, _ = load("form.har")
    found = where(graph, entries, "cookie-value:ab12cd34")
    assert found, "a match must say where it was found"
    for hits in found.values():
        assert all(hit["field"] == "cookie-value" for hit in hits)
        assert all("ab12cd34" in hit["snippet"] for hit in hits)
        assert all(hit["match"] for hit in hits)


def test_response_body_matches_come_back_with_a_snippet(load):
    entries, graph, _ = load("form.har")
    found = where(graph, entries, "response-body:csrf_token")
    assert found
    snippet = next(iter(found.values()))[0]["snippet"]
    assert "csrf_token" in snippet
    # a snippet is a window, not the whole body
    assert len(snippet) < 200


def test_text_search_reports_which_field_it_hit(load):
    entries, graph, _ = load("form.har")
    found = where(graph, entries, "text:kP9x2Qm4")
    assert found
    fields = {hit["field"] for hits in found.values() for hit in hits}
    # the CSRF token lives in a header, a body field and a response body
    assert fields & {"header-value", "body-value", "response-body"}


def test_snippets_preserve_original_case(load):
    entries, graph, _ = load("saml.har")
    found = where(graph, entries, "body-field:samlresponse")
    assert found
    assert any(
        "SAMLResponse" in hit["snippet"] for hits in found.values() for hit in hits
    )


def test_negated_terms_report_no_location(load):
    entries, graph, _ = load("form.har")
    found = where(graph, entries, "-type:style")
    assert found == {}
