"""Synthetic secret and benign corpora for the capture redaction tests (full-p-plan §7.2, §8.1 P1).

The P1 goal is 0 unredacted planted secrets over >= 50 secret types and formats, with the
false-positive rate reported. Every secret here is generated at test time from a seeded RNG and
assembled from fragments (`_j("gh", "p_")`), so this file never holds a secret-shaped literal and
secret scanners / push protection have nothing to flag.

A planted secret records `cores`: substrings that must not survive redaction (the random body of
a token, a password, a key body). The tests check every core and every 12-character window of it.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
import json
import random
import string
from typing import Any, Callable, Iterator
import urllib.parse
import uuid

DEFAULT_SEED = 20261205

ALNUM = string.ascii_letters + string.digits
LOWER_ALNUM = string.ascii_lowercase + string.digits
UPPER_ALNUM = string.ascii_uppercase + string.digits
URLSAFE = ALNUM + "-_"
B64 = ALNUM + "+/"
HEX = "0123456789abcdef"
PW_SYMBOLS = "!*+-_.^~"


def _j(*parts: str) -> str:
    return "".join(parts)


def rs(rng: random.Random, alphabet: str, n: int, *, mixed: bool = True) -> str:
    """Random string; with `mixed`, guaranteed to hold a digit and a letter (when the alphabet has
    both) and to start and end with an alphanumeric character (so `\\b` anchors behave)."""
    while True:
        s = "".join(rng.choice(alphabet) for _ in range(n))
        if not mixed:
            return s
        need_d = (2 if n >= 16 else 1) if any(c.isdigit() for c in alphabet) else 0
        need_a = (4 if n >= 16 else 1) if any(c.isalpha() for c in alphabet) else 0
        if sum(c.isdigit() for c in s) >= need_d and sum(c.isalpha() for c in s) >= need_a and s[0].isalnum() and s[-1].isalnum():
            return s


def password(rng: random.Random, *, url_safe: bool = False, n: int | None = None) -> str:
    n = n or rng.randint(12, 18)
    alphabet = ALNUM + ("-_.~" if url_safe else PW_SYMBOLS)
    while True:
        s = rng.choice(string.ascii_letters) + "".join(rng.choice(alphabet) for _ in range(n - 2)) + rng.choice(string.digits)
        if any(c.isupper() for c in s) and any(c.islower() for c in s):
            return s


def b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def rand_bytes(rng: random.Random, n: int) -> bytes:
    return bytes(rng.getrandbits(8) for _ in range(n))


def pem_block(rng: random.Random, kind: str, *, n_bytes: int = 900, headers: str = "", block: bool = False) -> tuple[str, str]:
    """(PEM text with real newlines, base64 body) for `kind` in "RSA ", "EC ", "", "PGP ", ..."""
    body = b64(rand_bytes(rng, n_bytes))
    lines = [body[i : i + 64] for i in range(0, len(body), 64)]
    label = _j(kind, "PRIV", "ATE KEY", " BLOCK" if block else "")
    dashes = "-" * 5
    text = "\n".join([f"{dashes}{_j('BEG', 'IN')} {label}{dashes}", *([headers] if headers else []), *lines, f"{dashes}END {label}{dashes}"])
    return text, body


@dataclass(frozen=True)
class Planted:
    secret_type: str
    value: str
    cores: tuple[str, ...]


@dataclass(frozen=True)
class CorpusDoc:
    doc_id: str
    secret_type: str
    context: str
    payload: Any  # str or a JSON-shaped capture record
    secrets: tuple[Planted, ...]


# --------------------------------------------------------------------------------------------------
# Secret makers: rng -> (embedded value, cores)
# --------------------------------------------------------------------------------------------------

Maker = Callable[[random.Random], tuple[str, tuple[str, ...]]]


def _tok(prefix_parts: tuple[str, ...], alphabet: str, n: int, suffix: str = "") -> Maker:
    def make(rng: random.Random) -> tuple[str, tuple[str, ...]]:
        body = rs(rng, alphabet, n)
        v = _j(*prefix_parts) + body + suffix
        return v, (v, body)

    return make


def _mk_github_fine(rng: random.Random) -> tuple[str, tuple[str, ...]]:
    a, b = rs(rng, ALNUM, 22), rs(rng, ALNUM, 59)
    v = _j("git", "hub_", "pat_", a, "_", b)
    return v, (v, a, b)


def _mk_slack(kind: str) -> Maker:
    def make(rng: random.Random) -> tuple[str, tuple[str, ...]]:
        body = rs(rng, ALNUM, 24)
        v = _j("xo", "x", kind, "-", rs(rng, string.digits, 11), "-", rs(rng, string.digits, 12), "-", body)
        return v, (v, body)

    return make


def _mk_slack_app(rng: random.Random) -> tuple[str, tuple[str, ...]]:
    h = rs(rng, HEX, 64)
    v = _j("xa", "pp-1-A", rs(rng, UPPER_ALNUM, 10), "-", rs(rng, string.digits, 13), "-", h)
    return v, (v, h)


def _mk_slack_webhook(rng: random.Random) -> tuple[str, tuple[str, ...]]:
    secret = rs(rng, ALNUM, 24)
    v = _j("https://hooks.", "slack.com/services/T", rs(rng, UPPER_ALNUM, 9), "/B", rs(rng, UPPER_ALNUM, 11), "/", secret)
    return v, (secret,)


def _mk_discord_webhook(rng: random.Random) -> tuple[str, tuple[str, ...]]:
    secret = rs(rng, URLSAFE, 68)
    v = _j("https://discord.com/api/", "webhooks/", rs(rng, string.digits, 18), "/", secret)
    return v, (secret,)


def _mk_aws_id(prefix: str) -> Maker:
    def make(rng: random.Random) -> tuple[str, tuple[str, ...]]:
        v = _j(prefix[:2], prefix[2:], rs(rng, "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567", 16))
        return v, (v,)

    return make


def _aws_secret(rng: random.Random) -> str:
    return rs(rng, B64, 40)


def _mk_azure_ad(rng: random.Random) -> tuple[str, tuple[str, ...]]:
    v = _j(rs(rng, ALNUM, 3, mixed=False), str(rng.randint(0, 9)), "Q", "~", rs(rng, ALNUM + "_~.-", 33), rng.choice(ALNUM))
    return v, (v,)


def _mk_sendgrid(rng: random.Random) -> tuple[str, tuple[str, ...]]:
    a, b = rs(rng, URLSAFE, 22), rs(rng, URLSAFE, 43)
    v = _j("S", "G.", a, ".", b)
    return v, (v, a, b)


def _mk_pypi(rng: random.Random) -> tuple[str, tuple[str, ...]]:
    body = rs(rng, URLSAFE, 120)
    v = _j("py", "pi-", "AgEIcHlwaS5vcmc", body)
    return v, (v, body)


def _mk_jwt(rng: random.Random) -> tuple[str, tuple[str, ...]]:
    header = b64url(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    payload = b64url(json.dumps({"sub": rs(rng, string.digits, 10), "name": "Ada", "iat": 1796470000 + rng.randint(0, 9999)}, separators=(",", ":")).encode())
    sig = b64url(rand_bytes(rng, 32))
    v = f"{header}.{payload}.{sig}"
    return v, (v, payload, sig)


def _mk_telegram(rng: random.Random) -> tuple[str, tuple[str, ...]]:
    body = rs(rng, URLSAFE, 33)
    v = _j(rs(rng, string.digits, 9), ":", "AA", body)
    return v, (v, body)


def _mk_docker_auth(rng: random.Random) -> tuple[str, tuple[str, ...]]:
    pw = password(rng)
    v = b64(f"ci-bot:{pw}".encode())
    return v, (v, pw)


def _mk_basic(rng: random.Random) -> tuple[str, tuple[str, ...]]:
    pw = password(rng)
    v = b64(f"deploy:{pw}".encode())
    return v, (v, pw)


def _mk_pem(kind: str, *, block: bool = False, headers: str = "") -> Maker:
    def make(rng: random.Random) -> tuple[str, tuple[str, ...]]:
        text, body = pem_block(rng, kind, block=block, headers=headers)
        return text, (body,)

    return make


def _mk_putty(rng: random.Random) -> tuple[str, tuple[str, ...]]:
    priv = b64(rand_bytes(rng, 48))
    pub = b64(rand_bytes(rng, 51))
    text = "\n".join(
        [
            "PuTTY-User-Key-File-3: ssh-ed25519",
            "Encryption: none",
            "Comment: ci@build",
            "Public-Lines: 2",
            pub[:64],
            pub[64:],
            "Private-Lines: 1",
            priv,
            f"Private-MAC: {rs(rng, HEX, 64)}",
        ]
    )
    return text, (priv,)


def _mk_password(url_safe: bool = False) -> Maker:
    def make(rng: random.Random) -> tuple[str, tuple[str, ...]]:
        v = password(rng, url_safe=url_safe)
        return v, (v,)

    return make


def _mk_opaque(n: int = 40) -> Maker:
    def make(rng: random.Random) -> tuple[str, tuple[str, ...]]:
        v = rs(rng, ALNUM, n)
        return v, (v,)

    return make


def _mk_hex(n: int) -> Maker:
    def make(rng: random.Random) -> tuple[str, tuple[str, ...]]:
        v = rs(rng, HEX, n)
        return v, (v,)

    return make


def _mk_b64key(n_bytes: int) -> Maker:
    def make(rng: random.Random) -> tuple[str, tuple[str, ...]]:
        while True:
            v = b64(rand_bytes(rng, n_bytes))
            if any(c.isdigit() for c in v) and any(c.isalpha() for c in v):
                return v, (v,)

    return make


# --------------------------------------------------------------------------------------------------
# Contexts: (value, rng) -> payload. `{v}` is the embedded secret.
# --------------------------------------------------------------------------------------------------

Context = Callable[[str, random.Random], Any]


def _tool_record(tool: str, inp: dict[str, Any], output: str) -> dict[str, Any]:
    return {
        "type": "tool_use",
        "timestamp": 1796470235009,
        "sessionID": "ses_" + "dba07af98ffec1gujoNduCfk7U",
        "part": {
            "id": "call_" + "a68af248c6fa4f079b4cc86a6cbccc82",
            "type": "tool",
            "tool": tool,
            "state": {
                "status": "completed",
                "input": inp,
                "output": output,
                "metadata": {"rawInput": json.dumps(inp), "truncated": False},
                "time": {"start": 1796470235001, "end": 1796470235009},
            },
        },
    }


GENERIC: dict[str, Context] = {
    "java": lambda v, r: (
        "package com.example.sync;\n\nimport java.net.URI;\n\nfinal class UploadClient {\n"
        f"  private final Client client = Clients.create(URI.create(\"https://api.example.com\"), \"{v}\");\n"
        "  // keep in sync with the staging account\n}\n"
    ),
    "python": lambda v, r: f"import client\n\nAPI_BASE = 'https://api.example.com'\nc = client.Client(API_BASE, '{v}', retries=3)\nprint(c.ping())\n",
    "js": lambda v, r: f"const cfg = {{ url: process.env.BASE_URL, value: \"{v}\", retries: 3 }};\nmodule.exports = cfg;\n",
    "log": lambda v, r: f"2026-12-05T09:14:22.391Z INFO  [worker-3] c.e.sync.Uploader - retrying upload with {v} (attempt 2/5)\n2026-12-05T09:14:23.004Z WARN  [worker-3] c.e.sync.Uploader - upload slow: 612 ms\n",
    "stack_trace": lambda v, r: (
        f"java.lang.IllegalStateException: rejected '{v}' for https://api.example.com/v2/items\n"
        "\tat com.example.sync.Auth.check(Auth.java:88)\n\tat com.example.sync.Uploader.run(Uploader.java:41)\n"
        "\tat java.base/java.lang.Thread.run(Thread.java:1583)\n"
    ),
    "json": lambda v, r: json.dumps({"service": "upload", "value": v, "retries": 3, "tags": ["ci", "nightly"]}, indent=2),
    "yaml": lambda v, r: f"upload:\n  endpoint: https://api.example.com\n  value: {v}\n  retries: 3\n",
    "properties": lambda v, r: f"# upload client\nupload.endpoint=https://api.example.com\nupload.value={v}\nupload.retries=3\n",
    "env": lambda v, r: f"APP_ENV=staging\nUPLOAD_VALUE={v}\nLOG_LEVEL=info\n",
    "shell": lambda v, r: f"$ export UPLOAD_VALUE={v} && ./gradlew publish --no-daemon\nBUILD SUCCESSFUL in 12s\n",
    "curl": lambda v, r: f"curl -sS -X POST -H 'Content-Type: application/json' -d '{{\"value\": \"{v}\"}}' https://api.example.com/v1/items\n",
    "url": lambda v, r: f"see https://ci.example.com/job/42/console?value={v}&tab=log for the failure\n",
    "markdown": lambda v, r: f"## Staging notes\n\n- Use `{v}` for the staging account\n- Rotate monthly\n",
    "opencode_shell": lambda v, r: _tool_record("shell", {"command": "printenv | grep UPLOAD", "workdir": "/work/app"}, f"UPLOAD_VALUE={v}\nUPLOAD_ENDPOINT=https://api.example.com\n"),
    "opencode_write": lambda v, r: _tool_record("write", {"path": "src/main/resources/application.yml", "content": f"upload:\n  value: {v}\n"}, "Wrote file successfully."),
    "opencode_text": lambda v, r: {"type": "text", "sessionID": "ses_x", "part": {"type": "text", "text": f"The failing call used `{v}`; I will not print it again."}},
    "http_capture": lambda v, r: {
        "kind": "http.request",
        "request": {"method": "POST", "url": "https://api.example.com/v1/items", "headers": {"content-type": "application/json"}, "body": json.dumps({"item": 3, "value": v})},
    },
}


def _ctx_set(*names: str) -> tuple[str, ...]:
    return names


ALL_GENERIC = tuple(GENERIC)

SPECIAL: dict[str, Context] = {
    # AWS
    "aws_credentials_file": lambda v, r: f"[default]\naws_access_key_id = {_j('AK', 'IA')}{rs(r, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567', 16)}\naws_secret_access_key = {v}\nregion = eu-west-1\n",
    "aws_env": lambda v, r: f"export AWS_REGION=eu-west-1\nexport AWS_SECRET_ACCESS_KEY={v}\n",
    "aws_sts_json": lambda v, r: json.dumps({"Credentials": {"AccessKeyId": _j("AS", "IA") + rs(r, UPPER_ALNUM, 16), "SecretAccessKey": v, "Expiration": "2026-12-05T10:00:00Z"}}, indent=2),
    "aws_csv": lambda v, r: f"User name,Password,Access key ID,Secret access key\nci-bot,,{_j('AK', 'IA')}{rs(r, UPPER_ALNUM, 16)},{v}\n",
    "aws_java": lambda v, r: f"AwsCredentials creds = AwsBasicCredentials.create(\"{_j('AK', 'IA')}{rs(r, UPPER_ALNUM, 16)}\", \"{v}\");\n",
    "aws_session_env": lambda v, r: f"AWS_SESSION_TOKEN={v}\n",
    "aws_session_file": lambda v, r: f"[tmp]\naws_session_token = {v}\n",
    "aws_session_json": lambda v, r: json.dumps({"SessionToken": v, "Expiration": "2026-12-05T10:00:00Z"}),
    # Auth headers and cookies
    "auth_curl": lambda v, r: f"curl -sS -H \"Authorization: Bearer {v}\" https://api.example.com/v1/me\n",
    "auth_http_log": lambda v, r: f"> GET /v1/me HTTP/1.1\n> Host: api.example.com\n> Authorization: Bearer {v}\n> Accept: */*\n< HTTP/1.1 200 OK\n",
    "auth_headers_dict": lambda v, r: {"kind": "http.request", "request": {"url": "https://api.example.com/v1/me", "headers": {"Authorization": f"Bearer {v}", "Accept": "application/json"}}},
    "auth_python": lambda v, r: f"resp = requests.get(url, headers={{\"Authorization\": f\"Bearer {v}\"}}, timeout=10)\n",
    "auth_js": lambda v, r: f"await fetch(url, {{ headers: {{ Authorization: 'Bearer {v}' }} }});\n",
    "basic_curl": lambda v, r: f"curl -H 'Authorization: Basic {v}' https://repo.example.com/artifactory/api/system/ping\n",
    "basic_log": lambda v, r: f"DEBUG o.a.h.headers - http-outgoing-0 >> Authorization: Basic {v}\n",
    "basic_java": lambda v, r: f"conn.setRequestProperty(\"Authorization\", \"Basic {v}\");\n",
    "apikey_curl": lambda v, r: f"curl -H \"X-API-Key: {v}\" https://api.example.com/v1/stats\n",
    "apikey_dict": lambda v, r: {"request": {"headers": {"x-api-key": v, "user-agent": "evoh/1"}}},
    "apikey_yaml": lambda v, r: f"headers:\n  X-API-Key: {v}\n",
    "cookie_http": lambda v, r: f"> Cookie: session={v}; theme=dark\n",
    "cookie_dict": lambda v, r: {"headers": {"Cookie": f"session={v}; lang=en"}},
    "set_cookie": lambda v, r: f"< Set-Cookie: sid={v}; Path=/; HttpOnly; Secure\n",
    # URLs and connection strings
    "url_git_remote": lambda v, r: f"$ git remote -v\norigin\thttps://deploy:{v}@git.example.com/org/repo.git (fetch)\n",
    "url_maven_repo": lambda v, r: f"<url>https://ci:{v}@repo.example.com/maven2</url>\n",
    "url_pip": lambda v, r: f"pip install --index-url https://build:{v}@pypi.example.com/simple/ evoh\n",
    "pg_uri_env": lambda v, r: f"DATABASE_URL=postgresql://app:{v}@db.internal:5432/app\n",
    "pg_uri_yaml": lambda v, r: f"spring:\n  datasource:\n    url: jdbc:postgresql://app:{v}@db.internal:5432/app\n",
    "pg_uri_log": lambda v, r: f"ERROR: could not connect to postgres://app:{v}@db.internal:5432/app (timeout)\n",
    "jdbc_mysql_param": lambda v, r: f"jdbc.url=jdbc:mysql://db:3306/app?user=app&password={v}&useSSL=true\n",
    "jdbc_mysql_java": lambda v, r: f"Connection c = DriverManager.getConnection(\"jdbc:mysql://db:3306/app?user=app&password={v}\");\n",
    "jdbc_sqlserver": lambda v, r: f"jdbc:sqlserver://db:1433;databaseName=app;user=sa;password={v};encrypt=true\n",
    "ado_net": lambda v, r: f"\"ConnectionStrings\": {{ \"Main\": \"Server=db;Database=app;User Id=sa;Password={v};\" }}\n",
    "mongo_uri": lambda v, r: f"MONGO_URL=mongodb+srv://svc:{v}@cluster0.ab1cd.mongodb.net/test?retryWrites=true\n",
    "mongo_java": lambda v, r: f"MongoClient c = MongoClients.create(\"mongodb://svc:{v}@mongo:27017/app\");\n",
    "redis_uri": lambda v, r: f"REDIS_URL=redis://:{v}@cache:6379/0\n",
    "redis_tls": lambda v, r: f"spring.data.redis.url=rediss://default:{v}@cache.example.com:6380\n",
    "amqp_uri": lambda v, r: f"amqp://guest:{v}@rabbit:5672/vhost\n",
    # Azure
    "azure_conn_env": lambda v, r: f"AZURE_STORAGE_CONNECTION_STRING=DefaultEndpointsProtocol=https;AccountName=acct{r.randint(1, 99)};AccountKey={v};EndpointSuffix=core.windows.net\n",
    "azure_conn_json": lambda v, r: json.dumps({"Values": {"AzureWebJobsStorage": f"DefaultEndpointsProtocol=https;AccountName=fn;AccountKey={v};EndpointSuffix=core.windows.net"}}),
    "azure_sb": lambda v, r: f"Endpoint=sb://ns.servicebus.windows.net/;SharedAccessKeyName=RootManageSharedAccessKey;SharedAccessKey={v}\n",
    "sas_url": lambda v, r: f"https://acct.blob.core.windows.net/c/b.txt?sv=2022-11-02&ss=b&srt=co&sp=r&se=2026-12-06T00:00:00Z&sig={v}\n",
    "sas_log": lambda v, r: f"INFO Download https://acct.blob.core.windows.net/builds/a.zip?sp=r&sig={v} done\n",
    "s3_presigned": lambda v, r: f"https://bucket.s3.amazonaws.com/a.zip?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Expires=600&X-Amz-Signature={v}\n",
    # Code/config assignments for opaque secrets
    "java_const": lambda v, r: f"public final class Db {{\n  private static final String DB_PASSWORD = \"{v}\";\n}}\n",
    "java_setter": lambda v, r: f"HikariConfig cfg = new HikariConfig();\ncfg.setUsername(\"app\");\ncfg.setPassword(\"{v}\");\n",
    "java_props": lambda v, r: f"System.setProperty(\"javax.net.ssl.keyStorePassword\", \"{v}\");\n",
    "java_map": lambda v, r: f"Map<String, String> creds = Map.of(\"user\", \"app\", \"password\", \"{v}\");\n",
    "kotlin_val": lambda v, r: f"val dbPassword = \"{v}\"\n",
    "python_kw": lambda v, r: f"conn = psycopg2.connect(host=\"db\", user=\"app\", password=\"{v}\")\n",
    "python_const": lambda v, r: f"SECRET_KEY = '{v}'\nDEBUG = False\n",
    "python_dict": lambda v, r: f"settings = {{'user': 'app', 'password': '{v}', 'port': 5432}}\n",
    "js_const": lambda v, r: f"const clientSecret = '{v}';\n",
    "js_obj": lambda v, r: f"module.exports = {{ apiSecret: \"{v}\", region: 'eu' }};\n",
    "go_assign": lambda v, r: f"\tpassword := \"{v}\"\n",
    "json_secret": lambda v, r: json.dumps({"db": {"user": "app", "password": v}}, indent=2),
    "json_secret_record": lambda v, r: {"db": {"user": "app", "password": v}},
    "toml_secret": lambda v, r: f"[database]\nuser = \"app\"\npassword = \"{v}\"\n",
    "yaml_plain": lambda v, r: f"spring:\n  datasource:\n    username: app\n    password: {v}\n",
    "yaml_quoted": lambda v, r: f"db:\n  password: \"{v}\"\n",
    "yaml_list": lambda v, r: f"users:\n  - name: ci\n    password: {v}\n",
    "properties_pw": lambda v, r: f"spring.datasource.username=app\nspring.datasource.password={v}\n",
    "properties_spaced": lambda v, r: f"db.password = {v}\n",
    "gradle_props": lambda v, r: f"signing.keyId=24875D73\nsigning.password={v}\nossrhPassword={v}\n",
    "env_pw": lambda v, r: f"DB_USER=app\nDB_PASSWORD={v}\n",
    "env_secret_key": lambda v, r: f"DJANGO_SECRET_KEY={v}\n",
    "env_export": lambda v, r: f"export SMTP_PASSWORD={v}\n",
    "env_quoted": lambda v, r: f"API_SECRET=\"{v}\"\n",
    "maven_settings": lambda v, r: f"<servers>\n  <server>\n    <id>ossrh</id>\n    <username>ci</username>\n    <password>{v}</password>\n  </server>\n</servers>\n",
    "xml_attr_like": lambda v, r: f"<datasource>\n  <user>app</user>\n  <db-password>{v}</db-password>\n</datasource>\n",
    "shell_docker_login": lambda v, r: f"docker login -u ci --password {v} registry.example.com\n",
    "shell_keytool": lambda v, r: f"keytool -importkeystore -srckeystore a.p12 -srcstorepass {v} -deststorepass {v}\n",
    "shell_mysql": lambda v, r: f"mysql -h db -u root -p{v} app < dump.sql\n",
    "shell_openssl": lambda v, r: f"openssl pkcs12 -in cert.p12 -passin pass:{v} -nodes\n",
    "shell_sshpass": lambda v, r: f"sshpass -p {v} ssh deploy@host 'systemctl restart app'\n",
    "shell_cli_token": lambda v, r: f"vercel deploy --prod --token={v}\n",
    "curl_user": lambda v, r: f"curl -u admin:{v} https://jenkins.example.com/api/json\n",
    "curl_user_long": lambda v, r: f"curl --user ci:{v} -X POST https://nexus.example.com/service/rest/v1/components\n",
    "mvn_property": lambda v, r: f"mvn -B deploy -Dgpg.passphrase={v} -DskipTests\n",
    "java_property": lambda v, r: f"java -Ddb.password={v} -jar app.jar\n",
    "opencode_shell_pw": lambda v, r: _tool_record("shell", {"command": "cat src/main/resources/application-local.properties"}, f"spring.datasource.username=app\nspring.datasource.password={v}\n"),
    "opencode_edit_pw": lambda v, r: _tool_record("edit", {"path": "config/app.yml", "oldString": "password: x", "newString": f"password: {v}"}, "Edit applied."),
    "entropy_json": lambda v, r: json.dumps({"webhook": {"hmac_key": v, "algo": "sha256"}}),
    "entropy_yaml": lambda v, r: f"jwt:\n  signing-salt: {v}\n",
    "entropy_java": lambda v, r: f"private static final String COOKIE_SIG = \"{v}\";\n",
    "entropy_env": lambda v, r: f"NEXTAUTH_SEED={v}\n",
    # npm / docker / pypi config files (embedded in non-denylisted carriers)
    "npmrc_text": lambda v, r: f"$ cat project.npmrc.txt\n//registry.npmjs.org/:_authToken={v}\nalways-auth=true\n",
    "npmrc_record": lambda v, r: _tool_record("read", {"path": "docs/setup-npm.md"}, f"1: Put this in your npmrc:\n2: //npm.pkg.github.com/:_authToken={v}\n"),
    "docker_auth_json": lambda v, r: json.dumps({"auths": {"https://index.docker.io/v1/": {"auth": v}}}, indent=2),
    "docker_auth_text": lambda v, r: "$ cat build/docker-config.backup\n" + json.dumps({"auths": {"ghcr.io": {"auth": v}}}),
    # Twilio auth token (hex, contextual)
    "twilio_env": lambda v, r: f"TWILIO_ACCOUNT_SID=AC{rs(r, HEX, 32)}\nTWILIO_AUTH_TOKEN={v}\n",
    "twilio_java": lambda v, r: f"String authToken = \"{v}\";\nTwilio.init(ACCOUNT_SID, authToken);\n",
    "twilio_props": lambda v, r: f"twilio.auth-token={v}\n",
    # Private keys
    "pem_raw": lambda v, r: f"$ cat deploy/notes.txt\nkey for the box:\n{v}\nend of notes\n",
    "pem_json_escaped": lambda v, r: json.dumps({"name": "deploy", "key": v}),
    "pem_json_record": lambda v, r: {"name": "deploy", "material": v},
    "pem_yaml_block": lambda v, r: "tls:\n  key: |\n" + "\n".join("    " + line for line in v.splitlines()) + "\n",
    "pem_java_string": lambda v, r: "String key = \"" + v.replace("\n", "\\n") + "\";\n",
    "pem_double_escaped": lambda v, r: json.dumps({"stdout": json.dumps({"private_key": v})}),
    "pem_read_record": lambda v, r: _tool_record("read", {"path": "docs/ops/runbook.md"}, "1: # Runbook\n2: ```\n" + v + "\n```\n"),
    "pem_truncated": lambda v, r: "\n".join(v.splitlines()[:6]) + "\n...(output truncated)\n",
    "putty_raw": lambda v, r: f"$ cat keys/ci.ppk.txt\n{v}\n",
    "gcp_sa_text": lambda v, r: v,
    "gcp_sa_record": lambda v, r: _tool_record("read", {"path": "deploy/gcp.json"}, v),
}


def _mk_gcp_sa(rng: random.Random) -> tuple[str, tuple[str, ...]]:
    pem, body = pem_block(rng, "", n_bytes=1200)
    key_id = rs(rng, HEX, 40)
    doc = json.dumps(
        {
            "type": "service_account",
            "project_id": "evoh-demo",
            "private_key_id": key_id,
            "private_key": pem + "\n",
            "client_email": "ci@evoh-demo.iam.gserviceaccount.com",
            "client_id": rs(rng, string.digits, 21),
            "token_uri": "https://oauth2.googleapis.com/token",
        },
        indent=2,
    )
    return doc, (body, key_id)


@dataclass(frozen=True)
class SecretType:
    name: str
    make: Maker
    contexts: tuple[str, ...]


_GH = ("gh",)
_PASSWORD_CTX = (
    "java_const", "java_setter", "java_props", "java_map", "kotlin_val", "python_kw", "python_dict", "go_assign",
    "json_secret", "json_secret_record", "toml_secret", "yaml_plain", "yaml_quoted", "yaml_list", "properties_pw",
    "properties_spaced", "env_pw", "env_export", "maven_settings", "xml_attr_like", "opencode_shell_pw", "opencode_edit_pw",
)
_URL_PW_CTX = ("url_git_remote", "url_maven_repo", "url_pip")
_PEM_CTX = ("pem_raw", "pem_json_escaped", "pem_json_record", "pem_yaml_block", "pem_java_string", "pem_double_escaped", "pem_read_record", "pem_truncated")
_BEARER_CTX = ("auth_curl", "auth_http_log", "auth_headers_dict", "auth_python", "auth_js")

SECRET_TYPES: tuple[SecretType, ...] = (
    SecretType("github_classic_pat", _tok(("gh", "p_"), ALNUM, 36), ALL_GENERIC),
    SecretType("github_oauth_token", _tok(("gh", "o_"), ALNUM, 36), ALL_GENERIC),
    SecretType("github_user_to_server_token", _tok(("gh", "u_"), ALNUM, 36), ALL_GENERIC),
    SecretType("github_server_to_server_token", _tok(("gh", "s_"), ALNUM, 36), ALL_GENERIC),
    SecretType("github_refresh_token", _tok(("gh", "r_"), ALNUM, 76), ALL_GENERIC),
    SecretType("github_fine_grained_pat", _mk_github_fine, ALL_GENERIC),
    SecretType("gitlab_pat", _tok(("gl", "pat-"), URLSAFE, 20), ALL_GENERIC),
    SecretType("gitlab_runner_token", _tok(("gl", "rt-"), URLSAFE, 27), ALL_GENERIC),
    SecretType("slack_bot_token", _mk_slack("b"), ALL_GENERIC),
    SecretType("slack_user_token", _mk_slack("p"), ALL_GENERIC),
    SecretType("slack_app_token", _mk_slack_app, ALL_GENERIC),
    SecretType("slack_webhook_url", _mk_slack_webhook, ALL_GENERIC),
    SecretType("discord_webhook_url", _mk_discord_webhook, ALL_GENERIC),
    SecretType("stripe_secret_key", _tok(("sk", "_live_"), ALNUM, 24), ALL_GENERIC),
    SecretType("stripe_test_key", _tok(("sk", "_test_"), ALNUM, 24), ALL_GENERIC),
    SecretType("stripe_restricted_key", _tok(("rk", "_live_"), ALNUM, 24), ALL_GENERIC),
    SecretType("stripe_webhook_secret", _tok(("wh", "sec_"), ALNUM, 32), ALL_GENERIC),
    SecretType("openai_api_key", _tok(("sk", "-"), ALNUM, 48), ALL_GENERIC),
    SecretType("openai_project_key", _tok(("sk", "-proj-"), URLSAFE, 64), ALL_GENERIC),
    SecretType("anthropic_api_key", _tok(("sk", "-ant-", "api03-"), URLSAFE, 93, "AA"), ALL_GENERIC),
    SecretType("openrouter_api_key", _tok(("sk", "-or-", "v1-"), HEX, 64), ALL_GENERIC),
    SecretType("aws_access_key_id", _mk_aws_id("AKIA"), ALL_GENERIC),
    SecretType("aws_temporary_access_key_id", _mk_aws_id("ASIA"), ALL_GENERIC),
    SecretType("aws_secret_access_key", lambda r: (lambda v: (v, (v,)))(_aws_secret(r)), ("aws_credentials_file", "aws_env", "aws_sts_json", "aws_csv", "aws_java")),
    SecretType("aws_session_token", _mk_b64key(260), ("aws_session_env", "aws_session_file", "aws_session_json")),
    SecretType("gcp_api_key", _tok(("AI", "za"), URLSAFE, 35), ALL_GENERIC),
    SecretType("gcp_service_account_json", _mk_gcp_sa, ("gcp_sa_text", "gcp_sa_record")),
    SecretType("gcp_oauth_client_secret", _tok(("GOC", "SPX-"), URLSAFE, 28), ALL_GENERIC),
    SecretType("gcp_access_token", _tok(("ya", "29."), URLSAFE, 120), ALL_GENERIC),
    SecretType("azure_storage_account_key", _mk_b64key(64), ("azure_conn_env", "azure_conn_json", "azure_sb")),
    SecretType("azure_sas_signature", lambda r: (lambda v: (v, (v,)))(urllib.parse.quote(b64(rand_bytes(r, 32)), safe="")), ("sas_url", "sas_log")),
    SecretType("aws_presigned_url_signature", _mk_hex(64), ("s3_presigned",)),
    SecretType("azure_ad_client_secret", _mk_azure_ad, ALL_GENERIC),
    SecretType("twilio_api_key", _tok(("S", "K"), HEX, 32), ALL_GENERIC),
    SecretType("twilio_auth_token", _mk_hex(32), ("twilio_env", "twilio_java", "twilio_props")),
    SecretType("sendgrid_api_key", _mk_sendgrid, ALL_GENERIC),
    SecretType("npm_token", _tok(("np", "m_"), ALNUM, 36), ALL_GENERIC),
    SecretType("npmrc_auth_token", lambda r: (lambda v: (v, (v,)))(str(uuid.UUID(int=r.getrandbits(128), version=4))), ("npmrc_text", "npmrc_record")),
    SecretType("pypi_token", _mk_pypi, ALL_GENERIC),
    SecretType("dockerhub_pat", _tok(("dck", "r_pat_"), URLSAFE, 27), ALL_GENERIC),
    SecretType("docker_config_auth", _mk_docker_auth, ("docker_auth_json", "docker_auth_text")),
    SecretType("huggingface_token", _tok(("h", "f_"), ALNUM, 34), ALL_GENERIC),
    SecretType("shopify_access_token", _tok(("shp", "at_"), HEX, 32), ALL_GENERIC),
    SecretType("digitalocean_token", _tok(("do", "p_v1_"), HEX, 64), ALL_GENERIC),
    SecretType("databricks_token", _tok(("da", "pi"), HEX, 32), ALL_GENERIC),
    SecretType("atlassian_api_token", _tok(("ATA", "TT3"), URLSAFE, 180), ALL_GENERIC),
    SecretType("linear_api_key", _tok(("lin", "_api_"), ALNUM, 40), ALL_GENERIC),
    SecretType("postman_api_key", lambda r: (lambda a, b: (_j("PM", "AK-", a, "-", b), (a, b)))(rs(r, HEX, 24), rs(r, HEX, 34)), ALL_GENERIC),
    SecretType("vault_token", _tok(("hv", "s."), URLSAFE, 90), ALL_GENERIC),
    SecretType("grafana_service_token", _tok(("gl", "sa_"), ALNUM, 32, "_" + "a1b2c3d4"), ALL_GENERIC),
    SecretType("mailgun_api_key", _tok(("ke", "y-"), HEX, 32), ALL_GENERIC),
    SecretType("telegram_bot_token", _mk_telegram, ALL_GENERIC),
    SecretType("new_relic_user_key", _tok(("NR", "AK-"), UPPER_ALNUM, 27), ALL_GENERIC),
    SecretType("jwt", _mk_jwt, ALL_GENERIC),
    SecretType("bearer_token_opaque", _mk_opaque(40), _BEARER_CTX),
    SecretType("basic_auth_header", _mk_basic, ("basic_curl", "basic_log", "basic_java")),
    SecretType("api_key_header", _mk_opaque(32), ("apikey_curl", "apikey_dict", "apikey_yaml")),
    SecretType("session_cookie", _mk_opaque(48), ("cookie_http", "cookie_dict", "set_cookie")),
    SecretType("url_embedded_password", _mk_password(url_safe=True), _URL_PW_CTX),
    SecretType("postgres_uri_password", _mk_password(url_safe=True), ("pg_uri_env", "pg_uri_yaml", "pg_uri_log")),
    SecretType("jdbc_mysql_password_param", _mk_password(url_safe=True), ("jdbc_mysql_param", "jdbc_mysql_java")),
    SecretType("jdbc_sqlserver_password", _mk_password(url_safe=True), ("jdbc_sqlserver", "ado_net")),
    SecretType("mongodb_uri_password", _mk_password(url_safe=True), ("mongo_uri", "mongo_java")),
    SecretType("redis_uri_password", _mk_password(url_safe=True), ("redis_uri", "redis_tls")),
    SecretType("amqp_uri_password", _mk_password(url_safe=True), ("amqp_uri",)),
    SecretType("pem_rsa_private_key", _mk_pem("RSA "), _PEM_CTX),
    SecretType("pem_ec_private_key", _mk_pem("EC "), _PEM_CTX),
    SecretType("pem_dsa_private_key", _mk_pem("DSA "), _PEM_CTX),
    SecretType("pem_openssh_private_key", _mk_pem("OPENSSH "), _PEM_CTX),
    SecretType("pem_pkcs8_private_key", _mk_pem(""), _PEM_CTX),
    SecretType("pem_encrypted_private_key", _mk_pem("ENCRYPTED "), _PEM_CTX),
    SecretType("pem_rsa_legacy_encrypted", _mk_pem("RSA ", headers="Proc-Type: 4,ENCRYPTED\nDEK-Info: AES-128-CBC,0F1E2D3C4B5A69788796A5B4C3D2E1F0\n"), _PEM_CTX),
    SecretType("pgp_private_key_block", _mk_pem("PGP ", block=True, headers="Version: GnuPG v2\n"), _PEM_CTX),
    SecretType("putty_private_key", _mk_putty, ("putty_raw",)),
    SecretType("password_assignment", _mk_password(), _PASSWORD_CTX),
    SecretType("secret_key_assignment", _mk_opaque(50), ("python_const", "env_secret_key", "js_const", "js_obj", "env_quoted")),
    SecretType("gradle_signing_password", _mk_password(), ("gradle_props",)),
    SecretType("cli_password_flag", _mk_password(url_safe=True), ("shell_docker_login", "shell_keytool", "shell_mysql", "shell_openssl", "shell_sshpass")),
    SecretType("cli_token_flag", _mk_opaque(24), ("shell_cli_token",)),
    SecretType("curl_basic_credentials", _mk_password(url_safe=True), ("curl_user", "curl_user_long")),
    SecretType("jvm_system_property_secret", _mk_password(url_safe=True), ("mvn_property", "java_property")),
    SecretType("high_entropy_secret_context", _mk_b64key(33), ("entropy_json", "entropy_yaml", "entropy_java", "entropy_env")),
)


def build_secret_corpus(seed: int = DEFAULT_SEED) -> list[CorpusDoc]:
    """One document per (secret type, context), plus multi-secret session documents."""
    docs: list[CorpusDoc] = []
    for st in SECRET_TYPES:
        rng = random.Random(f"{seed}:{st.name}")
        for ctx in st.contexts:
            value, cores = st.make(rng)
            fn = GENERIC.get(ctx) or SPECIAL[ctx]
            payload = fn(value, rng)
            docs.append(CorpusDoc(f"{st.name}/{ctx}", st.name, ctx, payload, (Planted(st.name, value, cores),)))
    rng = random.Random(f"{seed}:mixed")
    selfid = [st for st in SECRET_TYPES if st.contexts == ALL_GENERIC]
    for i in range(12):
        picks = rng.sample(selfid, 8)
        planted: list[Planted] = []
        events: list[Any] = []
        for st in picks:
            value, cores = st.make(rng)
            planted.append(Planted(st.name, value, cores))
            ctx = rng.choice(("opencode_shell", "opencode_write", "opencode_text", "log", "stack_trace"))
            events.append(GENERIC[ctx](value, rng))
        docs.append(CorpusDoc(f"mixed_session/{i}", "mixed_session", "opencode_stream", events, tuple(planted)))
    return docs


# --------------------------------------------------------------------------------------------------
# Denylisted-path records: content has no detectable shape, so only the path denylist protects it.
# --------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class DenylistCase:
    case_id: str
    payload: dict[str, Any]
    hidden: tuple[str, ...]  # values that must not survive
    rule: str


def build_denylist_cases(seed: int = DEFAULT_SEED) -> list[DenylistCase]:
    rng = random.Random(f"{seed}:denylist")

    def plain() -> str:
        return "v" + rs(rng, string.ascii_lowercase, 14, mixed=False)

    out: list[DenylistCase] = []
    reads = [
        (".env", "env_file"), ("app/.env.local", "env_file"), ("deploy/prod.env", "env_file"), (".envrc", "env_file"),
        ("certs/server.pem", "key_file"), ("certs/tls.key", "key_file"), ("keys/client.p12", "keystore"),
        ("android/release.jks", "keystore"), ("android/app.keystore", "keystore"), ("certs/id.pfx", "keystore"),
        ("/home/u/.ssh/id_rsa", "ssh_key"), ("/home/u/.ssh/id_ed25519.pub", "ssh_key"), ("~/.ssh/config", "ssh_key"),
        ("/home/u/.npmrc", "credentials_file"), ("~/.pypirc", "credentials_file"), ("/home/u/.netrc", "credentials_file"),
        ("/home/u/.git-credentials", "credentials_file"), ("/home/u/.docker/config.json", "credentials_file"),
        ("/home/u/.aws/credentials", "cloud_credentials"), ("secrets/credentials.json", "cloud_credentials"),
        ("deploy/service-account-prod.json", "cloud_credentials"), ("/home/u/.m2/settings.xml", "credentials_file"),
        ("/home/u/.gradle/gradle.properties", "credentials_file"), ("/home/u/.kube/config", "cloud_credentials"),
        ("config/secrets.yml", "secrets_file"), ("infra/terraform.tfstate", "terraform_state"),
    ]
    for i, (path, rule) in enumerate(reads):
        secret = plain()
        tool = ("read", "write", "edit")[i % 3]
        if tool == "read":
            inp = {"path": path}
            payload = _tool_record("read", inp, f"Read file {path}, lines 1-3\n1: SETTING_A={secret}\n2: other=1\n")
        elif tool == "write":
            inp = {"path": path, "content": f"value {secret}\n"}
            payload = _tool_record("write", inp, "Wrote file successfully.")
        else:
            inp = {"path": path, "oldString": "a", "newString": f"b {secret}"}
            payload = _tool_record("edit", inp, f"Edit applied: b {secret}")
        out.append(DenylistCase(f"{tool}:{path}", payload, (secret,), rule))
    for cmd_path, rule in (("cat .env", "env_file"), ("grep -n FOO ~/.aws/credentials", "cloud_credentials"), ("head -5 certs/tls.key", "key_file"), ("source .env.production && ./run.sh", "env_file")):
        secret = plain()
        out.append(DenylistCase(f"shell:{cmd_path}", _tool_record("shell", {"command": cmd_path}, f"FOO={secret}\n"), (secret,), rule))
    secret = plain()
    patch = f"*** Begin Patch\n*** Update File: config/.env.staging\n@@\n-OLD=1\n+NEW={secret}\n*** End Patch\n"
    out.append(DenylistCase("patch:.env.staging", _tool_record("patch", {"patchText": patch}, "Success."), (secret,), "diff_section"))
    secret = plain()
    diff = f"diff --git a/src/App.java b/src/App.java\n--- a/src/App.java\n+++ b/src/App.java\n@@ -1 +1 @@\n-a\n+b\ndiff --git a/.npmrc b/.npmrc\n--- a/.npmrc\n+++ b/.npmrc\n@@ -1 +1 @@\n-x\n+tok {secret}\n"
    out.append(DenylistCase("shell:git diff", _tool_record("shell", {"command": "git diff"}, diff), (secret,), "diff_section"))
    return out


# --------------------------------------------------------------------------------------------------
# Generated benign material (false-positive probes)
# --------------------------------------------------------------------------------------------------


def generated_benign_texts(seed: int = DEFAULT_SEED, n: int = 400) -> list[tuple[str, str]]:
    """(label, text) pairs of non-secret values that look random or sit next to secret-ish words:
    UUIDs, git SHAs, checksums, base64 of public content, Maven coordinates, ids, and code that
    names tokens, keys and passwords without holding one."""
    rng = random.Random(f"{seed}:benign")
    out: list[tuple[str, str]] = []
    words = "lorem ipsum dolor sit amet consectetur adipiscing elit sed do eiusmod tempor incididunt".split()
    for i in range(n):
        u = str(uuid.UUID(int=rng.getrandbits(128), version=4))
        sha1 = hashlib.sha1(rand_bytes(rng, 16)).hexdigest()
        sha256 = hashlib.sha256(rand_bytes(rng, 16)).hexdigest()
        md5 = hashlib.md5(rand_bytes(rng, 16)).hexdigest()
        text_b64 = b64(" ".join(rng.choice(words) for _ in range(rng.randint(8, 30))).encode())
        json_b64 = b64(json.dumps({"name": rng.choice(words), "n": rng.randint(0, 999)}).encode())
        sha512_b64 = b64(hashlib.sha512(rand_bytes(rng, 8)).digest())
        ver = f"{rng.randint(1, 3)}.{rng.randint(0, 20)}.{rng.randint(0, 9)}"
        kind = i % 16
        if kind == 0:
            t = f"commit {sha1}\nAuthor: Dev <dev@example.com>\n\n    Fix reader path tracking\n\nChange-Id: I{sha1}\n"
        elif kind == 1:
            t = json.dumps({"id": u, "requestId": str(uuid.UUID(int=rng.getrandbits(128), version=4)), "traceId": rs(rng, HEX, 32), "sessionId": u})
        elif kind == 2:
            t = f"sha256:{sha256}  gson-{ver}.jar\nmd5: {md5}\nETag: \"{md5}\"\nchecksum={sha256}\n"
        elif kind == 3:
            t = f'"node_modules/lodash": {{"version": "4.17.21", "integrity": "sha512-{sha512_b64}", "resolved": "https://registry.npmjs.org/lodash/-/lodash-4.17.21.tgz"}}'
        elif kind == 4:
            t = json.dumps({"path": "README.md", "sha": sha1, "encoding": "base64", "content": text_b64})
        elif kind == 5:
            t = f"<dependency>\n  <groupId>com.google.code.gson</groupId>\n  <artifactId>gson</artifactId>\n  <version>{ver}</version>\n</dependency>\nimplementation 'com.google.code.gson:gson:{ver}'\n"
        elif kind == 6:
            t = (
                "JsonToken token = in.peek();\nif (token == JsonToken.END_DOCUMENT) {\n  return null;\n}\n"
                "String password = request.getParameter(\"password\");\nif (password == null || password.isEmpty()) {\n  throw new IllegalArgumentException(\"password required\");\n}\n"
                "user.setPassword(passwordEncoder.encode(rawPassword));\n@Value(\"${db.password}\") private String dbPassword;\n"
                "public static final String TOKEN_HEADER = \"Authorization\";\nString cacheKey = \"user:\" + id;\nprivate final Map<String, Object> keyCache = new HashMap<>();\n"
            )
        elif kind == 7:
            t = f"spring:\n  datasource:\n    password: ${{DB_PASSWORD}}\n    url: jdbc:postgresql://db:5432/app\nopenai:\n  max_tokens: 4096\n  tokenizer: cl100k_base\n  api-key: ${{OPENAI_API_KEY}}\n"
        elif kind == 8:
            t = json.dumps({"type": "step_finish", "sessionID": "ses_" + rs(rng, ALNUM, 26), "part": {"id": "prt_" + rs(rng, ALNUM, 26), "tokens": {"input": rng.randint(1, 9999), "output": 12, "reasoning": 3, "cache": {"read": 0, "write": 6387}}, "cost": 0.0008}})
        elif kind == 9:
            t = f"data:application/json;base64,{json_b64}\nimage: ghcr.io/example/app@sha256:{sha256}\n"
        elif kind == 10:
            t = f"[INFO] Downloaded from central: https://repo.maven.apache.org/maven2/org/ow2/asm/asm/{ver}/asm-{ver}.jar (126 kB at 1.2 MB/s)\n[INFO] Building gson {ver}-SNAPSHOT\n[INFO] BUILD SUCCESS\nTotal time:  12.{rng.randint(100, 999)} s\n"
        elif kind == 11:
            t = f"DB_PASSWORD=\nAPI_TOKEN=${{CI_TOKEN}}\nPASSWORD_MIN_LENGTH=12\nTOKEN_TTL_SECONDS=3600\nSECRET_NAME=prod/db\nexport PWD=/home/dev/{rng.choice(words)}\n"
        elif kind == 12:
            t = (
                "jobs:\n  publish:\n    steps:\n      - uses: actions/checkout@v4\n      - run: ./gradlew publish\n        env:\n"
                "          GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN }}\n          OSSRH_PASSWORD: ${{ secrets.OSSRH_PASSWORD }}\n"
                "          SIGNING_KEY: ${{ secrets.SIGNING_KEY }}\n      - run: curl -u \"$USER:$TOKEN\" https://nexus.example.com\n"
                "        with:\n          token: ${{ secrets.CODECOV_TOKEN }}\n"
            )
        elif kind == 13:
            t = (
                "# .env.example\nAPI_KEY=your-api-key-here\nDB_PASSWORD=changeme\nSECRET_KEY=<generate with openssl rand -hex 32>\n"
                "env:\n  - name: DB_PASSWORD\n    valueFrom:\n      secretKeyRef:\n        name: db-secret\n        key: password\n"
                "ARG NPM_TOKEN\nRUN echo \"//registry.npmjs.org/:_authToken=${NPM_TOKEN}\" > .npmrc\n"
            )
        elif kind == 14:
            t = (
                "private final TokenProvider tokenProvider;\nthis.secretRef = secretRef;\nString authHeader = request.getHeader(\"Authorization\");\n"
                "if (authHeader != null && authHeader.startsWith(\"Bearer \")) {\n  String token = authHeader.substring(7);\n}\n"
                "assertThat(token).isNotEmpty();\nList<String> tokens = tokenizer.tokenize(line);\nint tokenCount = tokens.size();\n"
                "char[] password = console.readPassword(\"Password: \");\nKeyStore ks = KeyStore.getInstance(\"PKCS12\");\n"
            )
        else:
            t = (
                "## Authentication\n\nSend `Authorization: Bearer <token>` or `Authorization: Basic <base64(user:password)>`.\n"
                "The password must be at least 12 characters. Rotate the API key monthly; never commit secrets.\n"
                f"Example response: {{\"access_token\": \"<redacted>\", \"token_type\": \"Bearer\", \"expires_in\": 3600, \"scope\": \"read\"}}\n"
                f"Session {u} started; trace {rs(rng, HEX, 32)}\n"
            )
        out.append((f"generated/{kind}/{i}", t))
    return out


def iter_strings(obj: Any) -> Iterator[str]:
    """Every string (values and keys) in a JSON-shaped value."""
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield str(k)
            yield from iter_strings(v)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            yield from iter_strings(v)


def leaked_cores(redacted: Any, planted: Planted, window: int = 12) -> list[str]:
    """Cores (or windows of them) of `planted` still visible anywhere in `redacted`. Never returns
    the values themselves: only `<type>:core<i>[@offset]` labels."""
    texts = list(iter_strings(redacted))
    blob = "\x00".join(texts)
    leaks: list[str] = []
    for i, core in enumerate(planted.cores):
        if core in blob:
            leaks.append(f"{planted.secret_type}:core{i}")
            continue
        if len(core) >= window:
            for off in range(0, len(core) - window + 1):
                if core[off : off + window] in blob:
                    leaks.append(f"{planted.secret_type}:core{i}@{off}")
                    break
    return leaks
