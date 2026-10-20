"""Regenerate the synthetic HAR fixtures.

These encode the flows and the regression traps the engine must keep handling.
The real-world capture is deliberately NOT vendored here: it contains live
credentials, so tests that need it read it from the project root and skip when
it is absent.
"""
from __future__ import annotations

import json
from pathlib import Path

HERE = Path(__file__).parent / "fixtures"


def entry(method, url, status, *, req=None, resp=None, cookies=None, set_cookies=None,
          body="", mime="text/html", post=None, encoding=None, started="2026-10-20T10:00:00.000+02:00"):
    query = [
        {"name": k, "value": v}
        for k, v in (kv.split("=", 1) for kv in (url.split("?", 1)[1].split("&") if "?" in url else []) if "=" in kv)
    ]
    headers = list(resp or [])
    resp_cookies = []
    for name, value in (set_cookies or []):
        headers.append({"name": "Set-Cookie", "value": f"{name}={value}; Path=/; HttpOnly"})
        resp_cookies.append({"name": name, "value": value})
    content = {"size": len(body), "mimeType": mime, "text": body}
    if encoding:
        content["encoding"] = encoding
    return {
        "startedDateTime": started,
        "time": 12,
        "request": {
            "method": method, "url": url, "httpVersion": "HTTP/2",
            "headers": list(req or []),
            "cookies": [{"name": n, "value": v} for n, v in (cookies or [])],
            "queryString": query, "headersSize": -1, "bodySize": -1,
            **({"postData": post} if post else {}),
        },
        "response": {
            "status": status, "statusText": "", "httpVersion": "HTTP/2",
            "headers": headers, "cookies": resp_cookies,
            "content": content, "redirectURL": "", "headersSize": -1, "bodySize": -1,
        },
        "cache": {},
        "timings": {"blocked": 0, "dns": 0, "ssl": 0, "connect": 0, "send": 0, "wait": 6, "receive": 6},
    }


def form_post(pairs):
    text = "&".join(f"{k}={v}" for k, v in pairs)
    return {
        "mimeType": "application/x-www-form-urlencoded",
        "text": text,
        "params": [{"name": k, "value": v} for k, v in pairs],
    }


def write(name, entries, creator="synthetic"):
    HERE.mkdir(parents=True, exist_ok=True)
    doc = {"log": {"version": "1.2", "creator": {"name": creator, "version": "1"},
                   "pages": [], "entries": entries}}
    (HERE / name).write_text(json.dumps(doc, indent=1))
    return HERE / name


# --------------------------------------------- 1. OAuth2 + PKCE + JWT, no cookies
JWT = ("eyJhbGciOiJSUzI1NiIsImtpZCI6ImFiYzEyMyJ9.eyJzdWIiOiJ1c2VyLTQyIiwiZXhwIjoxOTAwMDAwMDAwfQ"
       ".SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c")
CHALLENGE = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
CODE = "SplxlOBeZQQYbYS6WxSbIA-auth-code"
STATE = "xyzzy-state-9f3a1"
AUTHZ = (f"https://id.example.com/authorize?client_id=webapp&code_challenge={CHALLENGE}"
         f"&state={STATE}&redirect_uri=https://app.example.com/cb")

write("oauth.har", [
    entry("GET", "https://app.example.com/", 200, body='<a href="/login">login</a>'),
    entry("GET", "https://app.example.com/login", 200,
          req=[{"name": "Referer", "value": "https://app.example.com/"}],
          body=f'location="{AUTHZ}"'),
    entry("GET", AUTHZ, 200,
          req=[{"name": "Referer", "value": "https://app.example.com/login"}],
          body='<form method="post" action="/authorize/submit">'
               '<input name=username><input name=password></form>'),
    entry("POST", "https://id.example.com/authorize/submit", 302,
          req=[{"name": "Referer", "value": AUTHZ}],
          post=form_post([("username", "alice"), ("password", "hunter2ZZ")]),
          resp=[{"name": "Location",
                 "value": f"https://app.example.com/cb?code={CODE}&state={STATE}"}]),
    entry("GET", f"https://app.example.com/cb?code={CODE}&state={STATE}", 200,
          body='<script>fetch("/token")</script>'),
    entry("POST", "https://id.example.com/oauth/token", 200, mime="application/json",
          post=form_post([("grant_type", "authorization_code"), ("code", CODE),
                          ("code_verifier", "dBjftJeZ4CVPmB92K27uhbUJU1p1r_wW1gFWFOEjXk")]),
          body=json.dumps({"access_token": JWT, "token_type": "Bearer", "expires_in": 3600})),
    entry("GET", "https://cdn.example.com/app.js", 200, mime="application/javascript",
          body="console.log(1)"),
    entry("GET", "https://api.example.com/v1/me", 200, mime="application/json",
          req=[{"name": "Authorization", "value": "Bearer " + JWT}], body='{"id":"user-42"}'),
    entry("GET", "https://api.example.com/v1/orders?limit=50", 200, mime="application/json",
          req=[{"name": "Authorization", "value": "Bearer " + JWT},
               {"name": "X-Requested-With", "value": "XMLHttpRequest"}], body='{"orders":[]}'),
])

# ------------------------------------- 2. classic form login + CSRF + session cookie
CSRF = "kP9x2Qm4ZvLb7Rt1Wy8Nc3Hs6Jd0Af5G"
SID = "s%3Aab12cd34ef56gh78ij90kl12mn34op56"

write("form.har", [
    entry("GET", "https://shop.local/", 200, body='<a href="/login">in</a>'),
    entry("GET", "https://shop.local/login", 200,
          req=[{"name": "Referer", "value": "https://shop.local/"}],
          body=f'<form action="/session" method=post><input name="csrf_token" value="{CSRF}">'
               "<input name=email><input name=password></form>"),
    entry("GET", "https://shop.local/style.css", 200, mime="text/css",
          req=[{"name": "Referer", "value": "https://shop.local/login"}], body="body{}"),
    entry("POST", "https://shop.local/session", 302,
          req=[{"name": "Referer", "value": "https://shop.local/login"}],
          post=form_post([("csrf_token", CSRF), ("email", "a@b.c"), ("password", "pw")]),
          resp=[{"name": "Location", "value": "/dashboard"}], set_cookies=[("sid", SID)]),
    entry("GET", "https://shop.local/dashboard", 200, cookies=[("sid", SID)],
          body='<script src="/a.js"></script>'),
    entry("GET", "https://shop.local/a.js", 200, mime="application/javascript",
          cookies=[("sid", SID)],
          req=[{"name": "Referer", "value": "https://shop.local/dashboard"}],
          body=f'fetch("/api/orders",{{headers:{{"X-CSRF-Token":"{CSRF}"}}}})'),
    entry("GET", "https://shop.local/api/orders", 200, mime="application/json",
          cookies=[("sid", SID)],
          req=[{"name": "Referer", "value": "https://shop.local/dashboard"},
               {"name": "X-CSRF-Token", "value": CSRF}], body="[]"),
])

# ---------------------------------------------------------- 3. no auth whatsoever
write("plain.har", [
    entry("GET", "https://blog.local/", 200, body='<link href="/s.css"><img src="/hero.png">'),
    entry("GET", "https://blog.local/s.css", 200, mime="text/css",
          req=[{"name": "Referer", "value": "https://blog.local/"}], body="b{}"),
    entry("GET", "https://blog.local/hero.png", 200, mime="image/png",
          req=[{"name": "Referer", "value": "https://blog.local/"}],
          body="iVBORw0KGgo=", encoding="base64"),
    entry("GET", "https://blog.local/post/42", 200,
          req=[{"name": "Referer", "value": "https://blog.local/"}], body="<p>hi</p>"),
])

# -------------------- 4. SAML POST binding -- carries the three regression traps
SAML_RESPONSE = ("PHNhbWxwOlJlc3BvbnNlIHhtbG5zOnNhbWxwPSJ1cm46b2FzaXM6bmFtZXM6dGM6U0FNTDoyLjA6"
                 "cHJvdG9jb2wiIElEPSJfYjQ3ZmMzOTkiPjxzYW1sOkFzc2VydGlvbj48L3NhbWw6QXNzZXJ0aW9u"
                 "Pjwvc2FtbHA6UmVzcG9uc2U+")
SESSION_EARLY = "ASPSESS-aaaaaaaaaaaaaaaaaaaaaaaa"
SESSION_ROTATED = "ASPSESS-bbbbbbbbbbbbbbbbbbbbbbbb"
#: A value no response in this capture ever set -- it was already in the browser
#: when recording started. Extremely common, and the reason the cookie-name
#: fallback exists.
SESSION_PREEXISTING = "ASPSESS-cccccccccccccccccccccccc"
#: Set once at the very start and never rotated, then sent by the final request.
#: This is the shortcut that defeats shortest-path: one weight-1 cookie edge
#: spanning the entire capture.
AUTH_PROVIDER = "provider-SAMLv2-9f3a1b7c4d2e8f06"
IDP_SESSION = "shib-2c6c98f7872182091f2d1b544c5029c6"
TICKET = "ST-414-WhilU-blIDg9RW-blPhwO0TbOjo-cas71"

write("saml.har", [
    # 0: the app sets a long-lived session cookie very early. This is trap #2: a
    # weight-1 cookie edge from here straight to the final request, which a
    # shortest-path spine would take, skipping the whole SSO flow.
    entry("GET", "https://app.example.org/portal/Login.aspx", 200,
          set_cookies=[("ASPSESSION", SESSION_EARLY), ("AuthProvider", AUTH_PROVIDER)],
          body='<a href="/saml/start">sign in</a>'),
    entry("GET", "https://app.example.org/saml/start", 200,
          req=[{"name": "Referer", "value": "https://app.example.org/portal/Login.aspx"}],
          cookies=[("ASPSESSION", SESSION_EARLY)],
          body='<form action="https://idp.example.org/idp/SSO" method=post>'
               '<input name="SAMLRequest" value="PHNhbWxwOkF1dGhuUmVxdWVzdC8+"></form>'),
    # 2: carries an ASPSESSION value that no captured response ever set, so only
    # the cookie *name* can be attributed. Mirrors a cookie already in the browser.
    entry("GET", "https://app.example.org/portal/ping.js", 200, mime="application/javascript",
          cookies=[("ASPSESSION", SESSION_PREEXISTING)],
          req=[{"name": "Referer", "value": "https://app.example.org/saml/start"}],
          body="void 0"),
    entry("POST", "https://idp.example.org/idp/SSO", 200,
          post=form_post([("SAMLRequest", "PHNhbWxwOkF1dGhuUmVxdWVzdC8+")]),
          body='<form action="https://cas.example.org/cas/login" method=post>'
               "<input name=username><input name=password></form>"),
    # 3: credentials. The ticket comes back in a Location header.
    entry("POST", "https://cas.example.org/cas/login", 302,
          req=[{"name": "Referer", "value": "https://idp.example.org/idp/SSO"}],
          post=form_post([("username", "student"), ("password", "s3cr3t-pw")]),
          resp=[{"name": "Location",
                 "value": f"https://idp.example.org/idp/Authn/External?ticket={TICKET}"}]),
    entry("GET", f"https://idp.example.org/idp/Authn/External?ticket={TICKET}", 302,
          resp=[{"name": "Location", "value": "/idp/SSO?execution=e1s2"}],
          set_cookies=[("shib_idp_session", IDP_SESSION)]),
    # 5: trap #1 -- aborted request (status 0) with an EMPTY mimeType whose body
    # carries the SAMLResponse. Gating all bodies on a textual mime silently
    # destroys the most important edge in the whole chain.
    entry("GET", "https://idp.example.org/idp/SSO?execution=e1s2", 0, mime="",
          cookies=[("shib_idp_session", IDP_SESSION)],
          body='<form action="https://app.example.org/portal/Login.aspx" method=post>'
               f'<input name="SAMLResponse" value="{SAML_RESPONSE}"></form>'),
    # 6: trap #3 -- the session cookie is re-issued here, so a later request
    # carrying the new value must resolve to THIS setter, not to entry 0.
    entry("POST", "https://app.example.org/portal/Login.aspx", 302,
          post=form_post([("SAMLResponse", SAML_RESPONSE)]),
          cookies=[("ASPSESSION", SESSION_EARLY)],
          resp=[{"name": "Location", "value": "/portal/Default.aspx"}],
          set_cookies=[("ASPSESSION", SESSION_ROTATED)]),
    entry("GET", "https://app.example.org/portal/Default.aspx", 200,
          cookies=[("ASPSESSION", SESSION_ROTATED), ("AuthProvider", AUTH_PROVIDER)],
          body='<iframe src="/portal/Agenda.aspx?id=190"></iframe>'),
    entry("GET", "https://app.example.org/portal/Agenda.aspx?id=190", 200,
          cookies=[("ASPSESSION", SESSION_ROTATED), ("AuthProvider", AUTH_PROVIDER)],
          req=[{"name": "Referer", "value": "https://app.example.org/portal/Default.aspx"}],
          body="<h1>agenda</h1>"),
    # A POST with no body at all. The browser still sends "Content-Length: 0";
    # curl does not unless told to, and servers that require it answer 411.
    entry("POST", "https://app.example.org/portal/Ping.aspx", 200,
          cookies=[("ASPSESSION", SESSION_ROTATED)],
          req=[{"name": "Content-Length", "value": "0"},
               {"name": "Referer", "value": "https://app.example.org/portal/Agenda.aspx?id=190"}],
          body="ok"),
])

# ------------------------------- 5. Chrome-style export: _initiator, _resourceType
chrome = [
    entry("GET", "https://spa.example.com/", 200, body='<script src="/bundle.js"></script>'),
    entry("GET", "https://spa.example.com/bundle.js", 200, mime="application/javascript",
          body='fetch("/api/session")'),
    entry("GET", "https://spa.example.com/api/session", 200, mime="application/json",
          body='{"ok":true}'),
]
chrome[1]["_initiator"] = {"type": "parser", "url": "https://spa.example.com/"}
chrome[1]["_resourceType"] = "script"
chrome[2]["_initiator"] = {"type": "script", "url": "https://spa.example.com/bundle.js"}
chrome[2]["_resourceType"] = "fetch"
write("chrome.har", chrome, creator="WebInspector")

print("wrote:", ", ".join(sorted(p.name for p in HERE.glob("*.har"))))
