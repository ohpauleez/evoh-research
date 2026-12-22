"""Public-export invariants; no real captures or provider calls."""
from collections import Counter
import importlib.util
import io
import json
import lzma
from pathlib import Path
import random
import shutil
import sys
import tarfile
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
from publication_privacy import PublicationError, normalize_paths, public_headers, sanitize_bytes, sanitize_object
from check_release_captures import CheckError, check_archive, inspect_bytes
from sanitize_release_captures import export_archive, sha256_file


class PolicyTests(unittest.TestCase):
    def test_sse_fragments_are_sanitized_only_after_reassembly(self):
        fragments = ['Server: str', 'ing;\npath /home/ex', 'ample/scratch/evoh/a\nAuthorization: PRI', 'VATE_SENTINEL\n']
        events = [{'choices': [{'index': 0, 'delta': {'content': text}}]} for text in fragments]
        events.append({'choices': [], 'usage': {'input_tokens': 77, 'output_tokens': 12}})
        raw = ''.join('data: ' + json.dumps(event) + '\n\n' for event in events) + 'data: [DONE]\n\n'
        with self.assertRaises(CheckError):
            inspect_bytes(raw.encode(), 'stream.txt', Counter())
        clean = sanitize_bytes(raw.encode(), 'stream.txt', Counter())
        inspect_bytes(clean, 'stream.txt', Counter())
        decoded = [json.loads(line[6:]) for line in clean.decode().splitlines() if line.startswith('data: ') and line[6:] != '[DONE]']
        result = ''.join(c['delta'].get('content', '') for e in decoded for c in e.get('choices', []))
        self.assertIn('Server: string;', result)
        self.assertIn('${REPO_ROOT}/a', result)
        self.assertNotIn('PRIVATE_SENTINEL', result)
        self.assertNotIn('/home/example', result)
        self.assertEqual(decoded[-1]['usage'], events[-1]['usage'])
        self.assertEqual(len(decoded), len(events))
        self.assertEqual(sanitize_bytes(clean, 'stream.txt', Counter()), clean)

    def test_native_anthropic_and_tool_argument_streams(self):
        cases = [
            [{'type': 'content_block_delta', 'index': 2, 'delta': {'type': 'text_delta', 'text': value}}
             for value in ('location: cl', 'ass com.example.Parser\n/home/ex', 'ample/a')],
            [{'choices': [{'index': 0, 'delta': {'tool_calls': [{'index': 1, 'function': {'arguments': value}}]}}]}
             for value in ('{"path":"/home/ex', 'ample/a","n":2}')],
            [{'type': 'response.output_text.delta', 'item_id': 'a', 'content_index': 0, 'delta': value}
             for value in ('path /home/ex', 'ample/a')],
        ]
        for events in cases:
            raw = ''.join('data: ' + json.dumps(e) + '\n\n' for e in events).encode()
            clean = sanitize_bytes(raw, 'stream.txt', Counter())
            inspect_bytes(clean, 'stream.txt', Counter())
            self.assertNotIn(b'/home/example', clean)
            self.assertEqual(sanitize_bytes(clean, 'stream.txt', Counter()), clean)
        audio = b'data: {"type":"response.audio.delta","delta":"YQ=="}\n\n'
        with self.assertRaises(PublicationError):
            sanitize_bytes(audio, 'stream.txt', Counter())
        with self.assertRaises(CheckError):
            inspect_bytes(audio, 'stream.txt', Counter())

    def test_sse_semantic_channels_comments_and_unsupported_scalars(self):
        cases = [
            [{'choices': [{'index': 0, 'delta': {'refusal': x}}]} for x in ('/ho', 'me/example/a')],
            [{'choices': [{'index': 0, 'delta': {'function_call': {'arguments': x}}}]} for x in ('Authori', 'zation: PRIVATE_SENTINEL')],
            [{'type': 'response.custom_tool_call_input.delta', 'item_id': 'a', 'delta': x} for x in ('/ho', 'me/example/a')],
        ]
        for records in cases:
            raw = ''.join('data: '+json.dumps(x)+'\n\n' for x in records).encode()
            clean = sanitize_bytes(raw, 'stream.txt', Counter())
            inspect_bytes(clean, 'stream.txt', Counter())
            self.assertNotIn(b'PRIVATE_SENTINEL', clean)
            self.assertNotIn(b'/home/example', clean)
        for newline in ('\n', '\r\n', '\r'):
            raw = ('\ufeff: /home/example/a'+newline+newline+'data: {"choices":[]}'+newline+newline).encode()
            clean = sanitize_bytes(raw, 'stream.txt', Counter())
            inspect_bytes(clean, 'stream.txt', Counter())
            self.assertNotIn(b'/home/example', clean)
        empty = b'data: \n\ndata: {"choices":[]}\n\n'
        clean = sanitize_bytes(empty, 'stream.txt', Counter())
        inspect_bytes(clean, 'stream.txt', Counter())
        self.assertEqual(sanitize_bytes(clean, 'stream.txt', Counter()), clean)
        scalar = b'data: "/ho"\n\ndata: "me/example/a"\n\n'
        with self.assertRaises(PublicationError):
            sanitize_bytes(scalar, 'stream.txt', Counter())
        with self.assertRaises(CheckError):
            inspect_bytes(scalar, 'stream.txt', Counter())
        with self.assertRaises(CheckError):
            inspect_bytes(b': Authorization: PRIVATE_SENTINEL\n\n', 'comment-only.txt', Counter())

    def test_summary_indices_and_gemini_thoughts_remain_separate(self):
        records = [
            {'type': 'response.reasoning_summary_text.delta', 'item_id': 'a', 'summary_index': 0, 'delta': 'first'},
            {'type': 'response.reasoning_summary_text.delta', 'item_id': 'a', 'summary_index': 1, 'delta': 'second'},
            {'candidates': [{'index': 0, 'content': {'parts': [{'text': 'thought', 'thought': True}]}}]},
            {'candidates': [{'index': 0, 'content': {'parts': [{'text': 'answer'}]}}]},
        ]
        raw = ''.join('data: '+json.dumps(x)+'\n\n' for x in records).encode()
        clean = sanitize_bytes(raw, 'stream.txt', Counter())
        inspect_bytes(clean, 'stream.txt', Counter())
        values = [json.loads(line[6:]) for line in clean.decode().splitlines() if line.startswith('data: ')]
        self.assertEqual(values[0]['delta'], 'first')
        self.assertEqual(values[1]['delta'], 'second')
        self.assertEqual(values[2]['candidates'][0]['content']['parts'][0]['text'], 'thought')
        self.assertEqual(values[3]['candidates'][0]['content']['parts'][0]['text'], 'answer')

    def test_generated_nested_captures_preserve_measurements_and_remove_private_values(self):
        rng = random.Random(20261217)
        for case in range(100):
            score = rng.random()
            content = {"score": score, "note": "A:\ntext", "path": f"/home/example/scratch/evoh/run-{case}"}
            record = {"kind": "http.response", "headers": {f"X-Future-{case}": "PRIVATE_SENTINEL",
                      "Content-Type": "application/json"}, "bodyText": json.dumps(content), "status": 200}
            layers = rng.randrange(4)
            encoded = record
            for _ in range(layers):
                encoded = json.dumps(encoded)
            raw = json.dumps({"body": encoded, "cost": 0.125}).encode()
            clean = sanitize_bytes(raw, 'capture.json', Counter())
            inspect_bytes(clean, 'capture.json', Counter())
            self.assertNotIn(b'PRIVATE_SENTINEL', clean)
            self.assertNotIn(b'/home/example', clean)
            result = json.loads(clean)
            self.assertEqual(result['cost'], 0.125)
            decoded = result['body']
            for _ in range(layers):
                decoded = json.loads(decoded)
            observed = json.loads(decoded['bodyText'])
            self.assertEqual((observed['score'], observed['note']), (score, 'A:\ntext'))
            self.assertEqual(sanitize_bytes(clean, 'capture.json', Counter()), clean)

    def test_standalone_prototypes_conform_to_export_header_policy(self):
        for prototype in ("evoh-a", "evoh-b"):
            source = SCRIPTS.parent / "prototypes" / prototype / "core" / "replay_privacy.py"
            spec = importlib.util.spec_from_file_location(prototype.replace("-", "_"), source)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            for content_type in ("application/json", "text/event-stream; charset=UTF-8; private=discard", "text/plain"):
                headers = {"Content-Type": content_type, "X-New-Private": "discard", "Authorization": "discard"}
                self.assertEqual(module.public_response_headers(headers), public_headers(headers))

    def test_unknown_headers_and_account_data_are_removed(self):
        headers = {"Content-Type": "Text/Event-Stream; charset=UTF-8; account=private",
                   "X-Quota-Snapshot-Chat": "private", "X-Copilot-Api-Exp-Assignment-Context": "private",
                   "Authorization": "private", "X-Future-Private-Header": "private"}
        self.assertEqual(public_headers(headers), {"content-type": "text/event-stream; charset=utf-8"})
        for value in [42, {"content-type": "text/plain\r\nX-Leak: yes"},
                      [["Content-Type", "text/plain"], ["content-type", "text/plain"]]]:
            with self.assertRaises(PublicationError):
                public_headers(value)

    def test_application_run_headers_and_tool_type_signatures_are_not_http(self):
        rows = [{"run_id": "r1", "label": "base1", "ok": True, "delivered": True,
                 "steps": 3, "t0_mandatory_passed": True, "wall_seconds": 1.25, "forbidden_edit_flags": []}]
        raw = json.dumps({"headers": rows}).encode()
        self.assertEqual(sanitize_bytes(raw, 'tool-result.json', Counter()), raw)
        inspect_bytes(raw, 'tool-result.json', Counter())
        raw = json.dumps({"kind": "http.response", "headers": rows}).encode()
        with self.assertRaises(PublicationError):
            sanitize_bytes(raw, 'capture.json', Counter())
        with self.assertRaises(CheckError):
            inspect_bytes(raw, 'capture.json', Counter())
        raw = b'Tool parameters:\n  server: string;\n  host: string,\n'
        self.assertEqual(sanitize_bytes(raw, 'prompt.txt', Counter()), raw)
        inspect_bytes(raw, 'prompt.txt', Counter())
        raw = b"  location: '/work/test/example.test.js:3:1'\n"
        self.assertEqual(sanitize_bytes(raw, 'test-output.txt', Counter()), raw)
        inspect_bytes(raw, 'test-output.txt', Counter())
        raw = b'  location: class com.example.Parser\n'
        self.assertEqual(sanitize_bytes(raw, 'javac.txt', Counter()), raw)
        inspect_bytes(raw, 'javac.txt', Counter())
        raw = b'HTTP/1.1 200 OK\nServer: string;\n\nbody'
        self.assertNotIn(b'Server:', sanitize_bytes(raw, 'capture.txt', Counter()))

    def test_embedded_replay_and_side_bodies(self):
        record = {"kind": "http.request", "headers": {"content-type": "application/json", "Authorization": "private"},
                  "bodyText": json.dumps({"rules": [{"headers": {"x-future": "private"},
                                                    "body": 'data: {"path":"/home/example/scratch/evoh/src/A.java"}\n\n'}]}),
                  "bodyTotalBytes": 271, "status": 200, "cost": 0.3}
        clean = sanitize_object(record, Counter())
        self.assertEqual(clean["headers"], {})
        self.assertNotIn("private", json.dumps(clean))
        self.assertNotIn("/home/example", json.dumps(clean))
        self.assertEqual((clean["bodyTotalBytes"], clean["cost"]), (271, 0.3))
        raw = lzma.compress(json.dumps(record).encode())
        out = sanitize_bytes(raw, "capture.json.xz", Counter())
        inspect_bytes(out, "capture.json.xz", Counter())
        self.assertEqual(sanitize_bytes(out, "capture.json.xz", Counter()), out)

    def test_paths_relocate_without_host_identity(self):
        for root in ["/home/example/scratch/evoh", "/Users/another/projects/evoh-research"]:
            self.assertEqual(normalize_paths(root + "/work/run.json"), "${REPO_ROOT}/work/run.json")
        for value in ["/work/A.java", "/inputs/t.json", "/opt/opencode", "/home/solver/.config", "/dev/null", "/api/session/1"]:
            self.assertEqual(normalize_paths(value), value)
        for value in [r"C:\Users\example\app", r"\\machine\share\app", "/Volumes/Private/app", "/tmp/opencode/r1"]:
            self.assertNotEqual(normalize_paths(value), value)
        self.assertEqual(normalize_paths("/home/example2/app"), "${HOME}/app")
        # Source-code escapes are not UNC paths; preserve Java/JSON semantics.
        for value in (r'\\u0020\\u00ff', r'\\n\"]', r'\\t\\n'):
            self.assertEqual(normalize_paths(value), value)
        # Gson's JsonReaderTest escapes, which the 2026-12-17 revision rewrote as share paths.
        for value in (r'{"\\u123\u0664", "Malformed Unicode escape \\u123\u0664 "},',
                      r'"\\u\u0661\u0662\u0663\u0664", "Malformed Unicode escape \\u\u0661\u0662\u0663\u0664 "',
                      r'{"\\uD834\uDD1E", "\uD834\uDD1E", "Expected Unicode escape for low surrogate char "},',
                      r'testFailWithPosition("Expected value at line 5 column 3 path $[1]", "[\n\n\"\\\n\n\",}");'):
            self.assertEqual(normalize_paths(value), value)
        for value in (r"\\fileserver01\builds\app", r"\\unc-host\share\x", r"\\ux9\share"):
            self.assertNotEqual(normalize_paths(value), value)
        # Markdown code spans: the closing backtick ends the path and survives.
        self.assertEqual(normalize_paths("`/tmp/opencode` and `/home/solver` and `/home/example/x`"),
                         "`${TMP_ROOT}` and `/home/solver` and `${HOME}/x`")
        self.assertEqual(normalize_paths("`/home/example/scratch/evoh/work/a.md`"), "`${REPO_ROOT}/work/a.md`")

    def test_raw_http_and_json_inside_prose(self):
        for raw in [b'HTTP/1.1 200 OK\nX-New-Private: value\nContent-Type: text/plain\n\nbody',
                    b'log {"headers": {"x-future": "value", "content-type": "application/json"}} end']:
            clean = sanitize_bytes(raw, "capture.txt", Counter())
            self.assertNotIn(b"value", clean)
            inspect_bytes(clean, "capture.txt", Counter())

    def test_checker_rejects_unsanitized_and_invalid_content(self):
        for value in [b'{"headers":{"x-new-private":"value"}}', b'{"path":"/home/example/app"}']:
            with self.assertRaises(CheckError):
                inspect_bytes(value, "capture.json", Counter())
        with self.assertRaises(PublicationError):
            sanitize_bytes(b'{"path":', "capture.json", Counter())
        with self.assertRaises(PublicationError):
            sanitize_bytes(b'\x00/home/example/path', "binary", Counter())

    def test_normalization_collision_fails_closed(self):
        with self.assertRaises(PublicationError):
            sanitize_object({"/home/one/p": 1, "/home/two/p": 2}, Counter())

    def test_duplicate_keys_cannot_hide_private_data(self):
        raw = b'{"headers":{"authorization":"PRIVATE_SENTINEL"},"headers":{}}'
        for value in (raw, json.dumps({"body": raw.decode()}).encode()):
            with self.assertRaises(PublicationError):
                sanitize_bytes(value, "capture.json", Counter())
            with self.assertRaises(CheckError):
                inspect_bytes(value, "capture.json", Counter())

    def test_embedded_json_is_parsed_before_path_normalization(self):
        nested = json.dumps({"/home/one/p": 1, "/home/two/p": 2})
        with self.assertRaises(PublicationError):
            sanitize_bytes(json.dumps({"body": nested}).encode(), "capture.json", Counter())
        nested = json.dumps({"path": "%2Fhome%2Fexample%2Fp", "other": "%22quoted%22"})
        clean = sanitize_object({"body": nested}, Counter())
        self.assertEqual(json.loads(clean["body"])["other"], "%22quoted%22")
        self.assertEqual(normalize_paths("file:///work/a%23b%3Fc"), "file:///work/a%23b%3Fc")

    def test_folded_and_header_only_secrets_are_removed(self):
        for raw in [b'HTTP/1.1 200 OK\nAuthorization: removed\n PRIVATE_SENTINEL\n\nbody',
                    b'Authorization: PRIVATE_SENTINEL\n continuation\n', b'\x00Authorization: PRIVATE_SENTINEL\n',
                    b'  Authorization: PRIVATE_SENTINEL\n']:
            clean = sanitize_bytes(raw, "capture.txt", Counter())
            self.assertNotIn(b"PRIVATE_SENTINEL", clean)
            self.assertNotIn(b"continuation", clean)
            inspect_bytes(clean, "capture.txt", Counter())
        with self.assertRaises(PublicationError):
            sanitize_bytes(b'{"headers":"Authorization: PRIVATE_SENTINEL"}', "capture.json", Counter())
        counts = Counter()
        raw = json.dumps({'root_response': 'suggest {"headers": base_headers("PRIVATE_SENTINEL")} here', 'cost': 0.25}).encode()
        clean = sanitize_bytes(raw, 'turn.json', counts)
        self.assertEqual(json.loads(clean)['root_response'], '<redacted:uninspectable_header_fragment>')
        self.assertEqual(json.loads(clean)['cost'], 0.25)
        self.assertEqual(counts['uninspectable_header_text_fields_redacted'], 1)
        inspect_bytes(clean, 'turn.json', Counter())

    def test_escaped_temporary_paths_and_unknown_binaries(self):
        for raw in (rb'/tmp/evoh-example\n', rb'/tmp/opencode-example\n', b'/tmp/custom-run/file'):
            clean = sanitize_bytes(raw, "capture.txt", Counter())
            inspect_bytes(clean, "capture.txt", Counter())
            self.assertNotIn(b"/tmp/", clean)
        for raw in (b'\xffAuthorization: PRIVATE_SENTINEL', b'\x00unknown'):
            with self.assertRaises(PublicationError):
                sanitize_bytes(raw, "binary", Counter())
            with self.assertRaises(CheckError):
                inspect_bytes(raw, "binary", Counter())

    def test_encoded_header_keys_and_multiple_string_layers(self):
        cases = [rb'log {"\u0068eaders":{"authorization":"PRIVATE_SENTINEL"}} end',
                 b'Location: https://PRIVATE_SENTINEL.invalid\nForwarded: for=PRIVATE_SENTINEL\n',
                 json.dumps({"body": json.dumps(json.dumps({"headers": {"Authorization": "PRIVATE_SENTINEL"}}))}).encode()]
        for raw in cases:
            name = "capture.json" if raw.startswith(b'{"body"') else "capture.txt"
            clean = sanitize_bytes(raw, name, Counter())
            self.assertNotIn(b'PRIVATE_SENTINEL', clean)
            inspect_bytes(clean, name, Counter())
        for raw in (b'log {"authorization":"PRIVATE_SENTINEL"} end',
                    b'log {"x-quota-snapshot-test":"PRIVATE_SENTINEL"} end',
                    json.dumps('Api-Key: PRIVATE_SENTINEL').encode()):
            with self.assertRaises(CheckError):
                inspect_bytes(raw, 'capture.txt', Counter())
            clean = sanitize_bytes(raw, 'capture.txt', Counter())
            self.assertNotIn(b'PRIVATE_SENTINEL', clean)
            inspect_bytes(clean, 'capture.txt', Counter())

    def test_nested_json_line_break_is_not_a_windows_path(self):
        raw = json.dumps({"body": json.dumps({"text": "A:\ntext"})}).encode()
        self.assertEqual(sanitize_bytes(raw, "capture.json", Counter()), raw)
        inspect_bytes(raw, "capture.json", Counter())
        raw = ('log ' + json.dumps({"text": "A:\ntext", "path": "/home/example/a"}) + ' end').encode()
        clean = sanitize_bytes(raw, 'capture.txt', Counter())
        decoded, _ = json.JSONDecoder().raw_decode(clean.decode()[4:])
        self.assertEqual(decoded['text'], 'A:\ntext')
        inspect_bytes(clean, 'capture.txt', Counter())


@unittest.skipUnless(shutil.which("zstd"), "zstd is required")
class ArchiveTests(unittest.TestCase):
    def test_roundtrip_metadata_and_original_preservation(self):
        import subprocess
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w") as archive:
                info = tarfile.TarInfo("run/capture.json.xz")
                payload = lzma.compress(b'{"kind":"http.response","headers":{"x-quota-snapshot-chat":"private","content-type":"application/json"}}')
                info.size = len(payload)
                info.uname = "original-owner"
                info.uid = 1000
                info.mode = 0o4755
                archive.addfile(info, io.BytesIO(payload))
            original = root / "original.tar.zst"
            original.write_bytes(subprocess.check_output(["zstd", "-q", "-c"], input=buf.getvalue()))
            digest = sha256_file(original)
            out = root / "public.tar.zst"
            result = export_archive(original, out, digest)
            self.assertGreater(result["counts"]["headers_removed"], 0)
            self.assertTrue(check_archive(out)["complete"])
            self.assertEqual(sha256_file(original), digest)
            again = root / "again.tar.zst"
            export_archive(original, again, digest)
            self.assertEqual(out.read_bytes(), again.read_bytes())
            with self.assertRaises(PublicationError):
                export_archive(original, out, digest)
            preexisting = root / "unrelated.tar.zst.part"
            preexisting.write_bytes(b"operator data")
            export_archive(original, root / "unrelated.tar.zst", digest)
            self.assertEqual(preexisting.read_bytes(), b"operator data")


if __name__ == "__main__":
    unittest.main()
