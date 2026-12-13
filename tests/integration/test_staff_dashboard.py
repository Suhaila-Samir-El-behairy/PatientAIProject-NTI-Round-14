"""Staff dashboard: the static page, its security headers and the audit endpoint it reads."""
import re

from apps.web import __file__ as web_init
from tests.integration.test_staff_rbac import as_, client, emergency, staff  # noqa: F401  (fixtures)


def test_page_is_public_but_holds_no_data(client):  # noqa: F811
    r = client.get("/staff")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    assert "PatientAI Staff" in r.text
    assert "Ahmed" not in r.text and "X-Staff-Key" in r.text   # explains the header, shows no data


def test_page_security_headers(client):  # noqa: F811
    for path in ("/staff", "/staff/staff.js", "/staff/staff.css"):
        h = client.get(path).headers
        csp = h["content-security-policy"]
        assert "frame-ancestors 'none'" in csp and "script-src 'self'" in csp and "unsafe-inline" not in csp
        assert h["referrer-policy"] == "no-referrer"
        assert h["cache-control"] == "no-store"
        assert h["x-content-type-options"] == "nosniff"


def test_assets_are_allow_listed(client):  # noqa: F811
    assert client.get("/staff/staff.js").headers["content-type"].startswith("text/javascript")
    assert client.get("/staff/staff.css").headers["content-type"].startswith("text/css")
    for bad in ("voice.html", "..%2Fapi%2Fmain.py", "__init__.py"):
        assert client.get(f"/staff/{bad}").status_code == 404


def test_page_has_no_inline_code_and_never_uses_innerhtml():
    folder = web_init.rsplit("/", 1)[0]
    html = open(f"{folder}/staff.html", encoding="utf-8").read()
    js = open(f"{folder}/staff.js", encoding="utf-8").read()
    assert not re.search(r"<script(?![^>]*\bsrc=)", html)    # CSP blocks inline scripts anyway
    assert not re.search(r"\son\w+=", html)                   # no inline handlers
    assert "<style" not in html
    assert "innerHTML" not in js and "insertAdjacentHTML" not in js and "eval(" not in js
    assert "sessionStorage" in js and "localStorage" not in js


def test_audit_shows_chain_newest_first_without_pii(client, staff):  # noqa: F811
    emergency(client)
    client.get("/admin/patients/P0001/export", headers=as_(staff["sara"]))
    r = client.get("/admin/audit?limit=3", headers=as_(staff["root"]))
    assert r.status_code == 200
    body = r.json()
    assert body["verified"] is True
    assert body["total"] >= len(body["entries"]) == 3
    assert body["entries"][0]["actor"] == "staff:it.admin"           # this very call, newest first
    stamps = [e["ts"] for e in body["entries"]]
    assert stamps == sorted(stamps, reverse=True)
    assert set(body["entries"][0]) == {"ts", "actor", "action", "agent", "tool", "input_hash",
                                       "output_hash", "prev_hash", "entry_hash"}
    assert "Ahmed" not in r.text and "0100" not in r.text


def test_audit_reports_a_broken_chain(client, staff):  # noqa: F811
    audit = client.orch.repo.audit
    client.get("/admin/me", headers=as_(staff["root"]))
    first = audit._entries[0]
    audit._entries[0] = type(first)(**{**first.__dict__, "action": "tampered"})
    assert client.get("/admin/audit", headers=as_(staff["root"])).json()["verified"] is False


def test_audit_limit_is_bounded(client, staff):  # noqa: F811
    assert client.get("/admin/audit?limit=0", headers=as_(staff["root"])).status_code == 422
    assert client.get("/admin/audit?limit=5000", headers=as_(staff["root"])).status_code == 422
