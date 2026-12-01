import json
import threading
import urllib.error
import urllib.request

import pytest

from runbook_agent.cli import main
from runbook_agent.http_transport import make_http_server
from runbook_agent.server import RunbookServer

RUNBOOK = "# Cache\n\n1. Look\n\n```bash\necho looking\n```\n"


@pytest.fixture
def make(tmp_path):
    (tmp_path / "cache.md").write_text(RUNBOOK)
    started = []

    def _make(token=None, execute=False):
        httpd = make_http_server(RunbookServer(tmp_path, execute=execute), "127.0.0.1", 0, token)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        started.append(httpd)
        return f"http://127.0.0.1:{httpd.server_address[1]}"

    yield _make
    for h in started:
        h.shutdown()
        h.server_close()


def post(url, body, headers=None, raw=None):
    data = raw if raw is not None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, headers=headers or {}, method="POST")
    try:
        with urllib.request.urlopen(req) as r:
            text = r.read()
            return r.status, json.loads(text) if text else None
    except urllib.error.HTTPError as e:
        text = e.read()
        return e.code, json.loads(text) if text else None


def test_tools_list_and_call(make):
    base = make(execute=True)
    status, reply = post(base + "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert status == 200
    assert {t["name"] for t in reply["result"]["tools"]} == {"list_runbooks", "get_runbook", "run_step"}
    call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": "run_step", "arguments": {"runbook": "cache.md", "step": 1}}}
    status, reply = post(base + "/mcp", call)
    payload = json.loads(reply["result"]["content"][0]["text"])
    assert status == 200 and payload["status"] == "ran"
    assert "looking" in payload["commands"][0]["output"]


def test_notification_gets_202(make):
    status, body = post(make() + "/mcp", {"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert (status, body) == (202, None)


def test_bad_requests(make):
    base = make()
    assert post(base + "/mcp", None, raw=b"{nope")[0] == 400
    assert post(base + "/mcp", [1, 2])[0] == 400
    assert post(base + "/other", {"id": 1})[0] == 404
    req = urllib.request.Request(base + "/mcp")
    with pytest.raises(urllib.error.HTTPError) as exc:
        urllib.request.urlopen(req)
    assert exc.value.code == 405


def test_foreign_origin_rejected(make):
    base = make()
    msg = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    assert post(base + "/mcp", msg, {"Origin": "https://evil.example"})[0] == 403
    assert post(base + "/mcp", msg, {"Origin": "http://localhost:3000"})[0] == 200


def test_bearer_token(make):
    base = make(token="s3cret")
    msg = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    assert post(base + "/mcp", msg)[0] == 401
    assert post(base + "/mcp", msg, {"Authorization": "Bearer wrong"})[0] == 401
    assert post(base + "/mcp", msg, {"Authorization": "Bearer s3cret"})[0] == 200


def test_non_loopback_host_requires_token(tmp_path):
    with pytest.raises(SystemExit) as exc:
        main(["serve", str(tmp_path), "--http", "0", "--host", "0.0.0.0"])
    assert "--token" in str(exc.value)
