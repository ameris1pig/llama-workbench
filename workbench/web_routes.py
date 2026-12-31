"""HTTP routes bound to the live workbench state."""
import json
import os
import re
import ssl
import sys
from datetime import datetime
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs,urlparse


def handler_for(wb):
    class Handler(BaseHTTPRequestHandler):
        server_version = "LlamaWorkbench/1.1"

        def _origin_ok(self):
            origin = self.headers.get("Origin")
            if not origin:
                return True
            return origin in ("http://" + self.headers.get("Host", ""), "https://" + self.headers.get("Host", ""))


        def _send(self, code, body, ctype="application/json; charset=utf-8"):
            data = body if isinstance(body, bytes) else str(body).encode("utf-8")
            try:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")
                self.send_header("Referrer-Policy", "no-referrer")
                if getattr(self, "session_cookie", None):
                    self.send_header("Set-Cookie", self.session_cookie)
                    self.session_cookie = None
                self.end_headers()
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

        def _json(self, obj, code=200):
            self._send(code, json.dumps(obj, ensure_ascii=False))

        def do_OPTIONS(self):
            if not self._origin_ok():
                return self._json({"ok": False, "error": "origin rejected"}, 403)
            return self._send(204, b"")

        def _token_ok(self, u):
            return (self.client_address[0] in ("127.0.0.1", "::1") or isinstance(self.connection, ssl.SSLSocket)) and wb.ACCESS.valid(self)


        def do_GET(self):
            u = urlparse(self.path)
            path = u.path
            try:
                if path not in ("/", "/index.html", "/api/health") and not self._token_ok(u):
                    return self._json({"ok": False, "error": "token required", "code": 401}, 401)
                if path in ("/", "/index.html"):
                    if not wb.HTML.exists():
                        return self._send(404, "index.html not found", "text/plain; charset=utf-8")
                    return self._send(200, wb._html_bytes(), "text/html; charset=utf-8")
                if path == "/api/status":
                    return self._json(wb.status())
                if path == "/api/performance":
                    period = parse_qs(u.query).get("period", ["7d"])[0]
                    return self._json(wb.performance.report(wb.LOGDIR, wb.MAG_LOCAL, wb.CATALOG, period))
                if path == "/api/benchmark":
                    return self._json(wb.bench_all.status(wb))
                if path == "/api/model-download":
                    repo = parse_qs(u.query).get('repo', [''])[0]
                    if repo:
                        return self._json(wb.model_download.online(dict(action='variants', repo=repo), wb.MODELS, wb.CATALOG, None))
                    return self._json(wb.model_download.snapshot(wb.MODELS))
                if path == "/api/context-speeds":
                    return self._json(wb.bench_all.read(wb.bench_all.folder(wb) / "results.json"))
                if path == "/api/models":
                    return self._json({"ok": True, "models": wb.catalog()})
                if path == "/api/health":
                    return self._json({"ok": True, "pid": os.getpid(),
                                       "version": wb.WB_VERSION,
                                       "updating": (wb.HERE / ".update-online/pending.json").exists(),
                                       "setup": not (wb.ACCESS.record or os.environ.get("WB_TOKEN", "").strip()),
                                       "runtime_ok": wb.EXE.exists(),
                                       "gpu_modes": list(wb.GPU_MODES.keys())})
                if path == '/api/workbench-history':
                    state = wb.update_guard.state(wb.ROOT)
                    last = state.get('last', {})
                    return self._json(dict(ok=True, result=state.get('result'), pending=state['pending'],
                                           restore=last.get('old') if last.get('new') == wb.WB_VERSION else None))
                if path == "/api/workbench-update":
                    return self._json(wb.workbench_update(force=parse_qs(u.query).get('refresh') == ['1']))
                if path == "/api/log":
                    mid = parse_qs(u.query).get("id", [""])[0]
                    return self._send(200, wb.tail_log(mid), "text/plain; charset=utf-8")
                if path == '/api/engines/jobs':
                    with wb.ENGINE_LOCK:
                        jobs={k:{a:b for a,b in v.copy().items() if a!='lines'} for k,v in wb.ENGINE_JOBS.items()}
                    return self._json(dict(ok=True,jobs=jobs))
                if path == '/api/engines/card':
                    return self._json(wb.engine_card(parse_qs(u.query).get('engine',[''])[0]))
                if path == "/api/engines":
                    return self._json(wb.engines_status())
                if path == "/api/dir-browse":
                    return self._json(wb.dir_browse(parse_qs(u.query).get("path", [""])[0]))
                if path == "/api/engines/log":
                    eng = parse_qs(u.query).get("engine", [""])[0]
                    return self._send(200, wb.engine_log(eng), "text/plain; charset=utf-8")
                if path == "/api/engines/script":
                    eng = parse_qs(u.query).get("engine", [""])[0]
                    return self._send(200, wb.engine_install_script(eng), "text/plain; charset=utf-8")
                return self._json({"ok": False, "error": "not found"}, 404)
            except Exception as e:
                return self._json({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}, 500)

        def do_POST(self):
            if not wb._ADMIN_GATE.acquire(blocking=False):
                return self._json(dict(ok=False, error='有管理请求正在执行，请稍后再试'))
            try:
                if wb._RESTART_LOCK.locked() or (wb.HERE / '.update-online/pending.json').exists():
                    return self._json(dict(ok=False, error='工作台正在切换版本或重启，请稍候'))
                return self._admin_post()
            finally:
                wb._ADMIN_GATE.release()

        def _admin_post(self):
            if not self._origin_ok():
                return self._json({"ok": False, "error": "origin rejected"}, 403)
            u = urlparse(self.path)
            if u.path != "/api/login" and not self._token_ok(u):
                return self._json({"ok": False, "error": "token required", "code": 401}, 401)
            try:
                n = int(self.headers.get("Content-Length", "0") or 0)
                if n < 0 or n > 1048576:
                    return self._json({"ok": False}, 413)
                payload = json.loads(self.rfile.read(n).decode("utf-8")) if n else {}
            except Exception:
                payload = {}
            try:
                if u.path == "/api/login":
                    if self.client_address[0] not in ("127.0.0.1", "::1") and not isinstance(self.connection, ssl.SSLSocket):
                        return self._json({"ok": False, "error": "请通过本机或 HTTPS 反向代理登录"})
                    if self.headers.get_content_type() != "application/json":
                        return self._json({"ok": False}, 415)
                    return self._json(wb.ACCESS.login(self, payload))
                if wb.model_download.job.get("running") and u.path in ("/api/models-dir", "/api/benchmark", "/api/restart", "/api/shutdown"):
                    return self._json({"ok": False, "error": "请等待模型下载完成"})
                if u.path == "/api/benchmark":
                    if payload.get("action") == "stop":
                        (wb.bench_all.folder(wb) / "cancel").touch()
                        return self._json({"ok": True})
                    if payload.get("action") == "start":
                        return self._json(wb.bench_all.start(wb, model_id=payload.get("id")))
                    return self._json({"ok": False, "error": "无效测速操作"})
                if u.path != "/api/access-token" and wb.bench_all.status(wb)["running"]:
                    return self._json({"ok": False, "error": "请先停止测速，再执行此操作"})
                if u.path == "/api/model-download":
                    if payload.get('action'):
                        if not re.fullmatch('[0-9a-f]{12}', str(payload.get('owner', ''))):
                            payload['owner'] = ''
                        def refresh_download():
                            with wb._MODELS_LOCK:
                                wb._refresh_catalog()
                        return self._json(wb.model_download.online(payload, wb.MODELS, wb.CATALOG, refresh_download))
                    model = next((item for item in wb.CATALOG if item["id"] == payload.get("id")), None)
                    if not model:
                        return self._json({"ok": False, "error": "未知模型"})
                    if wb._dl_pct(wb._model_mp(model), model.get("weight_bytes") or 0) is not None:
                        return self._json({"ok": False, "error": "已有后台下载任务"})
                    return self._json(wb.model_download.start(model, wb.MODELS / model["file"], wb.MODELS))
                if u.path == "/api/start":
                    return self._json(wb.start_model(payload.get("id", ""), payload.get("gpu", "both"),
                                                  payload.get("ctx"), payload.get("vision"),
                                                  payload.get("engine"), payload.get("draft_n_max")))
                if u.path == "/api/switch":
                    return self._json(wb.switch_model(payload.get("id", ""), payload.get("gpu", "both"),
                                                   payload.get("ctx"), payload.get("vision"),
                                                   payload.get("engine"), payload.get("draft_n_max")))
                if u.path == "/api/stop":
                    return self._json(wb.stop_model(int(payload.get("pid", 0) or 0)))
                if u.path == "/api/workbench-update":
                    return self._json(wb.apply_workbench_update(expected=payload.get('version')))
                if u.path == '/api/workbench-rollback':
                    return self._json(wb.apply_workbench_update(rollback=True))
                if u.path == "/api/restart":
                    return self._json(wb.request_restart())
                if u.path == "/api/shutdown":
                    return self._json(wb.request_shutdown())
                if u.path == "/api/engines/cleanup":
                    return self._json(wb.engine_storage.cleanup(wb, payload))
                if u.path == "/api/engines/action":
                    return self._json(wb.engine_action(payload.get("engine", ""), payload.get("op", ""),payload.get("target")))
                if u.path == "/api/models/edit":
                    return self._json(wb.models_edit(payload))
                if u.path == "/api/models-dir":
                    return self._json(wb.save_models_dir(payload.get("path", "")))
                if u.path == "/api/access-token":
                    return self._json(wb.ACCESS.login(self, payload, reset=True))
                return self._json({"ok": False, "error": "not found"}, 404)
            except Exception as e:
                return self._json({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}, 500)

        def log_message(self, fmt, *args):
            """记录请求来源 IP，用于判断局域网请求是否真的到达后端。

            本机每 2 秒一次 /api/status 轮询太吵，直接跳过。
            """
            try:
                ip = self.client_address[0]
            except Exception:
                ip = "?"
            line = re.sub(r"\?[^ ]*", "?[redacted]", fmt % args if args else str(fmt))
            if ip in ("127.0.0.1", "::1") and "/api/status" in line:
                return
            try:
                sys.stderr.write("[%s] %s %s\n" % (datetime.now().strftime("%H:%M:%S"), ip, line))
                sys.stderr.flush()
            except Exception:
                pass
    return Handler
