#!/usr/bin/env python3
"""Serve a local browser interface for the supported CCF and AWC commands."""

import argparse
import hmac
import json
import os
from pathlib import Path
import secrets
import stat
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit
import webbrowser


ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "ui"
OUTPUT_LIMIT = 256 * 1024
CCF = [
    ("list-projects", "List projects", False),
    ("show-context", "Show CCF context", False),
    ("configure-access-profile", "Configure SSH access profile", True),
    ("configure-standalone-profile", "Configure standalone profile", True),
    ("configure-catalog", "Configure catalog", True),
    ("list-catalogs", "List catalogs", False),
    ("configure-repository", "Configure repository", True),
    ("list-repositories", "List repositories", False),
    ("configure-catalog-app", "Configure catalog application", True),
    ("list-catalog-apps", "List catalog applications", False),
    ("install-project-app", "Install project application", True),
    ("list-project-apps", "List project applications", False),
    ("configure-robot-user", "Configure robot user", True),
    ("configure-project", "Configure project", True),
]
AWC = [
    ("configure-ccf-prerequisites-for-awc", "Configure CCF prerequisites", True, "config"),
    ("deploy-ccf-cluster", "Deploy AWC cluster", True, "config"),
    ("install-awc-app", "Install AWC application", True, "config"),
    ("install-from-ccf", "Install AWC from CCF", True, "config"),
    ("deploy-data-service", "Deploy data service", True, "config"),
    ("install-maui", "Install Workspaces and Maui", True, "config"),
    ("list-data-services", "List data services", False, "env"),
    ("install-awc-with-helm", "Install AWC with Helm variables", True, "vars"),
    ("install-with-vars", "Install AWC with separate variables", True, "method"),
    ("deploy-data-service-with-vars", "Deploy data service with variables", True, "env-vars"),
    ("register-storage-service", "Register storage service", True, "vars"),
    ("reconcile-data-service-roles", "Reconcile data-service roles", True, "vars"),
]
OPERATIONS = {
    **{"ccf:" + name: {"id": "ccf:" + name, "group": "CCF", "label": label,
                       "modifies": modifies, "input": "env"} for name, label, modifies in CCF},
    **{"awc:" + name: {"id": "awc:" + name, "group": "AWC", "label": label,
                       "modifies": modifies, "input": kind} for name, label, modifies, kind in AWC},
}
ASSETS = {"/": ("index.html", "text/html; charset=utf-8"),
          "/app.js": ("app.js", "text/javascript; charset=utf-8"),
          "/style.css": ("style.css", "text/css; charset=utf-8")}


def private_file(value):
    if not isinstance(value, str) or not value.strip() or "\0" in value or "\n" in value:
        raise ValueError("Provide a private configuration file path.")
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = ROOT / path
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise ValueError("Files must be user-owned, regular, non-symlink and mode 0600.")
    return str(path)


def command_for(data):
    if not isinstance(data, dict) or set(data) - {"operation", "config", "vars", "method", "confirmed"}:
        raise ValueError("Invalid operation request.")
    operation = OPERATIONS.get(data.get("operation"))
    if operation is None:
        raise ValueError("Select an available operation.")
    if operation["modifies"] and data.get("confirmed") is not True:
        raise ValueError("Confirm the infrastructure change before running it.")
    program, action = operation["id"].split(":", 1)
    command = [str(ROOT / program), action]
    env = os.environ.copy()
    kind = operation["input"]
    if kind in ("env", "env-vars", "config"):
        config = private_file(data.get("config"))
        if kind == "config":
            command.extend(["--config", config])
        else:
            env["AWC_ENV_FILE"] = config
    if kind in ("vars", "env-vars", "method"):
        values = data.get("vars")
        if not isinstance(values, list) or not values or len(values) > 10:
            raise ValueError("Provide one or more private variables files.")
        if kind in ("vars", "method") and len(values) != 1:
            raise ValueError("This operation accepts exactly one variables file.")
        if kind == "method":
            method = data.get("method")
            if method not in ("catalog", "helm"):
                raise ValueError("Choose catalog or Helm.")
            command.extend(["--method", method])
        for value in values:
            command.extend(["--vars", private_file(value)])
    return command, env


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, address):
        super().__init__(address, Handler)
        self.token = secrets.token_urlsafe(32)
        self.origin = "http://127.0.0.1:" + str(self.server_port)
        self.lock = threading.Lock()
        self.job = None

    def run_job(self, command, env):
        try:
            process = subprocess.Popen(command, cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=0)
            while True:
                chunk = process.stdout.read(4096)
                if not chunk:
                    break
                with self.lock:
                    self.job["output"] = (self.job["output"] + chunk)[-OUTPUT_LIMIT:]
            code = process.wait()
            with self.lock:
                self.job["status"], self.job["exit_code"] = "finished", code
        except OSError:
            with self.lock:
                self.job["status"], self.job["exit_code"] = "failed", None
                self.job["error"] = "Unable to start the operation. Check local dependencies."


class Handler(BaseHTTPRequestHandler):
    server_version = "OperationsUI"
    sys_version = ""

    def log_message(self, format, *args):
        pass

    def response(self, status, body, content_type="application/json; charset=utf-8"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(body)

    def json_response(self, status, value):
        self.response(status, json.dumps(value).encode("utf-8"))

    def allowed_host(self):
        return self.headers.get("Host") == self.server.origin.removeprefix("http://")

    def authorized(self):
        token = self.headers.get("X-Operations-Token", "")
        return token.isascii() and hmac.compare_digest(token, self.server.token)

    def do_GET(self):
        path = urlsplit(self.path).path
        if not self.allowed_host():
            return self.json_response(403, {"error": "Invalid host."})
        if path in ASSETS:
            name, content_type = ASSETS[path]
            return self.response(200, (STATIC / name).read_bytes(), content_type)
        if not self.authorized():
            return self.json_response(403, {"error": "Invalid local session."})
        if path == "/api/operations":
            return self.json_response(200, {"operations": list(OPERATIONS.values())})
        if path == "/api/run":
            with self.server.lock:
                job = dict(self.server.job) if self.server.job else None
            if job:
                job["output"] = job["output"].decode("utf-8", errors="replace")
            return self.json_response(200, {"job": job})
        return self.json_response(404, {"error": "Not found."})

    def do_POST(self):
        if (not self.allowed_host() or self.headers.get("Origin") != self.server.origin
                or not self.authorized()):
            return self.json_response(403, {"error": "Invalid local session or origin."})
        if urlsplit(self.path).path != "/api/run":
            return self.json_response(404, {"error": "Not found."})
        if self.headers.get_content_type() != "application/json":
            return self.json_response(415, {"error": "JSON input is required."})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 16384:
                raise ValueError("Invalid request size.")
            data = json.loads(self.rfile.read(length))
            command, env = command_for(data)
        except ValueError as error:
            return self.json_response(400, {"error": str(error)})
        except (TypeError, OSError):
            return self.json_response(400, {"error": "Cannot read the input file. Check its path and permissions."})
        with self.server.lock:
            if self.server.job and self.server.job["status"] == "running":
                return self.json_response(409, {"error": "Another operation is running."})
            self.server.job = {"operation": data["operation"], "status": "running", "output": b""}
        threading.Thread(target=self.server.run_job, args=(command, env), daemon=True).start()
        return self.json_response(202, {"status": "running"})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=0, help="Local port (default: choose an available port)")
    parser.add_argument("--no-browser", action="store_true", help="Print the URL without opening a browser")
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("port must be between 0 and 65535")
    server = Server(("127.0.0.1", args.port))
    url = server.origin + "/#" + server.token
    print("Local operations interface:", url, flush=True)
    print("Keep this URL private. Press Ctrl-C to stop the interface.", flush=True)
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
