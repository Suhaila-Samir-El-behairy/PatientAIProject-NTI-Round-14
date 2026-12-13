"""Per-user staff tokens, roles and audit (replaces the single shared staff key)."""
import json
import os
import re

import pytest
from fastapi.testclient import TestClient

from apps.agents.shared.config import get_settings
from apps.api.deps import get_orchestrator, get_pager, get_session_store
from apps.api.main import app
from apps.api.middleware.auth import MAX_FAILURES_PER_MINUTE, StaffDirectory, hash_token
from scripts import staff_users


def add_user(capsys, *args) -> str:
    """Create a user with the real management script; return the token it prints once."""
    assert staff_users.main(["--file", get_settings().staff_users_path, "add", *args]) == 0
    return re.search(r"\n\n(\S+)\n", capsys.readouterr().out).group(1)


@pytest.fixture
def staff(capsys):
    return {
        "amira": add_user(capsys, "dr.amira", "clinician", "--contact", "D011"),
        "karim": add_user(capsys, "dr.karim", "clinician", "--contact", "D012"),
        "sara": add_user(capsys, "sara", "reception"),
        "root": add_user(capsys, "it.admin", "admin"),
    }


@pytest.fixture
def client(make_orchestrator, store, pager, monkeypatch):
    monkeypatch.setattr(get_settings(), "staff_api_key", "")      # per-user tokens only
    orch = make_orchestrator(sla_seconds=5.0)
    app.dependency_overrides.update({get_orchestrator: lambda: orch, get_session_store: lambda: store,
                                     get_pager: lambda: pager})
    with TestClient(app) as c:
        c.orch = orch
        yield c
    app.dependency_overrides.clear()


def as_(token):
    return {"X-Staff-Key": token}


def emergency(client) -> str:
    r = client.post("/chat", json={"text": "my father passed out and is not responding", "language": "en"})
    return r.json()["escalation"]["page_id"]


# --------------------------------------------------------------------------- #
def test_token_file_stores_only_hashes(staff):
    raw = open(get_settings().staff_users_path, encoding="utf-8").read()
    assert all(token not in raw for token in staff.values())
    assert hash_token(staff["sara"]) in raw
    assert oct(os.stat(get_settings().staff_users_path).st_mode & 0o777) == "0o600"


def test_whoami(client, staff):
    me = client.get("/admin/me", headers=as_(staff["amira"])).json()
    assert me["name"] == "dr.amira" and me["role"] == "clinician" and me["contact_id"] == "D011"
    assert "patients:rights" not in me["permissions"]


def test_disabled_when_no_users_and_no_key(client, tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "staff_users_path", str(tmp_path / "none.json"))
    assert client.get("/pages").status_code == 403


def test_wrong_or_missing_token(client, staff):
    assert client.get("/pages").status_code == 401
    assert client.get("/pages", headers=as_("nope")).status_code == 401


@pytest.mark.parametrize("who,method,path,allowed", [
    ("amira", "get", "/pages", True),
    ("amira", "get", "/admin/sessions", True),
    ("amira", "get", "/admin/patients/P0001/export", False),
    ("amira", "get", "/admin/sms/outbox", False),
    ("amira", "get", "/admin/staff", False),
    ("sara", "get", "/pages", True),
    ("sara", "get", "/admin/patients/P0001/export", True),
    ("sara", "post", "/admin/patients/P0001/consent/withdraw", True),
    ("sara", "get", "/admin/sms/outbox", False),
    ("root", "get", "/admin/sms/outbox", True),
    ("root", "get", "/admin/staff", True),
    ("amira", "get", "/admin/audit", False),
    ("sara", "get", "/admin/audit", False),
    ("root", "get", "/admin/audit", True),
])
def test_role_permissions(client, staff, who, method, path, allowed):
    r = getattr(client, method)(path, headers=as_(staff[who]))
    assert (r.status_code != 403) is allowed, (r.status_code, r.text)


def test_staff_list_never_shows_hashes(client, staff):
    body = client.get("/admin/staff", headers=as_(staff["root"])).text
    assert "sha256" not in body and "dr.amira" in body


def test_clinician_acks_only_as_themselves(client, staff, store):
    page_id = emergency(client)
    # Dr. Karim may not acknowledge on behalf of Dr. Amira
    assert client.post(f"/pages/{page_id}/ack", json={"contact_id": "D011"},
                       headers=as_(staff["karim"])).status_code == 403
    # reception can see the page but not acknowledge it
    assert client.post(f"/pages/{page_id}/ack", headers=as_(staff["sara"])).status_code == 403
    # Dr. Amira acknowledges with no body: her roster id is used
    r = client.post(f"/pages/{page_id}/ack", headers=as_(staff["amira"]))
    assert r.status_code == 200 and r.json()["status"] == "acknowledged"


def test_admin_may_ack_for_a_contact(client, staff):
    page_id = emergency(client)
    r = client.post(f"/pages/{page_id}/ack", json={"contact_id": "D012"}, headers=as_(staff["root"]))
    assert r.status_code == 200


def test_every_staff_call_is_audited_by_name(client, staff):
    audit = client.orch.repo.audit
    client.get("/admin/patients/P0001/export", headers=as_(staff["sara"]))
    client.get("/admin/patients/P0001/export", headers=as_(staff["amira"]))
    by = [(e.actor, e.action) for e in audit.entries]
    assert ("staff:sara", "staff_access") in by and ("staff:sara", "export_patient") in by
    assert ("staff:dr.amira", "staff_access_denied") in by
    assert not any(a == "export_patient" and actor == "staff:dr.amira" for actor, a in by)
    assert audit.verify()


def test_rotate_and_disable_take_effect_without_restart(client, staff, capsys):
    path = get_settings().staff_users_path
    assert client.get("/pages", headers=as_(staff["sara"])).status_code == 200
    staff_users.main(["--file", path, "rotate", "sara"])
    new = re.search(r"\n\n(\S+)\n", capsys.readouterr().out).group(1)
    assert client.get("/pages", headers=as_(staff["sara"])).status_code == 401
    assert client.get("/pages", headers=as_(new)).status_code == 200
    staff_users.main(["--file", path, "disable", "sara"])
    assert client.get("/pages", headers=as_(new)).status_code == 401


def test_failed_logins_are_throttled(client, staff):
    for _ in range(MAX_FAILURES_PER_MINUTE):
        assert client.get("/pages", headers=as_("guess")).status_code == 401
    assert client.get("/pages", headers=as_("guess")).status_code == 429
    assert client.get("/pages", headers=as_(staff["root"])).status_code == 429   # locked for the minute


def test_break_glass_key_still_admin(client, staff, monkeypatch):
    monkeypatch.setattr(get_settings(), "staff_api_key", "glass")
    assert client.get("/admin/me", headers=as_("glass")).json()["name"] == "break-glass"


def test_directory_rejects_bad_files():
    with pytest.raises(ValueError, match="unknown role"):
        StaffDirectory([{"name": "x", "role": "god", "token_hash": "sha256:00"}])
    with pytest.raises(ValueError, match="duplicate"):
        StaffDirectory([{"name": "x", "role": "admin", "token_hash": "sha256:0"}] * 2)
    with pytest.raises(ValueError, match="token_hash"):
        StaffDirectory([{"name": "x", "role": "admin"}])


def test_script_refuses_duplicates_and_bad_names(staff):
    path = get_settings().staff_users_path
    with pytest.raises(SystemExit):
        staff_users.main(["--file", path, "add", "sara", "reception"])
    with pytest.raises(SystemExit):
        staff_users.main(["--file", path, "add", "Bad Name!", "reception"])
    assert len(json.load(open(path))["users"]) == 4
