import json
import socket
import threading
from types import SimpleNamespace

import pytest

from bottomside.admin_server import AdminServer, AdminService
from vehicle.admin_client import AdminClient


class Recorder:
    def __init__(self, stdout="active", code=0):
        self.calls, self.stdout, self.code = [], stdout, code

    def __call__(self, command):
        self.calls.append(command)
        return SimpleNamespace(returncode=self.code, stdout=self.stdout, stderr="boom")


def make(**kw):
    rec = kw.pop("runner", Recorder())
    svc = AdminService("secret", {"bridge": "mavproxy.service"}, runner=rec,
                       scheduler=lambda fn: fn(), auth_fail_delay=0, **kw)
    return svc, rec


def req(command, token="secret", **args):
    return {"token": token, "command": command, "args": args}


def test_requires_token():
    with pytest.raises(ValueError):
        AdminService("")


def test_bad_token_rejected_and_nothing_run():
    svc, rec = make()
    assert svc.handle(req("reboot", token="nope")) == {"ok": False, "error": "unauthorized"}
    assert rec.calls == []


def test_whitelist_enforced():
    svc, rec = make()
    out = svc.handle(req("restart_service", service="ssh; rm -rf /"))
    assert not out["ok"] and rec.calls == []
    out = svc.handle(req("restart_service", service="bridge"))
    assert out["ok"] and rec.calls == [["systemctl", "restart", "mavproxy.service"]]


def test_restart_failure_reported():
    svc, _ = make(runner=Recorder(code=1))
    assert not svc.handle(req("restart_service", service="bridge"))["ok"]


def test_power_commands():
    svc, rec = make()
    assert svc.handle(req("power_off"))["ok"]
    assert svc.handle(req("reboot"))["ok"]
    assert rec.calls == [["systemctl", "poweroff"], ["systemctl", "reboot"]]


def test_status_and_sudo_and_dry_run():
    svc, rec = make(use_sudo=True)
    result = svc.handle(req("status"))["result"]
    assert result["services"] == {"bridge": "active"}
    assert rec.calls[0][:2] == ["sudo", "-n"]
    dry = AdminService("secret", {"bridge": "x.service"}, dry_run=True,
                       scheduler=lambda fn: fn(), auth_fail_delay=0)
    assert dry.handle(req("reboot"))["ok"]


def test_unknown_command_and_garbage():
    svc, _ = make()
    assert not svc.handle(req("format_disk"))["ok"]
    assert not svc.handle("garbage")["ok"]


def test_client_server_over_real_socket():
    svc, rec = make()
    server = AdminServer(("127.0.0.1", 0), svc)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    try:
        client = AdminClient("127.0.0.1", port, "secret", timeout=2)
        assert client.status()["ok"]
        assert client.restart_service("bridge")["ok"]
        assert not client.restart_service("sshd")["ok"]
        assert AdminClient("127.0.0.1", port, "wrong", timeout=2).status()["error"] == "unauthorized"
        assert not client.send("bogus")["ok"]

        with socket.create_connection(("127.0.0.1", port), timeout=2) as s:
            s.sendall(b"not json\n")
            assert json.loads(s.recv(4096))["ok"] is False
    finally:
        server.shutdown()
        server.server_close()


def test_client_reports_connection_failure():
    out = AdminClient("127.0.0.1", 1, "x", timeout=0.5).status()
    assert not out["ok"] and "connection failed" in out["error"]
