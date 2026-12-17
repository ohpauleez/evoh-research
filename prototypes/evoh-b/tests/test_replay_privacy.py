"""Both replay export sources minimize headers; no provider calls."""
import json
import copy
import importlib.util
from collections import Counter
from pathlib import Path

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


def test_sanitized_fragmented_stream_through_real_offline_gateway(tmp_path):
    from core.config import ModelRef
    from core.gateway import DEFAULT_PLUGIN_DIR, OpenCodeGatewayService, make_openai_sse_replay_body

    source = Path(__file__).resolve().parents[3] / 'scripts' / 'publication_privacy.py'
    spec = importlib.util.spec_from_file_location('publication_stream_e2e', source)
    privacy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(privacy)
    expected = 'Server: string;\npath ${REPO_ROOT}/file.txt'
    text = 'Server: string;\npath /home/example/scratch/evoh/file.txt'
    original = make_openai_sse_replay_body(text, model='mock-model')
    events = []
    for line in original.splitlines():
        if not line.startswith('data: ') or line[6:] == '[DONE]':
            continue
        event = json.loads(line[6:])
        choices = event.get('choices') or []
        if choices and choices[0].get('delta', {}).get('content') == text:
            for fragment in ('Server: str', 'ing;\npath /home/ex', 'ample/scratch/evoh/file.txt'):
                part = copy.deepcopy(event)
                part['choices'][0]['delta']['content'] = fragment
                events.append(part)
        else:
            events.append(event)
    raw = ''.join('data: ' + json.dumps(e) + '\n\n' for e in events) + 'data: [DONE]\n\n'
    body = privacy.sanitize_bytes(raw.encode(), 'http.response.txt', Counter()).decode()
    providers = {'evoh-replay': {'name': 'Offline Replay Provider',
                 'package': '@opencode/ai/providers/openai-compatible',
                 'settings': {'baseURL': 'http://127.0.0.1:1/v1', 'apiKey': 'dummy-offline'},
                 'models': {'mock-model': {'modelID': 'mock-model', 'name': 'Mock Offline'}}}}
    model = ModelRef(provider_id='evoh-replay', model_id='mock-model')
    with OpenCodeGatewayService(workspace_dir=tmp_path/'ws', state_root=tmp_path/'state',
                                model=model, plugin_path=DEFAULT_PLUGIN_DIR, plugin_mode='replay',
                                custom_providers=providers, seed_copilot=False) as client:
        client.register_replay(rule_id='public-stream', kind='generate', status=200,
                               headers={'content-type': 'text/event-stream; charset=utf-8'}, body=body, uses=1)
        result = client.generate_exact(role='publication-test', model=model, system=['Offline replay only.'],
                                       messages=[{'role': 'user', 'text': 'Return the recorded response.'}], replayed=True)
        assert result.text == expected
        assert result.replayed
