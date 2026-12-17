"""Both replay export sources minimize headers; no provider calls."""
import json

import pytest

from core.gateway import export_session_replay, load_replay_rules
from core.replay_privacy import public_response_headers


HEADERS = {"Content-Type": "text/event-stream; charset=UTF-8; account=private",
           "x-quota-snapshot-chat": "private", "X-Unknown-Future-Header": "private"}


@pytest.mark.parametrize("disk", [False, True])
def test_replay_exports_drop_sensitive_headers_from_both_sources(tmp_path, disk):
    body = 'data: {"choices": []}\n\n'

    class Client:
        def export_replay_rules(self, **kwargs):
            return [{"body": body, "headers": HEADERS, "status": 200, "uses": 1}]

        def get_captures(self, **kwargs):
            return {"captures": []}

    captures = tmp_path / "captures"
    if disk:
        captures.mkdir()
        (captures / "gateway-captures.jsonl").write_text(json.dumps({
            "kind": "http.response", "sessionID": "test", "headers": HEADERS,
            "bodyText": body, "status": 200,
        }) + "\n")
    destination = tmp_path / "replay.json"
    export_session_replay(Client(), "test", destination, capture_dir=captures if disk else None)
    rule = load_replay_rules(destination)[0]
    assert rule["headers"] == {"content-type": "text/event-stream; charset=utf-8"}
    assert rule["body"] == body and rule["status"] == 200
    assert "private" not in destination.read_text()


def test_replay_content_type_rejects_header_injection():
    with pytest.raises(ValueError):
        public_response_headers({"content-type": "text/plain\r\nX-Leak: yes"})
