"""The dashboard's HTTP layer: request checks, the JSON envelope, static files and the bounded server.

``RequestHandler`` answers every request; the API handlers are mixed in from api_*.py and the
route table from server.py (``make_handler``). Nothing here knows about Kodi beyond asking
whether something is playing.
"""
import json
import os
import posixpath
import socket
import threading
import time
import ipaddress
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import parse_qs, unquote, urlsplit
from typing import Any, Dict, Optional, Tuple

try:
    from .version import VERSION
    from .auth import authorized
    from .validation import redact, mask_query_secrets
    from .write_policy import RequestRefused, WriteRefused
    from .netconfig import host_allowed, is_loopback
    from .addon_index import AddonIndex
    from .kodi_api import translate
    from .backup import root_scope
    from .operation_records import CONTEXT, History, correlation, record, REFUSALS, next_step
except ImportError:
    from version import VERSION
    from auth import authorized
    from validation import redact, mask_query_secrets
    from write_policy import RequestRefused, WriteRefused
    from netconfig import host_allowed, is_loopback
    from addon_index import AddonIndex
    from kodi_api import translate
    from backup import root_scope
    from operation_records import CONTEXT, History, correlation, record, REFUSALS, next_step

MAX_HANDLERS = 16
# A request line and headers must arrive within this many seconds in total. The handler
# timeout only bounds each read, so a client sending one header line every few seconds
# could otherwise hold a handler slot for many minutes.
HEADER_DEADLINE = 5.0
BODY_DEADLINE = 20.0
# Handler slots one (non-loopback) client address may hold at once; browsers open at most 6.
MAX_HANDLERS_PER_CLIENT = 8


def profile_path():
    return os.path.normcase(os.path.realpath(translate("special://profile/")))


class AdminState:
    def __init__(self, kodi, config, web_root):
        self.kodi = kodi
        self.config = config
        self.profile_path = profile_path()
        self.retired = False
        data_dir = config.get("addon_data_dir")
        self.backup_directory = os.path.join(data_dir, "backups") if data_dir else None
        self.web_root = web_root
        self.index = AddonIndex(kodi)
        self.logs = []
        self.operations = History(os.path.join(data_dir or translate("special://profile/addon_data/service.kodi.addonadmin"), "operations"))

    def log(self, msg):
        safe = str(redact({"msg": msg})["msg"])
        self.logs.append("%s %s" % (time.strftime("%H:%M:%S"), safe))
        self.logs = self.logs[-300:]
        self.kodi.log(safe)


def _private_client(ip):
    try:
        addr = ipaddress.ip_address(ip)
        return bool(addr.is_private or addr.is_loopback)
    except ValueError:
        return False


def _reject_constant(name):
    # NaN and Infinity are not JSON: stored, they break the dashboard's JSON.parse.
    raise ValueError("Request body contains %s, which is not valid JSON" % name)


def _parse_float(text):
    # Out-of-range numbers (1e999) parse to infinity, which is no more JSON than Infinity.
    number = float(text)
    if number != number or number in (float("inf"), float("-inf")):
        raise ValueError("Request body contains a number out of range")
    return number


class AddonNotFound(LookupError):
    """The add-on named in the route is not installed (raised before the handler acts)."""


class ApiError(Exception):
    def __init__(self, status, code, message, details=None):
        super(ApiError, self).__init__(message)
        self.status, self.code, self.details = status, code, details


class RequestHandler(BaseHTTPRequestHandler):
    """Checks, envelope, dispatch and helpers shared by every API handler mixin.

    ``state`` (an ``AdminState``) and ``route_table`` are set by ``server.make_handler``.
    """
    server_version = "KodiManager/" + VERSION
    timeout = 20
    state: AdminState
    route_table: Tuple[Any, ...] = ()
    _body: Optional[Dict[str, Any]] = None

    def handle_one_request(self):
        # Close the connection if the request line and headers are not complete in time.
        self._header_lock = threading.Lock()
        self._header_state = "reading"
        deadline = getattr(self.server, "header_deadline", HEADER_DEADLINE)
        timer = threading.Timer(deadline, self._header_timeout)
        timer.daemon = True
        timer.start()
        try:
            BaseHTTPRequestHandler.handle_one_request(self)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True  # Disconnected clients cannot receive an error envelope.
        finally:
            timer.cancel()

    def _header_timeout(self):
        with self._header_lock:
            if self._header_state != "reading":
                return
            self._header_state = "expired"
        self.close_connection = True
        try:
            self.connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def parse_request(self):
        parsed = BaseHTTPRequestHandler.parse_request(self)
        with self._header_lock:
            expired = self._header_state == "expired"
            self._header_state = "done"
        if expired:
            # Headers cut short by the deadline: never act on them.
            self.close_connection = True
            return False
        return parsed

    def log_message(self, format, *args):
        # The request line can carry ?token=...: mask query secrets before logging.
        self.state.log(mask_query_secrets(format % args))

    # --- responses -------------------------------------------------------

    def _send(self, status, data, content_type="application/json"):
        body = data if isinstance(data, bytes) else json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def ok(self, data=None):
        payload = data if data is not None else {}
        try:
            json.dumps(payload)
        except (TypeError, ValueError) as exc:
            # Answer with an error envelope rather than dropping the connection mid-request.
            self.err(500, "server_error", "Result could not be encoded: %s" % exc)
            return
        meta = self._finish_operation("ok", "succeeded", data)
        self._send(200, {"ok": True, "data": payload, **meta})

    def err(self, status, code, message, details=None):
        started = getattr(self, "_action_started", False)
        outcome = "refused" if code in REFUSALS else "failed"
        # After a write starts, only a refusal the code raised on purpose (before the handler
        # returned) proves nothing changed; OS errors mapped onto refusal codes leave it unknown.
        # A RequestRefused marks even a bad_request as deliberate: it is raised before any write.
        deliberate = getattr(self, "_deliberate_refusal", False) and (
            code != "bad_request" or getattr(self, "_request_refused", False))
        if started and getattr(self, "_operation_write", False) and (code not in REFUSALS or not deliberate):
            outcome = "unknown"
        meta = self._finish_operation(code, outcome, getattr(self, "_operation_result", None))
        self._send(status, {"ok": False, "code": code,
                            "error": {"code": code, "message": str(redact(message)), "details": redact(details or {})}, **meta})

    def _finish_operation(self, code, outcome, result=None):
        if not getattr(self, "_operation_started", None):
            return {}
        if outcome == "succeeded" and isinstance(result, dict) and result.get("failed"):
            code, outcome = "operation_failed", "partial"
        row = record(self._operation_name, self._correlation_id, self._operation_started, code, outcome, result)
        context = CONTEXT.get()
        if context:
            row["backup_refs"] = list(dict.fromkeys(row["backup_refs"] + context["backup_refs"]))[:20]
        history = getattr(self.state, "operations", None)
        try:
            saved = history is not None and history.append(row)
        except Exception:
            saved = False
        if history is not None and not saved:
            history.available = False
        # Persistence is best effort. A completed action remains completed.
        return {"operation": row, "history_recorded": bool(saved), "next_step": next_step("outcome_unknown" if outcome == "unknown" else code) if code != "ok" else ""}

    # --- request checks ----------------------------------------------------

    def _target(self):
        """The request path, or None after answering 400 for a non-origin-form target."""
        raw = self.path
        if not raw.startswith("/") or raw.startswith("//"):
            self.err(400, "bad_request", "Request target must be a plain path")
            return None
        parts = urlsplit(raw)
        if parts.scheme or parts.netloc or parts.fragment:
            self.err(400, "bad_request", "Request target must be a plain path")
            return None
        path = parts.path
        decoded = unquote(path)
        segments = decoded.split("/")[1:]
        if "//" in path or "\\" in decoded or any(seg in (".", "..") for seg in segments) or "\x00" in decoded:
            self.err(400, "bad_request", "Request path is not normalised")
            return None
        return path

    def _client_allowed(self):
        if is_loopback(self.state.config.get("host")):
            return True
        if _private_client(self.client_address[0]):
            return True
        self._operation_started = None  # Outside callers must not churn the bounded history.
        self.err(403, "forbidden", "Non-private client rejected")
        return False

    def _host_allowed(self):
        if host_allowed(self.headers.get("Host"), self.state.config.get("host")):
            return True
        self._operation_started = None
        self.err(403, "host_not_allowed", "Use the TV's IP address, a .local name or localhost")
        return False

    def _origin_allowed(self):
        """Browsers send Origin on cross-site writes; the dashboard itself is same-origin."""
        origin = self.headers.get("Origin")
        if origin is None:
            return True
        host = (self.headers.get("Host") or "").strip().lower()
        try:
            parsed = urlsplit(origin.strip())
            origin_host = parsed.netloc.lower() if parsed.scheme in ("http", "https") else ""
        except ValueError:
            origin_host = ""
        if origin_host and host and origin_host == host:
            return True
        self.err(403, "origin_mismatch", "Cross-origin request rejected")
        return False

    def _auth(self, path):
        if path == "/api/bootstrap/status" and self._bootstrap_allowed():
            return True
        if path == "/api/identity/proof":
            return True  # Unauthenticated by design: it proves the server to a client, not the reverse.
        if not authorized(self.headers.get("Authorization"), self.state.config.get("auth_token")):
            self.err(401, "unauthorized", "Missing or invalid bearer token")
            return False
        if self.state.config.get("delete_installer_result_after_first_login"):
            try:
                os.remove(os.path.join(self.state.config.get("addon_data_dir", ""), "installer_result.json"))
            except Exception:
                pass
        return True

    def _bootstrap_allowed(self):
        data_dir = self.state.config.get("addon_data_dir", "")
        return os.path.exists(os.path.join(data_dir, "installer_seed.json")) and os.path.exists(os.path.join(data_dir, "installer_result.json"))

    # --- dispatch ----------------------------------------------------------

    def do_OPTIONS(self):
        # Same-origin dashboard: no CORS grant for other origins.
        self.send_response(204)
        self.send_header("Content-Length", "0")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PATCH(self):
        self._dispatch("PATCH")

    def _dispatch(self, method):
        supplied = self.headers.get("X-Correlation-ID")
        if supplied == self.state.config.get("auth_token"):
            supplied = None
        context = {"id": correlation(supplied), "backup_refs": []}
        token = CONTEXT.set(context)
        try:
            self._dispatch_inner(method, context)
        finally:
            CONTEXT.reset(token)

    def _dispatch_inner(self, method, context):
        self._body = None
        self._operation_started = time.monotonic()
        self._correlation_id = context["id"]
        self._operation_name = "unknown"
        self._operation_write = False
        self._action_started = False
        self._handler_returned = False
        self._deliberate_refusal = False
        self._request_refused = False
        self._operation_result = None
        # Outside clients and wrong Host names are turned away (unrecorded) before the
        # request target is even parsed, so they cannot add 400s to the history.
        if not self._client_allowed() or not self._host_allowed():
            return
        path = self._target()
        if path is None:
            return
        for route_method, pattern, name, needs_write, _ in self.route_table:
            if method == route_method and pattern.match(path):
                self._operation_name = name
                # Read-only POST routes (needs_write False) cannot leave an unknown outcome.
                self._operation_write = needs_write
                break
        is_api = path == "/api" or path.startswith("/api/")
        if not is_api:
            self._operation_started = None
            if method != "GET":
                self.err(404, "not_found", "Route not found")
                return
            try:
                self.static(path)
            except Exception as exc:
                self.err(500, "server_error", str(exc))
            return
        if method != "GET" and not self._origin_allowed():
            return
        if not self._auth(path):
            return
        self.route_api(method, path)

    def _require_write(self, name):
        config = self.state.config
        if config.get("write_enabled"):
            return
        # Use the connected peer, never Host or a forwarding header. Voice is
        # still a write: it opens Search and records the term in this profile.
        if (name == "search_voice" and config.get("allow_local_voice") is True
                and is_loopback(self.client_address[0])):
            return
        raise WriteRefused("Write Mode is disabled")

    def route_api(self, method, path):
        found = None
        for route_method, pattern, name, needs_write, value_code in self.route_table:
            if route_method != method:
                continue
            match = pattern.match(path)
            if match:
                found = (match, name, needs_write, value_code)
                break
        if found is None:
            self.err(404, "not_found", "Route not found")
            return
        match, name, needs_write, value_code = found
        try:
            self._check_context()
            if needs_write:
                self._require_write(name)
            if method in ("POST", "PATCH"):
                self.body()  # Validate framing before even handlers that take no body fields.
                self._check_context()
                if not self._auth(path):
                    return
                if needs_write:
                    self._require_write(name)
                try:
                    from .tvos_storage import require_active
                except ImportError:
                    from tvos_storage import require_active
                require_active()
            handler = getattr(self, "api_" + name.replace("-", "_"))
            backup_directory = getattr(self.state, "backup_directory", None)
            if backup_directory:
                with root_scope(backup_directory):
                    self._action_started = True
                    result = handler(**match.groupdict())
            else:
                self._action_started = True
                result = handler(**match.groupdict())
            self._operation_result = result
            self._handler_returned = True
            self._check_context()
        except ApiError as exc:
            self._deliberate_refusal = not self._handler_returned
            self.err(exc.status, exc.code, str(exc), exc.details)
        except WriteRefused as exc:
            self._deliberate_refusal = True
            self.err(403, exc.code, str(exc))
        except ValueError as exc:
            setting_id = getattr(exc, "setting_id", None)
            status, code = 400, value_code
            if isinstance(exc, RequestRefused) and not self._handler_returned:
                self._deliberate_refusal = self._request_refused = True
                status, code = exc.status, exc.code or value_code
            self.err(status, code, str(exc), {"setting_id": setting_id} if setting_id else None)
        except (LookupError, FileNotFoundError) as exc:
            if isinstance(exc, AddonNotFound) and not self._handler_returned:
                # The route's add-on lookup comes before any write: nothing changed.
                self._deliberate_refusal = True
            self.err(404, "not_found", exc.args[0] if exc.args and isinstance(exc.args[0], str) else "Not found")
        except Exception as exc:
            self.err(500, "server_error", str(exc))
        else:
            # A lost response cannot undo a completed action. Never send a second envelope.
            self.ok(result)

    def _check_context(self):
        if getattr(self.state, "retired", False):
            raise ApiError(409, "server_retired", "Manager service stopped; reconnect and inspect before retrying")
        expected = getattr(self.state, "profile_path", None)
        if expected is not None and profile_path() != expected:
            raise ApiError(409, "profile_changed", "Kodi profile changed; reconnect and inspect before retrying")

    def static(self, path):
        path = unquote(path)
        if path == "/":
            path = "/index.html"
        rel = posixpath.normpath(path).lstrip("/")
        full = os.path.abspath(os.path.join(self.state.web_root, rel))
        web_root = os.path.abspath(self.state.web_root)
        if os.path.commonpath([web_root, full]) != web_root or not os.path.isfile(full):
            self.err(404, "not_found", "File not found")
            return
        ctype = "text/html" if full.endswith(".html") else "text/css" if full.endswith(".css") else "application/javascript" if full.endswith(".js") else "application/octet-stream"
        with open(full, "rb") as fh:
            self._send(200, fh.read(), ctype)

    # --- helpers -----------------------------------------------------------

    def body(self):
        """The JSON request body as a dict ({} when empty); anything else is a 400."""
        if self._body is not None:
            return self._body
        try:
            length = int(self.headers.get("Content-Length", "0") or "0")
        except ValueError:
            raise ValueError("Invalid Content-Length") from None
        if length < 0 or length > 1000000 or self.headers.get("Transfer-Encoding"):
            raise ValueError("Request body must be at most 1 MB with a fixed length")
        raw = b""
        if length:
            lock, expired = threading.Lock(), threading.Event()
            finished = False

            def deadline():
                with lock:
                    if finished:
                        return
                    expired.set()
                try:
                    self.connection.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

            timer = threading.Timer(getattr(self.server, "body_deadline", BODY_DEADLINE), deadline)
            timer.daemon = True
            timer.start()
            try:
                raw = self.rfile.read(length)
            except (ConnectionAbortedError, ConnectionResetError):
                # Windows can signal a deadline shutdown as WSAECONNABORTED
                # instead of a short read. No handler has run at this point.
                self.close_connection = True
                raise ValueError("Request body is incomplete or timed out; no action performed") from None
            finally:
                with lock:
                    finished = True
                timer.cancel()
            if expired.is_set() or len(raw) != length:
                raise ValueError("Request body is incomplete or timed out; no action performed")
        try:
            data = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant,
                              parse_float=_parse_float) if length else {}
        except RecursionError:
            raise ValueError("Request body is nested too deeply") from None
        if not isinstance(data, dict):
            raise ValueError("Expected a JSON object.")
        self._body = data
        return data

    def query(self, name, default=""):
        return (parse_qs(urlsplit(self.path).query).get(name) or [default])[0]

    def _require_idle(self, message, status=400):
        try:
            from .tvos_storage import require_active
        except ImportError:
            from tvos_storage import require_active
        require_active()
        players = self.state.kodi.jsonrpc("Player.GetActivePlayers")
        self._check_context()
        if not isinstance(players, dict) or "error" in players or players.get("result") != []:
            # Code playback_active. Restores answer 409 because {"force": true} overrides them;
            # actions that cannot be forced keep their historic 400.
            raise ApiError(status, "playback_active", message)

    def _playback_started(self, every=2.0):
        """A should_stop callback: true once a player is active, asking Kodi at most every ``every`` s."""
        last = {"at": float("-inf"), "playing": False}

        def playing():
            now = time.monotonic()
            if now - last["at"] >= every:
                last["at"] = now
                players = self.state.kodi.jsonrpc("Player.GetActivePlayers")
                last["playing"] = not isinstance(players, dict) or "error" in players or players.get("result") != []
                try:
                    from . import tvos_storage
                except ImportError:
                    import tvos_storage
                if tvos_storage.is_tvos() and tvos_storage.application_active() is not True:
                    last["playing"] = True
            return last["playing"]
        return playing

    def _require_idle_unless_forced(self, message):
        force = self.body().get("force", False)
        if not isinstance(force, bool):
            raise ValueError("force must be boolean")
        if not force:
            self._require_idle(message, status=409)

    def _addon(self, aid):
        self.state.index.refresh()
        addon = self.state.index.get(aid)
        self._check_context()
        if not addon:
            raise AddonNotFound("Add-on not found")
        return addon


class BoundedThreadingHTTPServer(ThreadingHTTPServer):
    """Daemon handler threads, at most MAX_HANDLERS at once.

    When every slot stays busy the connection is closed instead of queueing an
    unbounded number of threads that each wait on Kodi.
    """
    daemon_threads = True
    # Never join handler threads on close: one may be blocked in a Kodi call
    # while a profile change holds Kodi's GUI lock.
    block_on_close = False
    max_handlers = MAX_HANDLERS
    max_per_client = MAX_HANDLERS_PER_CLIENT
    header_deadline = HEADER_DEADLINE
    slot_wait = 5.0

    def __init__(self, *args, **kwargs):
        self._slots = threading.BoundedSemaphore(self.max_handlers)
        self.stopping = threading.Event()
        self._clients = {}
        self._clients_lock = threading.Lock()
        ThreadingHTTPServer.__init__(self, *args, **kwargs)

    def client_key(self, client_address):
        """The address a per-client limit applies to; None (no limit) for loopback clients,
        which share one address and are bounded by the header deadline instead."""
        host = client_address[0] if client_address else ""
        return None if is_loopback(host) else host

    def _claim_client(self, key):
        if key is None:
            return True
        with self._clients_lock:
            if self._clients.get(key, 0) >= self.max_per_client:
                return False
            self._clients[key] = self._clients.get(key, 0) + 1
            return True

    def _release_client(self, key):
        if key is None:
            return
        with self._clients_lock:
            left = self._clients.get(key, 0) - 1
            if left > 0:
                self._clients[key] = left
            else:
                self._clients.pop(key, None)

    def _acquire_slot(self):
        deadline = time.monotonic() + self.slot_wait
        while not self.stopping.is_set():
            left = max(0.0, deadline - time.monotonic())
            if self._slots.acquire(timeout=min(.1, left)):
                if self.stopping.is_set():
                    self._slots.release()
                    return False
                return True
            if left <= .1:
                return False
        return False

    def process_request(self, request, client_address):
        key = self.client_key(client_address)
        # One client may not take every slot: refuse at once rather than block accepting others.
        if not self._claim_client(key):
            self.shutdown_request(request)
            return
        if not self._acquire_slot():
            self._release_client(key)
            self.shutdown_request(request)
            return
        try:
            ThreadingHTTPServer.process_request(self, request, client_address)
        except Exception:
            self._slots.release()
            self._release_client(key)
            raise

    def process_request_thread(self, request, client_address):
        try:
            ThreadingHTTPServer.process_request_thread(self, request, client_address)
        finally:
            self._slots.release()
            self._release_client(self.client_key(client_address))
