"""Tests for the desktop bridge while leaving the Server Edition ASGI app separate."""
from importlib import import_module
import subprocess
import sys

from fastapi.testclient import TestClient
import pytest

from arena import api, db
from desktop.guest import supervisor
from test_integration import ORIGIN, api_client


def config(**extra):
    return {"key":"X"*43,"origin":"http://127.0.0.1:5444","port":5445,
            "parallel":2,"builds":1,"matches":2,"bots":8,"providers":{}} | extra


def test_guest_configuration():
    assert supervisor.options(config())["parallel"]==2
    for overrides in (
        {"key":"short"}, {"origin":"https://example.org"}, {"port":65536}, {"parallel":9}, {"builds":4},
        {"providers":{"mock":{"kind":"openai","key":"test","url":"http://example.org/v1"}}},
        {"providers":{"mock":{"kind":"anthropic","key":"test","url":"https://user@example.org"}}},
    ):
        with pytest.raises(ValueError):
            supervisor.options(config(**overrides))


def test_desktop_uses_own_bridge_and_normal_admin_session(api_client,monkeypatch,tmp_path):
    server,_=api_client
    monkeypatch.setenv("ARENA_DESKTOP_BRIDGE","C"*43)
    monkeypatch.setenv("ARENA_DESKTOP_PASSWORD","a unique test-only passphrase")
    monkeypatch.setenv("ARENA_DESKTOP_TOTP","JBSWY3DPEHPK3PXP")
    monkeypatch.setenv("ARENA_WORKER_KEY","W"*43)
    subprocess.run([sys.executable,"-m","desktop.guest.provision"],check=True,capture_output=True)
    try:
        web=import_module("desktop.guest.web")
        monkeypatch.setattr(web,"WEB",tmp_path)
        (tmp_path/"index.html").write_text("<html><head></head><body>Shared Arena</body></html>")
        with db.connect() as conn:
            assert conn.execute("SELECT totp_required FROM admin_user WHERE id='desktop-admin'").fetchone()["totp_required"]
            assert conn.execute("SELECT enabled FROM worker WHERE id='desktop-node'").fetchone()["enabled"]
        client=TestClient(web.app)
        assert client.get("/healthz").status_code==403
        assert client.get("/healthz",headers={"X-Arena-Desktop":"C"*43}).json()["status"]=="ok"
        assert client.post("/__desktop/sign-in").status_code==403
        assert client.post("/__desktop/sign-in",headers={"X-Arena-Desktop":"C"*43,"Origin":"http://wrong.example"}).status_code==403
        reply=client.post("/__desktop/sign-in",headers={"X-Arena-Desktop":"C"*43,"Origin":ORIGIN})
        assert reply.status_code==200 and "HttpOnly" in reply.headers["set-cookie"]
        assert client.get("/api/admin/state",headers={"X-Arena-Desktop":"C"*43}).json()["actor"]=="desktop-admin"
        assert 'content="desktop"' in client.get("/admin",headers={"X-Arena-Desktop":"C"*43}).text
        assert server.get("/healthz").status_code==200
        assert all(route.path!="/__desktop/sign-in" for route in api.app.routes)
    finally:
        sys.modules.pop("desktop.guest.web",None)
