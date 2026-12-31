import hashlib
import json
import os
import re
import secrets
import ssl
import threading
import time
from http.cookies import CookieError, SimpleCookie
from pathlib import Path


class Access:
    def __init__(self, config):
        scope = hashlib.sha256(str(config.resolve()).lower().encode()).hexdigest()[:16]
        self.path = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "LlamaWorkbench" / scope / "auth.json"
        self.config = config
        self.lock = threading.RLock()
        self.sessions = {}
        self.failures = {}
        self.record = {}

    def initialize(self, logdir):
        if self.path.exists():
            self.record = json.loads(self.path.read_text(encoding="utf8"))
        settings = json.loads(self.config.read_text(encoding="utf8")) if self.config.exists() else {}
        legacy = settings.pop("access_token", None)
        if legacy and not self.record:
            self.save(legacy.strip())
        if legacy is not None:
            self.write(self.config, settings)
        for name in ("backend.log", "server-stdout.log"):
            path = logdir / name
            if path.exists():
                data = path.read_bytes()
                clean = re.sub(rb"(?i)([?&]token=|Access  : token=)[^ &\r\n]+", rb"\1[redacted]", data)
                if data != clean:
                    with path.open("r+b") as stream:
                        stream.write(clean)
                        stream.truncate()

    @staticmethod
    def write(path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(".auth-tmp")
        temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf8")
        temp.replace(path)

    @staticmethod
    def digest(password, salt):
        return hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 600000).hex()

    def save(self, password):
        salt = secrets.token_hex(16)
        record = dict(salt=salt, digest=self.digest(password, salt),
                      updated=time.strftime("%Y-%m-%d %H:%M:%S"))
        self.write(self.path, record)
        self.record = record
        self.sessions.clear()

    def valid(self, handler):
        cookie = SimpleCookie()
        try:
            cookie.load(handler.headers.get("Cookie", ""))
            return self.sessions.get(cookie["wb_session"].value, 0) > time.monotonic()
        except (CookieError, KeyError, ValueError, TypeError):
            return False

    def login(self, handler, payload, reset=False):
        address = handler.client_address[0]
        password = str(payload.get("token") or "").strip()
        with self.lock:
            now = time.monotonic()
            recent = [stamp for stamp in self.failures.get(address, []) if stamp > now - 60]
            if len(recent) >= 8:
                return dict(ok=False, error="尝试次数过多，请一分钟后再试")
            env = os.environ.get("WB_TOKEN", "").strip()
            if reset and (not self.valid(handler) or env):
                return dict(ok=False, error="请重新登录或检查 WB_TOKEN 环境变量")
            if reset or not (env or self.record):
                if not reset and (address not in ("127.0.0.1", "::1") or not payload.get("setup")):
                    return dict(ok=False, error="请先在本机设置工作台口令")
                if not 12 <= len(password) <= 128:
                    return dict(ok=False, error="新口令需 12–128 个字符")
                self.save(password)
            else:
                valid = (secrets.compare_digest(env.encode(), password.encode()) if env else
                         secrets.compare_digest(self.digest(password, self.record["salt"]), self.record["digest"]))
                if not valid:
                    self.failures[address] = recent + [now]
                    return dict(ok=False, error="口令不正确，请重新输入")
            self.failures.pop(address, None)
            self.sessions = {key: expiry for key, expiry in self.sessions.items() if expiry > now}
            session = secrets.token_urlsafe(32)
            self.sessions[session] = now + 43200
            handler.session_cookie = "wb_session=" + session + "; Path=/api/; HttpOnly; SameSite=Strict; Max-Age=43200"
            if isinstance(handler.connection, ssl.SSLSocket) or handler.headers.get("X-Forwarded-Proto") == "https":
                handler.session_cookie += "; Secure"
            return dict(ok=True)
