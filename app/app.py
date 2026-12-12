import sys
import legacy_ui
import node_routes
import archive_routes
import account_routes
import peer_routes
import system_routes
import integration_routes
import dashboard_routes
import base64
import html
import hashlib
import hmac
import io
import ipaddress
import json
import os
import re
import secrets
import shlex
import sqlite3
import socket
import struct
import shutil
import subprocess
import tarfile
import tempfile
import threading
import time
from contextlib import closing
from starlette.concurrency import run_in_threadpool
import login_guard
from panel_stats import record_samples, users_with_totals
import urllib.error
import urllib.request
import zlib
from pathlib import Path

import docker
import qrcode
from api_keys_store import create_api_key, delete_api_key, init_api_keys, list_api_keys, valid_api_key
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials


APP_DIR = Path("/app")
DATA_DIR = APP_DIR / "data"
CLIENTS_DIR = APP_DIR / "clients"
BACKUPS_DIR = APP_DIR / "backups"
DB_PATH = DATA_DIR / "panel.db"
AUTO_BACKUP_INTERVALS = (1, 6, 12, 24, 48, 168)
AUTO_BACKUP_DEFAULTS = {
    "enabled": False,
    "interval_hours": 24,
    "keep_last": 7,
    "last_run_at": 0,
}
AUTO_BACKUP_LOCK = threading.Lock()
AUTO_BACKUP_THREAD_STARTED = False

PANEL_USER = os.getenv("PANEL_USER", "admin")
PANEL_PASSWORD = os.getenv("PANEL_PASSWORD", "admin")
ENDPOINT_HOST = os.getenv("ENDPOINT_HOST", "cz-prg-01.nodax.eu")
PANEL_HOST = os.getenv("PANEL_HOST", ENDPOINT_HOST).strip() or ENDPOINT_HOST
VPN_ENDPOINT_HOST = os.getenv("VPN_ENDPOINT_HOST", ENDPOINT_HOST).strip() or ENDPOINT_HOST
VPN_EGRESS_IP = os.getenv("VPN_EGRESS_IP", "").strip()
DNS_SERVERS = os.getenv("DNS_SERVERS", "1.1.1.1, 1.0.0.1")
SESSION_SECRET = os.getenv("SESSION_SECRET", PANEL_PASSWORD + ENDPOINT_HOST)
SESSION_COOKIE = "3wg_session"
SESSION_VERSION = "v3"
SESSION_TTL = 12 * 3600
COOKIE_SECURE = os.getenv("SESSION_HTTPS_ONLY", "1") == "1"
RUNTIME_CACHE = {}
_CACHE_LOCKS = {}
_CACHE_GUARD = threading.Lock()
_CACHE_EPOCH = 0
RUNTIME_CACHE_TTL_SECONDS = float(os.getenv("RUNTIME_CACHE_TTL_SECONDS", "3"))
PORT_CACHE_TTL_SECONDS = float(os.getenv("PORT_CACHE_TTL_SECONDS", "30"))
VERSION_FILE = APP_DIR / "VERSION"
APP_VERSION = os.getenv("APP_VERSION", VERSION_FILE.read_text(encoding="utf-8").strip() if VERSION_FILE.exists() else "v1.3.0")
VERSION_REPOSITORY = os.getenv("VERSION_REPOSITORY", "dblack-adminix/3wg-panel")
VERSION_CHECK_URL = os.getenv("VERSION_CHECK_URL", f"https://api.github.com/repos/{VERSION_REPOSITORY}/tags")
VERSION_CHECK_TTL_SECONDS = float(os.getenv("VERSION_CHECK_TTL_SECONDS", "3600"))
VERSION_CACHE = {"checked_at": 0.0, "payload": None}
METRICS_ENABLED = os.getenv("METRICS_ENABLED", "0") == "1"
METRICS_REQUIRE_TOKEN = os.getenv("METRICS_REQUIRE_TOKEN", "1") == "1"
METRICS_TOKEN = os.getenv("METRICS_TOKEN", "")
TELEGRAM_ENABLED = os.getenv("TELEGRAM_ENABLED", "0") == "1"
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
UPDATE_RUNNER_ENABLED = os.getenv("UPDATE_RUNNER_ENABLED", "1") == "1"
UPDATE_RUNNER_SOCKET = os.getenv("UPDATE_RUNNER_SOCKET", "/app/run/update-runner.sock")
MIGRATION_RUNNER_ENABLED = os.getenv("MIGRATION_RUNNER_ENABLED", "1") == "1"
MIGRATION_RUNNER_SOCKET = os.getenv("MIGRATION_RUNNER_SOCKET", "/app/run/migration-runner.sock")
PANEL_CONTAINER = os.getenv("PANEL_CONTAINER", "3wg-panel")
FORNEX_VPN_PORTS = (
    "20, 21, 53, 80, 88, 110, 123, 143, 389, 443, 464, 500, "
    "587, 636, 749, 853, 993, 995, 1116-1150, 1863, "
    "3074-3079, 3268, 3269, 3283, 3306, 3389, 3478-3480, "
    "3658, 3689, 3724, 4000, 4379, 4380, 4398, 4500, 5165, "
    "5222, 5223, 5228-5230, 5235-5236, 5269, 5280"
)

PROTOCOLS = {
    "wireguard": {
        "title": "WireGuard",
        "container": os.getenv("WG_CONTAINER", "amnezia-wireguard"),
        "interface": os.getenv("WG_INTERFACE", "wg0"),
        "tool": "wg",
        "port": os.getenv("WG_PORT", "38129"),
        "config_path": os.getenv("WG_CONFIG_PATH", "/opt/amnezia/wireguard/wg0.conf"),
        "network": os.getenv("WG_NETWORK", "10.8.1.0/24"),
        "client_dir": CLIENTS_DIR / "wireguard",
        "backup_dir": BACKUPS_DIR / "wireguard",
    },
    "amneziawg": {
        "title": "AmneziaWG",
        "container": os.getenv("AWG_CONTAINER", "amnezia-awg2"),
        "interface": os.getenv("AWG_INTERFACE", "awg0"),
        "tool": "awg",
        "port": os.getenv("AWG_PORT", "42300"),
        "config_path": os.getenv("AWG_CONFIG_PATH", "/opt/amnezia/awg/awg0.conf"),
        "network": os.getenv("AWG_NETWORK", "10.8.1.0/24"),
        "client_dir": CLIENTS_DIR / "amneziawg",
        "backup_dir": BACKUPS_DIR / "amneziawg",
    },
}

AWG_MASK = {
    "Jc": "4",
    "Jmin": "10",
    "Jmax": "50",
    "S1": "54",
    "S2": "15",
    "S3": "36",
    "S4": "6",
    "H1": "718013012-1127562760",
    "H2": "1324176905-1725339417",
    "H3": "1781297739-2028576119",
    "H4": "2052615782-2092742079",
}

# Важно: для мобильного AmneziaWG убираем <r 2>, оставляем чистый <b ...>
AWG_I1_NATIVE = "<b 0x858000010001000000000669636c6f756403636f6d0000010001c00c000100010000105a00044d583737>"

from edition import IS_EASY, PRODUCT_NAME, easy_page_allowed, easy_route_allowed

if IS_EASY and (PANEL_PASSWORD in ('', 'admin') or not os.getenv('SESSION_SECRET')):
    raise RuntimeError('Easy Core requires PANEL_PASSWORD and SESSION_SECRET')
if IS_EASY:
    SESSION_COOKIE = '3wg_easy_session'

app = FastAPI(title=PRODUCT_NAME)
security = HTTPBasic(auto_error=False)





def password_hash(password: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", str(password).encode("utf-8"), salt.encode("utf-8"), 200_000)
    return f"pbkdf2_sha256${salt}${digest.hex()}"


def password_verify(password: str, stored: str) -> bool:
    try:
        algo, salt, expected = str(stored or "").split("$", 2)
    except ValueError:
        return False
    if algo != "pbkdf2_sha256":
        return False
    return secrets.compare_digest(password_hash(password, salt), stored)


def make_user_session(username: str, role: str) -> str:
    expires = int(time.time()) + SESSION_TTL
    payload = f"{SESSION_VERSION}:{username}:{role}:{expires}:{secrets.token_hex(16)}"
    if username == PANEL_USER:
        key = SESSION_SECRET + (panel_setting_get('admin_password_hash') or '')
    else:
        with db() as conn:
            row = conn.execute('SELECT id,password_hash FROM panel_users WHERE username=?', (username,)).fetchone()
        if not row:
            raise ValueError('Unknown session account')
        key = f"{SESSION_SECRET}:{row['id']}:{row['password_hash']}"
    sig = hmac.new(key.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}:{sig}"


def verify_user_session(token: str) -> dict | None:
    parts = str(token or "").split(":")
    if len(parts) != 6 or parts[0] != SESSION_VERSION or len(parts[3]) > 12:
        return None
    if not parts[3].isascii() or not parts[3].isdigit() or int(parts[3]) <= time.time():
        return None
    payload = ":".join(parts[:5])
    username, role = parts[1], parts[2]
    if username == PANEL_USER:
        if role != "admin":
            return None
        key = SESSION_SECRET + (panel_setting_get('admin_password_hash') or '')
    else:
        if IS_EASY:
            return None
        with db() as conn:
            row = conn.execute(
                "SELECT * FROM panel_users WHERE username = ? AND enabled = 1", (username,)
            ).fetchone()
        if not row or row['role'] != role:
            return None
        key = f"{SESSION_SECRET}:{row['id']}:{row['password_hash']}"
    sig = hmac.new(key.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    if not secrets.compare_digest(sig.encode(), parts[5].encode()):
        return None
    if username == PANEL_USER:
        return admin_user()
    if row["expires_at"] and int(row["expires_at"]) <= int(time.time()):
        return None
    return user_payload(row)


def admin_user() -> dict:
    return {
        "id": None,
        "username": PANEL_USER,
        "role": "admin",
        "peer_limit": None,
        "expires_at": None,
        "expiration": api_expiration_payload(None, True),
        "enabled": True,
        "is_admin": True,
        "is_env_admin": True,
    }


def user_payload(row) -> dict:
    traffic_limit_bytes = int(row["traffic_limit_bytes"]) if "traffic_limit_bytes" in row.keys() and row["traffic_limit_bytes"] else 0
    expires_at = int(row["expires_at"]) if "expires_at" in row.keys() and row["expires_at"] else None
    return {
        "id": int(row["id"]),
        "username": row["username"],
        "role": row["role"],
        "peer_limit": int(row["peer_limit"]),
        "expires_at": expires_at,
        "expiration": api_expiration_payload(expires_at, bool(row["enabled"])),
        "traffic_limit_bytes": traffic_limit_bytes,
        "traffic_limit": api_user_traffic_limit_payload(int(row["id"]), traffic_limit_bytes),
        "enabled": bool(row["enabled"]),
        "created_at": int(row["created_at"]),
        "is_admin": row["role"] == "admin",
        "is_env_admin": False,
    }


def authenticate_user(username: str, password: str) -> dict | None:
    if secrets.compare_digest(username.encode('utf-8'), PANEL_USER.encode('utf-8')):
        stored = panel_setting_get('admin_password_hash')
        valid = password_verify(password, stored) if stored else secrets.compare_digest(password.encode('utf-8'), PANEL_PASSWORD.encode('utf-8'))
        return admin_user() if valid else None
    if IS_EASY:
        return None
    with db() as conn:
        row = conn.execute(
            "SELECT * FROM panel_users WHERE username = ? AND enabled = 1",
            (username,),
        ).fetchone()
    if row and row["expires_at"] and int(row["expires_at"]) <= int(time.time()):
        return None
    if row and password_verify(password, row["password_hash"]):
        return user_payload(row)
    return None


def version_tuple(value: str) -> tuple[int, int, int]:
    match = re.search(r"v?(\d+)\.(\d+)\.(\d+)", str(value or ""))
    if not match:
        return (0, 0, 0)
    return tuple(int(part) for part in match.groups())


def fetch_latest_version() -> dict:
    req = urllib.request.Request(
        VERSION_CHECK_URL,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"3wg-panel/{APP_VERSION}",
        },
    )
    with urllib.request.urlopen(req, timeout=4) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    tags = []
    for item in data if isinstance(data, list) else []:
        name = str(item.get("name", "")).strip()
        if version_tuple(name) != (0, 0, 0):
            tags.append(name)

    if not tags:
        raise RuntimeError("GitHub tags response does not contain semantic versions")

    latest = max(tags, key=version_tuple)
    current_tuple = version_tuple(APP_VERSION)
    latest_tuple = version_tuple(latest)
    if current_tuple < latest_tuple:
        state = "outdated"
    elif current_tuple > latest_tuple:
        state = "ahead"
    else:
        state = "latest"

    return {
        "ok": True,
        "current": APP_VERSION,
        "latest": latest,
        "state": state,
        "repository": VERSION_REPOSITORY,
        "checked_at": int(time.time()),
    }


def cached_version_status() -> dict:
    now = time.time()
    cached = VERSION_CACHE.get("payload")
    if cached and now - float(VERSION_CACHE.get("checked_at", 0)) < VERSION_CHECK_TTL_SECONDS:
        return cached

    try:
        payload = fetch_latest_version()
    except (urllib.error.URLError, TimeoutError, RuntimeError, ValueError, json.JSONDecodeError) as exc:
        payload = {
            "ok": False,
            "current": APP_VERSION,
            "latest": None,
            "state": "unknown",
            "repository": VERSION_REPOSITORY,
            "checked_at": int(now),
            "error": str(exc),
        }

    VERSION_CACHE["checked_at"] = now
    VERSION_CACHE["payload"] = payload
    return payload


def github_web_repository_url(repo: str | None = None) -> str:
    value = str(repo or VERSION_REPOSITORY or "").strip().rstrip("/")
    if value.startswith("http://") or value.startswith("https://"):
        return value
    return f"https://github.com/{value.lstrip('/')}"


def update_runner_request(command: str, request_timeout: int = 5, **extra) -> dict:
    payload = {"command": command, **extra}
    sock_path = Path(UPDATE_RUNNER_SOCKET)
    if not UPDATE_RUNNER_ENABLED:
        raise RuntimeError("UI update runner disabled")
    if not sock_path.exists():
        raise RuntimeError(f"Update runner socket not found: {UPDATE_RUNNER_SOCKET}")
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    client.settimeout(request_timeout)
    try:
        client.connect(str(sock_path))
        client.sendall((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
        data = b""
        while not data.endswith(b"\n"):
            chunk = client.recv(65536)
            if not chunk:
                break
            data += chunk
    finally:
        client.close()
    if not data:
        raise RuntimeError("Update runner returned empty response")
    response = json.loads(data.decode("utf-8"))
    if not response.get("ok"):
        raise RuntimeError(str(response.get("error") or "Update runner error"))
    return response


def update_runner_status() -> dict | None:
    try:
        return update_runner_request("status")
    except (OSError, RuntimeError, ValueError, json.JSONDecodeError):
        return None


def empty_update_job() -> dict:
    return {"running": False, "started_at": None, "finished_at": None, "exit_code": None, "log": []}


def update_runner_payload() -> dict:
    sock_path = Path(UPDATE_RUNNER_SOCKET)
    exists = sock_path.exists()
    status = update_runner_status() if UPDATE_RUNNER_ENABLED and exists else None
    runner = status.get("runner") if status else {}
    script_exists = bool(runner.get("script_exists")) if runner else False
    can_run = bool(UPDATE_RUNNER_ENABLED and exists and script_exists)
    if not UPDATE_RUNNER_ENABLED:
        reason = "UI update runner disabled"
    elif not exists:
        reason = f"Runner socket not found: {UPDATE_RUNNER_SOCKET}"
    elif not status:
        reason = "Runner socket is not responding"
    elif not script_exists:
        reason = f"Update script not found: {runner.get('update_script') or 'unknown'}"
    else:
        reason = "ready"
    return {
        "enabled": UPDATE_RUNNER_ENABLED,
        "path": runner.get("update_script") or UPDATE_RUNNER_SOCKET,
        "socket": UPDATE_RUNNER_SOCKET,
        "base": runner.get("base"),
        "log_path": runner.get("log_path"),
        "pid": runner.get("pid"),
        "exists": exists,
        "can_run": can_run,
        "reason": reason,
        "confirm_text": "UPDATE",
    }


def update_job_payload() -> dict:
    status = update_runner_status()
    if status and isinstance(status.get("job"), dict):
        job = status["job"]
        return {
            "running": bool(job.get("running")),
            "started_at": job.get("started_at"),
            "finished_at": job.get("finished_at"),
            "exit_code": job.get("exit_code"),
            "log": list(job.get("log") or [])[-240:],
        }
    return empty_update_job()


def migration_runner_request(command: str, **extra) -> dict:
    payload = {"command": command, **extra}
    sock_path = Path(MIGRATION_RUNNER_SOCKET)
    if not MIGRATION_RUNNER_ENABLED:
        raise RuntimeError("Migration runner disabled")
    if not sock_path.exists():
        raise RuntimeError(f"Migration runner socket not found: {MIGRATION_RUNNER_SOCKET}")
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    client.settimeout(5)
    try:
        client.connect(str(sock_path))
        client.sendall((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
        data = b""
        while not data.endswith(b"\n"):
            chunk = client.recv(65536)
            if not chunk:
                break
            data += chunk
    finally:
        client.close()
    if not data:
        raise RuntimeError("Migration runner returned empty response")
    response = json.loads(data.decode("utf-8"))
    if not response.get("ok"):
        raise RuntimeError(str(response.get("error") or "Migration runner error"))
    return response


def migration_runner_status() -> dict | None:
    try:
        return migration_runner_request("status")
    except (OSError, RuntimeError, ValueError, json.JSONDecodeError):
        return None


def empty_migration_job() -> dict:
    return {"running": False, "started_at": None, "finished_at": None, "exit_code": None, "log": []}


def migration_runner_payload() -> dict:
    sock_path = Path(MIGRATION_RUNNER_SOCKET)
    exists = sock_path.exists()
    status = migration_runner_status() if MIGRATION_RUNNER_ENABLED and exists else None
    runner = status.get("runner") if status else {}
    can_run = bool(MIGRATION_RUNNER_ENABLED and exists and status)
    if not MIGRATION_RUNNER_ENABLED:
        reason = "Migration runner disabled"
    elif not exists:
        reason = f"Migration runner socket not found: {MIGRATION_RUNNER_SOCKET}"
    elif not status:
        reason = "Migration runner is not responding"
    else:
        reason = "ready"
    return {
        "enabled": MIGRATION_RUNNER_ENABLED,
        "socket": MIGRATION_RUNNER_SOCKET,
        "base": runner.get("base"),
        "log_path": runner.get("log_path"),
        "pid": runner.get("pid"),
        "sshpass": bool(runner.get("sshpass")),
        "exists": exists,
        "can_run": can_run,
        "reason": reason,
        "confirm_text": "MIGRATE",
    }


def migration_job_payload() -> dict:
    status = migration_runner_status()
    if status and isinstance(status.get("job"), dict):
        job = status["job"]
        return {
            "running": bool(job.get("running")),
            "started_at": job.get("started_at"),
            "finished_at": job.get("finished_at"),
            "exit_code": job.get("exit_code"),
            "log": list(job.get("log") or [])[-240:],
        }
    return empty_migration_job()


def update_status_payload() -> dict:
    version = cached_version_status()
    latest = version.get("latest")
    current = version.get("current") or APP_VERSION
    repo = github_web_repository_url(version.get("repository") or VERSION_REPOSITORY)
    return {
        "ok": True,
        "version": version,
        "runner": update_runner_payload(),
        "job": update_job_payload(),
        "links": {
            "repository": repo,
            "tags": f"{repo}/tags",
            "compare": f"{repo}/compare/{current}...{latest}" if latest else None,
            "changelog": f"{repo}/releases/tag/{latest}" if latest else None,
        },
    }


def auth(request: Request, credentials: HTTPBasicCredentials = Depends(security)):
    cookie_token = request.cookies.get(SESSION_COOKIE)

    session_user = verify_user_session(cookie_token or "")
    if session_user:
        return session_user

    if credentials is not None:
        ticket = login_guard.reserve(request)
        login_user = authenticate_user(credentials.username, credentials.password)
        if login_user:
            login_guard.success(ticket)
            return login_user

    raise HTTPException(
        status_code=303,
        detail="Login required",
        headers={"Location": "/login"},
    )


def login_html(error: str = "") -> str:
    err = ""
    if error:
        err = f'<div class="login-error">{html.escape(error)}</div>'

    return f"""<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<title>3WG Core Login</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
:root {{
  --bg:#070b12;
  --card:#101827;
  --line:#283247;
  --text:#e9eefc;
  --muted:#8d9ab0;
  --orange:#ff8c00;
  --green:#c8ff00;
  --red:#ff5b6c;
}}
*{{box-sizing:border-box}}
body{{
  margin:0;
  min-height:100vh;
  display:flex;
  align-items:center;
  justify-content:center;
  background:
    radial-gradient(circle at 20% 20%, rgba(39,217,255,.12), transparent 28%),
    radial-gradient(circle at 80% 70%, rgba(200,255,0,.09), transparent 28%),
    var(--bg);
  color:var(--text);
  font-family:Inter,Arial,sans-serif;
}}
.login-card{{
  width:100%;
  max-width:430px;
  background:linear-gradient(180deg,#121b2a,#0d141f);
  border:1px solid var(--line);
  border-radius:24px;
  padding:30px;
  box-shadow:0 30px 120px rgba(0,0,0,.55);
}}
.logo{{
  font-size:30px;
  font-weight:900;
  letter-spacing:.08em;
  margin-bottom:8px;
}}
.sub{{
  color:var(--muted);
  margin-bottom:26px;
}}
label{{
  display:block;
  color:#b8c4d6;
  margin:16px 0 8px;
  font-weight:700;
}}
input{{
  width:100%;
  padding:14px 15px;
  border-radius:14px;
  border:1px solid #344052;
  background:#080e17;
  color:#fff;
  font-size:16px;
  outline:none;
}}
input:focus{{
  border-color:var(--orange);
}}
button{{
  width:100%;
  margin-top:22px;
  padding:14px 16px;
  border:0;
  border-radius:14px;
  background:var(--orange);
  color:#111;
  font-weight:900;
  font-size:16px;
  cursor:pointer;
}}
.login-error{{
  background:rgba(255,91,108,.1);
  border:1px solid rgba(255,91,108,.45);
  color:#ff9aa5;
  border-radius:14px;
  padding:12px;
  margin-bottom:16px;
}}
.footer{{
  margin-top:20px;
  color:var(--muted);
  font-size:13px;
  text-align:center;
}}
.badge{{
  display:inline-block;
  color:var(--green);
  border:1px solid rgba(200,255,0,.4);
  background:rgba(200,255,0,.08);
  padding:5px 9px;
  border-radius:999px;
  font-size:12px;
  font-weight:900;
  margin-bottom:18px;
}}
</style>
<link rel="stylesheet" href="/theme.css?v=3">
</head>
<body>
  <form class="login-card" method="post" action="/login">
    <div class="badge">3WG CORE</div>
    <div class="logo">3WG Core</div>
    <div class="sub">Централизованная платформа управления WireGuard и AmneziaWG</div>
    {err}
    <label>Логин</label>
    <input name="username" autocomplete="username" autofocus required>
    <label>Пароль</label>
    <input name="password" type="password" autocomplete="current-password" required>
    <button type="submit">Войти</button>
    <div class="footer">cz-prg-01.nodax.eu</div>
  </form>
</body>
</html>"""


@app.get("/login", response_class=HTMLResponse)
def login_page():
    return HTMLResponse(login_html())


@app.post("/login")
async def login_submit(request: Request):
    form = await request.form()
    username = str(form.get("username", ""))
    password = str(form.get("password", ""))

    ticket = login_guard.reserve(request)
    login_user = await run_in_threadpool(authenticate_user, username, password)
    if not login_user:
        return HTMLResponse(login_html("Неверный логин или пароль"), status_code=401)

    login_guard.success(ticket)
    resp = RedirectResponse("/", status_code=303)
    resp.set_cookie(
        SESSION_COOKIE,
        make_user_session(login_user["username"], login_user["role"]),
        max_age=SESSION_TTL,
        secure=COOKIE_SECURE,
        httponly=True,
        samesite="lax",
    )
    return resp


@app.get("/logout")
def logout():
    resp = RedirectResponse("/login", status_code=303)
    resp.delete_cookie(SESSION_COOKIE)
    return resp

BROKERED = os.getenv('PANEL_RUNTIME_BROKER') == '1'


def dc():
    if BROKERED:
        raise RuntimeError('Direct Docker access is disabled')
    return docker.from_env()


def proto(protocol: str):
    if protocol not in PROTOCOLS:
        raise HTTPException(status_code=404, detail="Unknown protocol")
    return PROTOCOLS[protocol]


def exec_c(container_name: str, cmd, check=True) -> str:
    if BROKERED:
        for protocol, cfg in PROTOCOLS.items():
            if container_name == cfg['container'] and cmd == [cfg['tool'], 'show', cfg['interface']]:
                return api_protocol_state(protocol, include_raw=True)['raw']
        raise RuntimeError('Unsupported runtime request')
    c = dc().containers.get(container_name)
    res = c.exec_run(cmd, demux=True)

    out = b""
    err = b""

    if isinstance(res.output, tuple):
        out = res.output[0] or b""
        err = res.output[1] or b""
    else:
        out = res.output or b""

    stdout = out.decode("utf-8", errors="replace")
    stderr = err.decode("utf-8", errors="replace")

    if check and res.exit_code != 0:
        raise RuntimeError(
            f"Container: {container_name}\n"
            f"CMD: {cmd}\n"
            f"EXIT: {res.exit_code}\n\n"
            f"STDOUT:\n{stdout}\n\n"
            f"STDERR:\n{stderr}"
        )

    return stdout.strip()


def sh(container_name: str, script: str, check=True) -> str:
    return exec_c(container_name, ["sh", "-lc", script], check=check)


def cache_value(key, ttl: float, loader):
    # Coalesce simultaneous Docker reads without blocking unrelated protocols.
    with _CACHE_GUARD:
        lock = _CACHE_LOCKS.setdefault(key, threading.Lock())
    with lock:
        with _CACHE_GUARD:
            epoch = _CACHE_EPOCH
            item = RUNTIME_CACHE.get(key)
            if item and item["expires"] > time.monotonic():
                return item["value"]
        value = loader()
        with _CACHE_GUARD:
            if epoch == _CACHE_EPOCH:
                RUNTIME_CACHE[key] = {"expires": time.monotonic() + ttl, "value": value}
        return value


def runtime_cache_clear():
    global _CACHE_EPOCH
    with _CACHE_GUARD:
        _CACHE_EPOCH += 1
        RUNTIME_CACHE.clear()


def interface_listen_port(protocol: str) -> str:
    def load():
        p = proto(protocol)
        try:
            port = exec_c(p["container"], [p["tool"], "show", p["interface"], "listen-port"], check=True)
            if port.strip().isdigit():
                return port.strip()
        except Exception:
            pass
        return str(p["port"])

    return cache_value(("listen_port", protocol), PORT_CACHE_TTL_SECONDS, load)


def docker_published_udp_port(protocol: str) -> str:
    def load():
        p = proto(protocol)
        fallback_port = str(p["port"])
        internal_port = interface_listen_port(protocol)

        try:
            container = dc().containers.get(p["container"])
            ports = (container.attrs.get("NetworkSettings") or {}).get("Ports") or {}
        except Exception:
            return internal_port or fallback_port

        candidates = []
        for port in (internal_port, fallback_port):
            key = f"{port}/udp"
            bindings = ports.get(key) or []
            for binding in bindings:
                host_port = str((binding or {}).get("HostPort") or "").strip()
                if host_port:
                    return host_port

        for key, bindings in ports.items():
            if not str(key).endswith("/udp"):
                continue
            for binding in bindings or []:
                host_port = str((binding or {}).get("HostPort") or "").strip()
                if host_port and host_port not in candidates:
                    candidates.append(host_port)

        if len(candidates) == 1:
            return candidates[0]
        return internal_port or fallback_port

    return cache_value(("published_udp_port", protocol), PORT_CACHE_TTL_SECONDS, load)


def client_endpoint(protocol: str) -> str:
    return f"{VPN_ENDPOINT_HOST}:{docker_published_udp_port(protocol)}"


def valid_udp_port(value) -> int:
    try:
        port = int(value)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Некорректный UDP порт")
    if port < 1 or port > 65535:
        raise HTTPException(status_code=400, detail="Некорректный UDP порт")
    return port


def env_key_for_protocol_port(protocol: str) -> str:
    return "WG_PORT" if protocol == "wireguard" else "AWG_PORT"


def env_file_path() -> Path:
    candidates = [Path("/srv/3wg-panel/.env"), APP_DIR / ".env"]
    for path in candidates:
        if path.exists():
            return path
    return candidates[0]


def update_env_port(protocol: str, port: int) -> bool:
    path = env_file_path()
    if not path.exists():
        return False
    key = env_key_for_protocol_port(protocol)
    text = path.read_text(encoding="utf-8")
    line = f"{key}={port}"
    if re.search(rf"^{re.escape(key)}=.*$", text, flags=re.M):
        text = re.sub(rf"^{re.escape(key)}=.*$", line, text, flags=re.M)
    else:
        if text and not text.endswith("\n"):
            text += "\n"
        text += line + "\n"
    backup = BACKUPS_DIR / "source" / f".env.port-change.{time.strftime('%Y%m%d_%H%M%S')}.backup"
    backup.parent.mkdir(parents=True, exist_ok=True)
    try:
        backup.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
        backup.chmod(0o600)
    except Exception:
        pass
    path.write_text(text, encoding="utf-8")
    path.chmod(0o600)
    return True


def docker_udp_port_owner(port: int) -> str | None:
    target = str(port)
    try:
        containers = dc().containers.list(all=True)
    except Exception:
        return None
    for container in containers:
        ports = (container.attrs.get("NetworkSettings") or {}).get("Ports") or {}
        for key, bindings in ports.items():
            if not str(key).endswith("/udp"):
                continue
            for binding in bindings or []:
                if str((binding or {}).get("HostPort") or "").strip() == target:
                    return container.name
    return None


def host_udp_port_owner(port: int) -> str | None:
    try:
        result = subprocess.run(
            ["ss", "-H", "-lunp"],
            check=False,
            capture_output=True,
            text=True,
            timeout=3,
        )
    except Exception:
        return None
    if result.returncode != 0:
        return None
    marker = f":{port}"
    for line in result.stdout.splitlines():
        parts = line.split()
        if len(parts) < 5:
            continue
        local = parts[4]
        if not (local.endswith(marker) or local.endswith(f"{marker}]") or f"{marker} " in line):
            continue
        match = re.search(r'users:\(\("([^"]+)"', line)
        if match:
            return match.group(1)
        return "system"
    return None


def ensure_udp_port_available(protocol: str, port: int) -> None:
    owner = docker_udp_port_owner(port)
    current_container = proto(protocol)["container"]
    if owner and owner != current_container:
        raise HTTPException(status_code=409, detail=f"UDP порт {port} уже занят контейнером {owner}")
    host_owner = host_udp_port_owner(port)
    if host_owner and host_owner != "docker-proxy":
        raise HTTPException(status_code=409, detail=f"UDP порт {port} уже занят процессом {host_owner}")


def docker_port_conflict_detail(error: Exception, port: int) -> str | None:
    text = str(error)
    lowered = text.lower()
    if "address already in use" not in lowered and "port is already allocated" not in lowered:
        return None
    if port == 443:
        return "UDP порт 443 уже занят на сервере. Обычно его занимает Caddy/HTTP3. Освободите 443/udp или выберите другой порт из списка."
    return f"UDP порт {port} уже занят на сервере. Освободите порт или выберите другой UDP порт."


def set_container_listen_port(protocol: str, port: int) -> None:
    p = proto(protocol)
    backup_config(protocol)
    script = (
        f"path={shlex.quote(p['config_path'])}\n"
        f"line='ListenPort = {port}'\n"
        f"if grep -Eq '^[[:space:]]*ListenPort[[:space:]]*=' \"$path\"; then\n"
        f"  sed -i -E \"s|^[[:space:]]*ListenPort[[:space:]]*=.*$|$line|\" \"$path\"\n"
        f"else\n"
        f"  printf '\\n%s\\n' \"$line\" >> \"$path\"\n"
        f"fi\n"
    )
    sh(p["container"], script)


def protocol_config_with_listen_port(text: str, port: int) -> str:
    line = f"ListenPort = {port}"
    if re.search(r"^\s*ListenPort\s*=.*$", text, flags=re.M):
        return re.sub(r"^\s*ListenPort\s*=.*$", line, text, flags=re.M)
    return text.rstrip() + "\n" + line + "\n"


def put_container_text_file(container, path: str, text: str, mode: int = 0o600) -> None:
    target = Path(path)
    base = target.parent.parent if len(target.parts) >= 3 else target.parent
    arc_dir = target.parent.name
    arc_name = f"{arc_dir}/{target.name}" if base != target.parent else target.name
    data = io.BytesIO()
    payload = text.encode("utf-8")
    with tarfile.open(fileobj=data, mode="w") as tar:
        if base != target.parent:
            dir_info = tarfile.TarInfo(arc_dir)
            dir_info.type = tarfile.DIRTYPE
            dir_info.mode = 0o700
            dir_info.mtime = int(time.time())
            tar.addfile(dir_info)
        info = tarfile.TarInfo(arc_name)
        info.size = len(payload)
        info.mode = mode
        info.mtime = int(time.time())
        tar.addfile(info, io.BytesIO(payload))
    data.seek(0)
    container.put_archive(str(base), data.read())


def protocol_autostart_script(protocol: str) -> str:
    p = proto(protocol)
    tool = shlex.quote(p["tool"])
    quick = shlex.quote(f"{p['tool']}-quick")
    iface = shlex.quote(p["interface"])
    config_path = shlex.quote(p["config_path"])
    return (
        "#!/bin/sh\n"
        f"if command -v {tool} >/dev/null 2>&1 && command -v {quick} >/dev/null 2>&1; then\n"
        f"  if ! {tool} show {iface} >/dev/null 2>&1; then\n"
        f"    {quick} up {config_path} || true\n"
        "  fi\n"
        "fi\n"
        "sysctl -w net.ipv4.ip_forward=1 >/dev/null\n"
        f"network=$(ip -4 route show dev {iface} scope link | awk '$1 ~ /^[0-9]+[.]/ {{print $1; exit}}')\n"
        "egress=$(ip -4 route show default | awk '{for (i=1; i<NF; i++) if ($i == \"dev\") {print $(i+1); exit}}')\n"
        "if [ -n \"$network\" ] && [ -n \"$egress\" ]; then\n"
        "  iptables -t nat -C POSTROUTING -s \"$network\" -o \"$egress\" -j MASQUERADE 2>/dev/null || "
        "iptables -t nat -A POSTROUTING -s \"$network\" -o \"$egress\" -j MASQUERADE\n"
        "fi\n"
        "if [ -x /opt/amnezia/3wg-p2p-guard.sh ]; then\n"
        "  /opt/amnezia/3wg-p2p-guard.sh || true\n"
        "fi\n"
        "tail -f /dev/null\n"
    )


def ensure_protocol_autostart(protocol: str) -> None:
    p = proto(protocol)
    put_container_text_file(dc().containers.get(p["container"]), "/opt/amnezia/start.sh", protocol_autostart_script(protocol), mode=0o755)


def activate_protocol_interface(protocol: str) -> None:
    p = proto(protocol)
    try:
        exec_c(p["container"], [p["tool"], "show", p["interface"]], check=True)
        return
    except Exception:
        pass
    sh(p["container"], f"{shlex.quote(p['tool'] + '-quick')} up {shlex.quote(p['config_path'])}", check=False)
    exec_c(p["container"], [p["tool"], "show", p["interface"]], check=True)


def recreate_protocol_container(protocol: str, port: int, config_text: str) -> None:
    p = proto(protocol)
    docker_client = dc()
    old = docker_client.containers.get(p["container"])
    attrs = old.attrs
    config = attrs.get("Config") or {}
    host_config = attrs.get("HostConfig") or {}
    image = config.get("Image") or (old.image.tags[0] if old.image.tags else old.image.id)
    env = list(config.get("Env") or [])
    binds = list(host_config.get("Binds") or [])
    cap_add = host_config.get("CapAdd") or []
    sysctls = host_config.get("Sysctls") or {}
    restart_name = (host_config.get("RestartPolicy") or {}).get("Name") or "unless-stopped"
    command = config.get("Cmd")
    entrypoint = config.get("Entrypoint")
    labels = config.get("Labels") or {}
    privileged = bool(host_config.get("Privileged"))
    security_opt = host_config.get("SecurityOpt") or None
    temp_name = f"{p['container']}-port-{int(time.time())}"
    new_container = docker_client.containers.create(
        image,
        name=temp_name,
        environment=env,
        command=command,
        entrypoint=entrypoint,
        labels=labels,
        volumes=binds,
        ports={f"{port}/udp": port},
        cap_add=cap_add,
        sysctls=sysctls,
        restart_policy={"Name": restart_name},
        privileged=privileged,
        security_opt=security_opt,
    )
    try:
        put_container_text_file(new_container, p["config_path"], config_text)
        put_container_text_file(new_container, "/opt/amnezia/start.sh", protocol_autostart_script(protocol), mode=0o755)
        new_container.start()
        activate_protocol_interface_by_container(protocol, new_container.name)
    except Exception as e:
        try:
            new_container.remove(force=True)
        except Exception:
            pass
        detail = docker_port_conflict_detail(e, port)
        if detail:
            raise HTTPException(status_code=409, detail=detail)
        raise

    old.stop(timeout=10)
    old.remove()
    new_container.reload()
    new_container.rename(p["container"])


def activate_protocol_interface_by_container(protocol: str, container_name: str) -> None:
    p = proto(protocol)
    try:
        exec_c(container_name, [p["tool"], "show", p["interface"]], check=True)
        return
    except Exception:
        pass
    sh(container_name, f"{shlex.quote(p['tool'] + '-quick')} up {shlex.quote(p['config_path'])}", check=False)
    exec_c(container_name, [p["tool"], "show", p["interface"]], check=True)


def change_protocol_port(protocol: str, port: int) -> dict:
    p = proto(protocol)
    ensure_udp_port_available(protocol, port)
    current = int(docker_published_udp_port(protocol))
    if port == current:
        return {"changed": False, "protocol": protocol, "port": port, "state": api_protocol_state(protocol)}
    original_config = exec_c(p["container"], ["sh", "-lc", f"cat {shlex.quote(p['config_path'])}"], check=True)
    backup_config(protocol)
    next_config = protocol_config_with_listen_port(original_config, port)
    recreate_protocol_container(protocol, port, next_config)
    update_env_port(protocol, port)
    runtime_cache_clear()
    return {"changed": True, "protocol": protocol, "old_port": current, "port": port, "state": api_protocol_state(protocol)}


def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    DATA_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)

    for p in PROTOCOLS.values():
        p["client_dir"].mkdir(parents=True, exist_ok=True)
        p["backup_dir"].mkdir(parents=True, exist_ok=True)

    with db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS clients (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                protocol TEXT NOT NULL,
                ip_cidr TEXT NOT NULL,
                private_key TEXT NOT NULL,
                public_key TEXT NOT NULL,
                preshared_key TEXT NOT NULL,
                config_path TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1,
                created_at INTEGER NOT NULL,
                UNIQUE(protocol, ip_cidr),
                UNIQUE(protocol, public_key)
            )
        """)
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(clients)").fetchall()]
        if "deleted_at" not in cols:
            conn.execute("ALTER TABLE clients ADD COLUMN deleted_at INTEGER NOT NULL DEFAULT 0")
        if "category_id" not in cols:
            conn.execute("ALTER TABLE clients ADD COLUMN category_id INTEGER")
        if "owner_id" not in cols:
            conn.execute("ALTER TABLE clients ADD COLUMN owner_id INTEGER")
        if "expires_at" not in cols:
            conn.execute("ALTER TABLE clients ADD COLUMN expires_at INTEGER")
        if "traffic_limit_bytes" not in cols:
            conn.execute("ALTER TABLE clients ADD COLUMN traffic_limit_bytes INTEGER NOT NULL DEFAULT 0")
        if "note" not in cols:
            conn.execute("ALTER TABLE clients ADD COLUMN note TEXT NOT NULL DEFAULT ''")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS categories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                created_at INTEGER NOT NULL
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_clients_category_id ON clients(category_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_clients_owner_id ON clients(owner_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_clients_expires_at ON clients(expires_at)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_clients_traffic_limit_bytes ON clients(traffic_limit_bytes)")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS panel_users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'user',
                peer_limit INTEGER NOT NULL DEFAULT 1,
                traffic_limit_bytes INTEGER NOT NULL DEFAULT 0,
                expires_at INTEGER,
                enabled INTEGER NOT NULL DEFAULT 1,
                created_at INTEGER NOT NULL
            )
        """)
        user_cols = [r["name"] for r in conn.execute("PRAGMA table_info(panel_users)").fetchall()]
        if "traffic_limit_bytes" not in user_cols:
            conn.execute("ALTER TABLE panel_users ADD COLUMN traffic_limit_bytes INTEGER NOT NULL DEFAULT 0")
        if "expires_at" not in user_cols:
            conn.execute("ALTER TABLE panel_users ADD COLUMN expires_at INTEGER")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_panel_users_role ON panel_users(role)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_panel_users_traffic_limit_bytes ON panel_users(traffic_limit_bytes)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_panel_users_expires_at ON panel_users(expires_at)")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS traffic_snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts INTEGER NOT NULL,
                protocol TEXT NOT NULL,
                interface TEXT NOT NULL,
                rx INTEGER NOT NULL,
                tx INTEGER NOT NULL
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_traffic_snapshots_protocol_ts ON traffic_snapshots(protocol, ts)")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS peer_traffic_counters (
                client_id INTEGER PRIMARY KEY,
                protocol TEXT NOT NULL,
                public_key TEXT NOT NULL,
                rx_total INTEGER NOT NULL DEFAULT 0,
                tx_total INTEGER NOT NULL DEFAULT 0,
                last_rx INTEGER NOT NULL DEFAULT 0,
                last_tx INTEGER NOT NULL DEFAULT 0,
                updated_at INTEGER NOT NULL
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_peer_traffic_counters_public_key ON peer_traffic_counters(protocol, public_key)")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS panel_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at INTEGER NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS audit_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts INTEGER NOT NULL,
                actor_id INTEGER,
                actor_username TEXT NOT NULL,
                actor_role TEXT NOT NULL,
                action TEXT NOT NULL,
                object_type TEXT NOT NULL,
                object_id TEXT,
                object_label TEXT,
                ip TEXT,
                user_agent TEXT,
                context TEXT NOT NULL DEFAULT '{}'
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_audit_events_ts ON audit_events(ts)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_audit_events_actor ON audit_events(actor_username, ts)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_audit_events_object ON audit_events(object_type, object_id, ts)")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS system_snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts INTEGER NOT NULL,
                cpu_percent REAL NOT NULL,
                memory_percent REAL NOT NULL,
                disk_percent REAL NOT NULL,
                load_one REAL NOT NULL,
                rx INTEGER NOT NULL,
                tx INTEGER NOT NULL,
                containers_running INTEGER NOT NULL,
                containers_total INTEGER NOT NULL
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_system_snapshots_ts ON system_snapshots(ts)")
        conn.commit()


def panel_setting_get(key: str, default: str | None = None) -> str | None:
    with db() as conn:
        row = conn.execute("SELECT value FROM panel_settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def panel_setting_set(key: str, value: str) -> None:
    with db() as conn:
        conn.execute(
            """
            INSERT INTO panel_settings(key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
            """,
            (key, str(value), int(time.time())),
        )
        conn.commit()


@app.on_event("startup")
def startup():
    init_db()
    start_auto_backup_worker()


def slugify(value: str, max_len: int = 80) -> str:
    value = value.strip()
    value = re.sub(r"[^a-zA-Z0-9а-яА-ЯёЁ._-]+", "_", value)
    value = value.strip("._-") or "client"
    if max_len > 0 and len(value) > max_len:
        value = value[:max_len].rstrip("._-") or "client"
    return value


def amnezia_tunnel_name(c) -> str:
    raw = str(c["name"] or "client")
    clean = re.sub(r"[^a-zA-Z0-9а-яА-ЯёЁ._ -]+", " ", raw)
    clean = re.sub(r"\s+", " ", clean).strip(" ._-")
    base = slugify(clean or raw, max_len=22).replace("_", "-")
    return f"3WG-{int(c['id'])}-{base}"[:32].rstrip(" ._-")


def genkey(protocol: str) -> str:
    p = proto(protocol)
    return exec_c(p["container"], [p["tool"], "genkey"])


def pubkey(protocol: str, private_key: str) -> str:
    p = proto(protocol)
    return sh(p["container"], f"printf '%s\\n' {shlex.quote(private_key)} | {p['tool']} pubkey")


def genpsk(protocol: str) -> str:
    p = proto(protocol)
    return exec_c(p["container"], [p["tool"], "genpsk"])


def server_pubkey(protocol: str) -> str:
    p = proto(protocol)
    return exec_c(p["container"], [p["tool"], "show", p["interface"], "public-key"])


def live_peers(protocol: str):
    def load():
        p = proto(protocol)
        out = exec_c(p["container"], [p["tool"], "show", "all", "dump"])
        peers = []

        for line in out.splitlines():
            parts = line.split()
            if len(parts) < 8:
                continue
            if parts[0] != p["interface"]:
                continue

            allowed = parts[4]
            if "/" not in allowed:
                continue

            peers.append({
                "public_key": parts[1],
                "endpoint": parts[3],
                "allowed_ips": allowed,
                "latest_handshake": parts[5],
                "rx": parts[6],
                "tx": parts[7],
            })

        return peers

    return cache_value(("live_peers", protocol), RUNTIME_CACHE_TTL_SECONDS, load)


def server_interface_ips(protocol: str) -> set[str]:
    p = proto(protocol)
    try:
        cfg = read_server_config(protocol)
    except Exception:
        return set()

    ips = set()
    for match in re.finditer(r"^Address\s*=\s*(.+?)\s*$", cfg, flags=re.M | re.I):
        for item in match.group(1).split(","):
            item = item.strip()
            if not item:
                continue
            try:
                ips.add(str(ipaddress.ip_interface(item).ip))
            except Exception:
                pass
    return ips


def used_ips(protocol: str):
    used = server_interface_ips(protocol)

    for peer in live_peers(protocol):
        allowed = peer["allowed_ips"].split(",")[0].strip()
        try:
            used.add(str(ipaddress.ip_interface(allowed).ip))
        except Exception:
            pass

    with db() as conn:
        rows = conn.execute("SELECT ip_cidr FROM clients WHERE protocol = ?", (protocol,)).fetchall()

    for row in rows:
        try:
            used.add(str(ipaddress.ip_interface(row["ip_cidr"]).ip))
        except Exception:
            pass

    return used


def next_ip(protocol: str) -> str:
    p = proto(protocol)
    net = ipaddress.ip_network(p["network"], strict=False)
    used = used_ips(protocol)

    for host in net.hosts():
        ip = str(host)
        if ip not in used:
            return f"{ip}/32"

    raise RuntimeError(f"No free IP in {p['network']}")


def backup_config(protocol: str):
    p = proto(protocol)
    content = read_server_config(protocol)

    ts = time.strftime("%Y%m%d_%H%M%S")
    path = p["backup_dir"] / f"{p['interface']}.conf.{ts}.backup"
    path.write_text(content + "\n", encoding="utf-8")
    path.chmod(0o600)


def add_peer_live(protocol: str, public_key: str, psk: str, ip_cidr: str):
    p = proto(protocol)
    script = (
        f"printf '%s\\n' {shlex.quote(psk)} > /tmp/3wg-peer.psk && "
        f"{p['tool']} set {shlex.quote(p['interface'])} "
        f"peer {shlex.quote(public_key)} "
        f"preshared-key /tmp/3wg-peer.psk "
        f"allowed-ips {shlex.quote(ip_cidr)}; "
        f"RC=$?; rm -f /tmp/3wg-peer.psk; exit $RC"
    )
    sh(p["container"], script)


def append_peer(protocol: str, name: str, public_key: str, psk: str, ip_cidr: str):
    p = proto(protocol)
    safe_name = name.replace("\n", " ").replace("\r", " ").strip()

    block = f"""

# 3WG-PANEL: {safe_name}
# created_at = {time.strftime('%Y-%m-%d %H:%M:%S')}
[Peer]
PublicKey = {public_key}
PresharedKey = {psk}
AllowedIPs = {ip_cidr}
"""

    script = f"cat >> {shlex.quote(p['config_path'])} <<'EOF_3WG_PEER'\n{block}\nEOF_3WG_PEER"
    sh(p["container"], script)




# =========================
# 3WG V2: dynamic AWG params + peer delete
# =========================

AWG_REQUIRED_KEYS = ["Jc", "Jmin", "Jmax", "S1", "S2", "S3", "S4", "H1", "H2", "H3", "H4"]
AWG_31_OPTIONAL_KEYS = [
    "HeaderProtectionKey",
    "ContentPaddingAddition",
    "RekeyAfterTime",
    "RekeyTimeout",
    "RejectAfterTime",
    "KeepaliveTimeout",
    "MaxHandshakeAttempts",
]
AWG_KEYS = AWG_REQUIRED_KEYS + AWG_31_OPTIONAL_KEYS
AWG_I_KEYS = ["I1", "I2", "I3", "I4", "I5"]


def read_server_config(protocol: str) -> str:
    p = proto(protocol)
    return sh(p["container"], f"cat {shlex.quote(p['config_path'])}")


def write_server_config(protocol: str, text: str):
    p = proto(protocol)
    tmp = "/tmp/3wg-panel-new-config.conf"
    script = (
        f"cat > {shlex.quote(tmp)} <<'EOF_3WG_CONFIG'\n"
        f"{text.rstrip()}\n"
        f"EOF_3WG_CONFIG\n"
        f"cat {shlex.quote(tmp)} > {shlex.quote(p['config_path'])}\n"
        f"rm -f {shlex.quote(tmp)}\n"
    )
    sh(p["container"], script)


def awg_params_from_server():
    cfg = read_server_config("amneziawg")

    mask = {}
    for k in AWG_REQUIRED_KEYS:
        m = re.search(rf"^{re.escape(k)}\s*=\s*(.+?)\s*$", cfg, flags=re.M)
        if not m:
            raise RuntimeError(f"{k} not found in AWG server config")
        mask[k] = m.group(1).strip()

    for k in AWG_31_OPTIONAL_KEYS:
        m = re.search(rf"^{re.escape(k)}\s*=\s*(.+?)\s*$", cfg, flags=re.M)
        if m and m.group(1).strip():
            mask[k] = m.group(1).strip()

    i_values = {}
    for k in AWG_I_KEYS:
        m = re.search(rf"^{re.escape(k)}\s*=\s*(.*?)\s*$", cfg, flags=re.M)
        if m and m.group(1).strip():
            i_values[k] = m.group(1).strip()

    return mask, i_values


def remove_peer_from_config_text(text: str, public_key: str) -> str:
    lines = text.splitlines()
    out = []
    i = 0
    removed = False

    while i < len(lines):
        if lines[i].strip() == "[Peer]":
            j = i + 1
            while j < len(lines) and lines[j].strip() != "[Peer]":
                j += 1

            block = "\n".join(lines[i:j])

            if re.search(r"^PublicKey\s*=\s*" + re.escape(public_key) + r"\s*$", block, flags=re.M):
                # Убираем наши служебные комментарии прямо перед peer-блоком
                while out and out[-1].strip().startswith("# 3WG-PANEL"):
                    out.pop()
                removed = True
                i = j
                continue

        out.append(lines[i])
        i += 1

    if not removed:
        return text

    return "\n".join(out).rstrip() + "\n"


def remove_peer(protocol: str, public_key: str):
    p = proto(protocol)

    backup_config(protocol)

    # Удаляем из live-интерфейса
    sh(
        p["container"],
        f"{p['tool']} set {shlex.quote(p['interface'])} peer {shlex.quote(public_key)} remove",
        check=False,
    )

    # Удаляем из server config
    old = read_server_config(protocol)
    new = remove_peer_from_config_text(old, public_key)

    if new != old:
        write_server_config(protocol, new)
    runtime_cache_clear()


def config_has_peer(protocol: str, public_key: str) -> bool:
    try:
        text = read_server_config(protocol)
    except Exception:
        return False
    return bool(re.search(r"^PublicKey\s*=\s*" + re.escape(public_key) + r"\s*$", text, flags=re.M))


def enable_peer(c):
    protocol = c["protocol"]
    public_key = c["public_key"]

    backup_config(protocol)
    add_peer_live(protocol, public_key, c["preshared_key"], c["ip_cidr"])

    if not config_has_peer(protocol, public_key):
        append_peer(protocol, c["name"], public_key, c["preshared_key"], c["ip_cidr"])

    with db() as conn:
        conn.execute("UPDATE clients SET enabled = 1 WHERE id = ?", (int(c["id"]),))
        conn.commit()
    runtime_cache_clear()


def disable_peer(c):
    remove_peer(c["protocol"], c["public_key"])
    with db() as conn:
        conn.execute("UPDATE clients SET enabled = 0 WHERE id = ?", (int(c["id"]),))
        conn.commit()
    runtime_cache_clear()


def build_client_conf(protocol: str, private_key: str, ip_cidr: str, psk: str) -> str:
    srv_pub = server_pubkey(protocol)

    text = f"""[Interface]
PrivateKey = {private_key}
"""

    if protocol == "amneziawg":
        mask, i_values = awg_params_from_server()

        for k in AWG_KEYS:
            v = mask.get(k, "").strip()
            if v:
                text += f"{k} = {v}\n"

        for k in AWG_I_KEYS:
            v = i_values.get(k, "").strip()
            if v:
                text += f"{k} = {v}\n"

    text += f"""Address = {ip_cidr}
DNS = {DNS_SERVERS}
MTU = 1420
"""

    text += f"""
[Peer]
PublicKey = {srv_pub}
PresharedKey = {psk}
AllowedIPs = 0.0.0.0/0, ::/0
Endpoint = {client_endpoint(protocol)}
PersistentKeepalive = 25
"""

    return text


def create_client(name: str, protocol: str, category_id: int | None = None, owner_id: int | None = None, expires_at: int | None = None, traffic_limit_bytes: int = 0) -> int:
    p = proto(protocol)

    ip_cidr = next_ip(protocol)
    private_key = genkey(protocol)
    public_key = pubkey(protocol, private_key)
    psk = genpsk(protocol)

    backup_config(protocol)
    add_peer_live(protocol, public_key, psk, ip_cidr)
    append_peer(protocol, name, public_key, psk, ip_cidr)

    conf = build_client_conf(protocol, private_key, ip_cidr, psk)

    ts = int(time.time())
    path = p["client_dir"] / f"{ts}_{slugify(name)}_{protocol}.conf"
    path.write_text(conf, encoding="utf-8")
    path.chmod(0o600)

    with db() as conn:
        cur = conn.execute(
            """
            INSERT INTO clients
            (name, protocol, ip_cidr, private_key, public_key, preshared_key, config_path, enabled, created_at, category_id, owner_id, expires_at, traffic_limit_bytes)
            VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?)
            """,
            (name, protocol, ip_cidr, private_key, public_key, psk, str(path), ts, category_id, owner_id, expires_at, int(traffic_limit_bytes or 0)),
        )
        conn.commit()
        runtime_cache_clear()
        return int(cur.lastrowid)


def human_bytes(v):
    try:
        n = int(v)
    except Exception:
        return v

    units = ["B", "KiB", "MiB", "GiB", "TiB"]
    x = float(n)

    for u in units:
        if x < 1024:
            return f"{x:.2f} {u}"
        x /= 1024

    return f"{x:.2f} PiB"


def human_time(v):
    try:
        ts = int(v)
    except Exception:
        return "-"

    if ts <= 0:
        return "-"

    return time.strftime("%d/%m/%Y, %H:%M", time.localtime(ts))


def load_client(client_id: int):
    with db() as conn:
        c = conn.execute("SELECT * FROM clients WHERE id = ? AND COALESCE(deleted_at, 0) = 0", (client_id,)).fetchone()

    if not c:
        raise HTTPException(status_code=404, detail="Client not found")

    return c


def read_conf(c) -> str:
    text = Path(c["config_path"]).read_text(encoding="utf-8")
    protocol = c["protocol"]
    if protocol in PROTOCOLS:
        endpoint = client_endpoint(protocol)
        if re.search(r"^Endpoint\s*=", text, flags=re.M):
            text = re.sub(r"^Endpoint\s*=.*$", f"Endpoint = {endpoint}", text, flags=re.M)
    return text


def dns_pair():
    parts = [x.strip() for x in DNS_SERVERS.split(",") if x.strip()]
    return parts[0] if len(parts) > 0 else "", parts[1] if len(parts) > 1 else ""


def build_amnezia_vpn_payload(c) -> str:
    if c["protocol"] != "amneziawg":
        raise HTTPException(status_code=400, detail="AmneziaVPN QR is only for AmneziaWG")

    endpoint_port = docker_published_udp_port("amneziawg")
    conf_text = read_conf(c)
    ip_clean = str(ipaddress.ip_interface(c["ip_cidr"]).ip)
    dns1, dns2 = dns_pair()
    srv_pub = server_pubkey("amneziawg")
    mask, _ = awg_params_from_server()

    last_config_obj = {
        **mask,
        "client_ip": ip_clean,
        "client_priv_key": c["private_key"],
        "client_pub_key": "0",
        "psk_key": c["preshared_key"],
        "server_pub_key": srv_pub,
        "hostName": VPN_ENDPOINT_HOST,
        "port": int(endpoint_port),
        "config": conf_text,
    }

    amnezia_config = {
        "containers": [
            {
                "container": "amnezia-awg",
                "awg": {
                    "isThirdPartyConfig": True,
                    "transport_proto": "udp",
                    "port": str(endpoint_port),
                    **mask,
                    "last_config": json.dumps(last_config_obj, ensure_ascii=False),
                },
            }
        ],
        "defaultContainer": "amnezia-awg",
        "description": amnezia_tunnel_name(c),
        "hostName": VPN_ENDPOINT_HOST,
        "dns1": dns1,
        "dns2": dns2,
    }

    plain = json.dumps(amnezia_config, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    compressed = zlib.compress(plain, level=9)

    header = struct.pack(">III", 0x07C00100, len(compressed) + 4, len(plain))
    packed = header + compressed

    return base64.urlsafe_b64encode(packed).decode("ascii").rstrip("=")


def png_qr(payload: str):
    try:
        img = qrcode.make(payload)
    except (qrcode.exceptions.DataOverflowError, ValueError):
        raise HTTPException(413, 'Конфигурация слишком велика для QR. Скачайте и импортируйте .conf файлом.')
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return Response(content=buf.getvalue(), media_type="image/png")


def short_key(value: str) -> str:
    if not value or value == "-":
        return "-"
    if len(value) <= 24:
        return value
    return value[:12] + "..." + value[-8:]


def protocol_check(protocol: str):
    if protocol not in PROTOCOLS:
        return False, "unknown protocol"

    try:
        p = PROTOCOLS[protocol]
        c = dc().containers.get(p["container"])
        c.reload()

        if c.status != "running":
            return False, f"container {p['container']} is {c.status}"

        # Проверяем инструмент, конфиг и интерфейс.
        script = (
            f"command -v {shlex.quote(p['tool'])} >/dev/null 2>&1 && "
            f"test -f {shlex.quote(p['config_path'])} && "
            f"{shlex.quote(p['tool'])} show {shlex.quote(p['interface'])} >/dev/null 2>&1"
        )

        result = c.exec_run(["sh", "-lc", script])

        if result.exit_code != 0:
            return False, f"{p['title']} is not ready inside {p['container']}"

        return True, "ok"

    except Exception as e:
        return False, str(e)


def available_protocols():
    result = {}

    for protocol, p in PROTOCOLS.items():
        ok, msg = protocol_check(protocol)
        result[protocol] = {
            "available": ok,
            "message": msg,
            "title": p["title"],
            "container": p["container"],
            "interface": p["interface"],
            "port": p["port"],
        }

    return result


def v10_protocol_health():
    result = {}

    for protocol, p in PROTOCOLS.items():
        try:
            c = dc().containers.get(p["container"])
            c.reload()

            if c.status != "running":
                result[protocol] = {
                    "available": False,
                    "message": f"container {p['container']} is {c.status}",
                    "title": p["title"],
                }
                continue

            check_cmd = (
                f"command -v {shlex.quote(p['tool'])} >/dev/null 2>&1 && "
                f"test -f {shlex.quote(p['config_path'])} && "
                f"{shlex.quote(p['tool'])} show {shlex.quote(p['interface'])} >/dev/null 2>&1"
            )

            r = c.exec_run(["sh", "-lc", check_cmd])

            if r.exit_code == 0:
                result[protocol] = {
                    "available": True,
                    "message": "ok",
                    "title": p["title"],
                }
            else:
                result[protocol] = {
                    "available": False,
                    "message": f"{p['title']} is not ready inside {p['container']}",
                    "title": p["title"],
                }

        except Exception:
            result[protocol] = {
                "available": False,
                "message": "не установлен",
                "title": p["title"],
            }

    return result


legacy_ui.register(app, sys.modules[__name__])
# === 3WG REACT FRONTEND START ===
from fastapi.responses import FileResponse as ReactFileResponse


@app.middleware('http')
async def react_frontend_middleware(request: Request, call_next):
    path = request.url.path
    if path.rstrip('/') == '/bypass' or path == '/api/routing/bypass' or path.startswith('/api/routing/bypass/'):
        return JSONResponse({'detail': 'Not found'}, status_code=404)
    if IS_EASY and path.startswith('/api/') and not easy_route_allowed(path):
        return JSONResponse({'detail': 'Not found'}, status_code=404)
    if IS_EASY and not path.startswith(('/api/', '/assets/', '/client/')) and path not in ('/health', '/metrics', '/protocol-health', '/logout', '/logogrin.png') and not easy_page_allowed(path):
        return JSONResponse({'detail': 'Not found'}, status_code=404)
    dist = APP_DIR / 'frontend' / 'dist'
    index_file = dist / 'index.html'

    if IS_EASY and easy_page_allowed(path) and index_file.exists():
        return ReactFileResponse(index_file, media_type='text/html', headers={'Cache-Control': 'no-store'})

    if path == '/logogrin.png':
        logo_file = APP_DIR / 'static' / 'logogrin.png'
        if logo_file.exists():
            return ReactFileResponse(
                logo_file,
                media_type='image/png',
                headers={'Cache-Control': 'no-store, no-cache, must-revalidate, max-age=0'},
            )

    if path.startswith('/assets/'):
        asset_file = dist / path.lstrip('/')
        if asset_file.resolve().is_relative_to((dist / 'assets').resolve()) and asset_file.is_file():
            return ReactFileResponse(
                asset_file,
                headers={'Cache-Control': 'no-store, no-cache, must-revalidate, max-age=0'},
            )

    if (path in ('/', '/login', '/ui', '/settings', '/users', '/apikeys', '/monitoring', '/abuse', '/updates', '/audit', '/backups', '/migration', '/network', '/account', '/tools/system', '/tools/health', '/tools/ping', '/tools/traceroute') or re.match(r'^/client/\d+$', path) or re.match(r'^/status/(wireguard|amneziawg)$', path) or re.match(r'^/traffic/(wireguard|amneziawg)$', path)) and index_file.exists():
        return ReactFileResponse(
            index_file,
            media_type='text/html; charset=utf-8',
            headers={'Cache-Control': 'no-store, no-cache, must-revalidate, max-age=0'},
        )

    response = await call_next(request)
    if path.startswith(('/client/', '/api/')):
        response.headers['Cache-Control'] = 'no-store'
    return response
# === 3WG REACT FRONTEND END ===

# === 3WG REACT API START ===
# JSON API for the future React frontend.
from fastapi.responses import JSONResponse


def api_is_authenticated(request: Request) -> bool:
    return api_current_user(request) is not None


def api_current_user(request: Request) -> dict | None:
    header_key = request.headers.get('x-api-key', '')
    validator = globals().get('api_key_valid')
    if header_key and callable(validator) and validator(header_key):
        return admin_user()
    cookie_token = request.cookies.get(SESSION_COOKIE)
    session_user = verify_user_session(cookie_token or "")
    if session_user:
        return session_user
    return None


def api_require_auth(request: Request):
    current = api_current_user(request)
    if current:
        return current
    raise HTTPException(status_code=401, detail='Unauthorized')


def api_require_admin(user=Depends(api_require_auth)):
    if user.get('is_admin'):
        return user
    raise HTTPException(status_code=403, detail='Admin only')


def api_actor_payload(user: dict | None) -> dict:
    user = user or {}
    username = str(user.get('username') or PANEL_USER)
    role = 'admin' if user.get('is_admin') else str(user.get('role') or 'user')
    actor_id = user.get('id')
    try:
        actor_id = int(actor_id) if actor_id is not None else None
    except (TypeError, ValueError):
        actor_id = None
    return {'id': actor_id, 'username': username, 'role': role}


def api_json_safe(value):
    if isinstance(value, dict):
        return {str(k): api_json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [api_json_safe(v) for v in value]
    if isinstance(value, sqlite3.Row):
        return {k: api_json_safe(value[k]) for k in value.keys()}
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def api_audit_log(
    request: Request | None,
    user: dict | None,
    action: str,
    object_type: str,
    object_id=None,
    object_label: str | None = None,
    context: dict | None = None,
) -> None:
    actor = api_actor_payload(user)
    ip = None
    user_agent = None
    if request is not None:
        forwarded = request.headers.get('x-forwarded-for', '')
        ip = (forwarded.split(',')[0].strip() if forwarded else '') or (request.client.host if request.client else None)
        user_agent = request.headers.get('user-agent', '')[:300]
    try:
        payload = json.dumps(api_json_safe(context or {}), ensure_ascii=False, sort_keys=True)
    except Exception:
        payload = '{}'
    with db() as conn:
        conn.execute(
            """
            INSERT INTO audit_events(
                ts, actor_id, actor_username, actor_role, action, object_type,
                object_id, object_label, ip, user_agent, context
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                int(time.time()),
                actor['id'],
                actor['username'],
                actor['role'],
                str(action),
                str(object_type),
                None if object_id is None else str(object_id),
                None if object_label is None else str(object_label)[:200],
                ip,
                user_agent,
                payload,
            ),
        )
        conn.commit()


def api_audit_event_payload(row) -> dict:
    try:
        context = json.loads(row['context'] or '{}')
    except Exception:
        context = {}
    return {
        'id': row['id'],
        'ts': row['ts'],
        'actor': {
            'id': row['actor_id'],
            'username': row['actor_username'],
            'role': row['actor_role'],
        },
        'action': row['action'],
        'object_type': row['object_type'],
        'object_id': row['object_id'],
        'object_label': row['object_label'],
        'ip': row['ip'],
        'user_agent': row['user_agent'],
        'context': context,
    }


def api_manual_backup_dir() -> Path:
    path = BACKUPS_DIR / 'manual'
    path.mkdir(parents=True, exist_ok=True)
    return path


def api_migration_dir() -> Path:
    path = BACKUPS_DIR / 'migration'
    path.mkdir(parents=True, exist_ok=True)
    return path


def api_auto_backup_settings() -> dict:
    raw = panel_setting_get('backup_auto')
    settings = dict(AUTO_BACKUP_DEFAULTS)
    if raw:
        try:
            loaded = json.loads(raw)
            if isinstance(loaded, dict):
                settings.update(loaded)
        except Exception:
            pass
    settings['enabled'] = bool(settings.get('enabled'))
    try:
        settings['interval_hours'] = int(settings.get('interval_hours', AUTO_BACKUP_DEFAULTS['interval_hours']))
    except (TypeError, ValueError):
        settings['interval_hours'] = AUTO_BACKUP_DEFAULTS['interval_hours']
    try:
        settings['keep_last'] = int(settings.get('keep_last', AUTO_BACKUP_DEFAULTS['keep_last']))
    except (TypeError, ValueError):
        settings['keep_last'] = AUTO_BACKUP_DEFAULTS['keep_last']
    try:
        settings['last_run_at'] = int(settings.get('last_run_at') or 0)
    except (TypeError, ValueError):
        settings['last_run_at'] = 0
    settings['interval_hours'] = min(max(settings['interval_hours'], 1), 168)
    settings['keep_last'] = min(max(settings['keep_last'], 1), 100)
    settings['next_run_at'] = (
        settings['last_run_at'] + settings['interval_hours'] * 3600
        if settings['enabled'] and settings['last_run_at']
        else 0
    )
    return settings


def api_save_auto_backup_settings(settings: dict) -> dict:
    interval_hours = min(max(int(settings.get('interval_hours', 24)), 1), 168)
    if interval_hours not in AUTO_BACKUP_INTERVALS:
        interval_hours = AUTO_BACKUP_DEFAULTS['interval_hours']
    payload = {
        'enabled': bool(settings.get('enabled')),
        'interval_hours': interval_hours,
        'keep_last': min(max(int(settings.get('keep_last', 7)), 1), 100),
        'last_run_at': int(settings.get('last_run_at') or 0),
    }
    panel_setting_set('backup_auto', json.dumps(payload, ensure_ascii=False, separators=(',', ':')))
    return api_auto_backup_settings()


def api_prune_auto_backups(keep_last: int) -> list[str]:
    deleted = []
    auto_files = [
        p for p in sorted(api_manual_backup_dir().glob('3wg-panel.auto.*.tgz'), key=lambda x: x.stat().st_mtime, reverse=True)
        if p.is_file()
    ]
    for path in auto_files[max(1, keep_last):]:
        try:
            path.unlink()
            deleted.append(path.name)
        except FileNotFoundError:
            pass
    return deleted


def api_maybe_run_auto_backup(force: bool = False) -> dict | None:
    if IS_EASY:
        return None
    settings = api_auto_backup_settings()
    if not settings['enabled']:
        return None
    now = int(time.time())
    due_at = settings['last_run_at'] + settings['interval_hours'] * 3600 if settings['last_run_at'] else 0
    if not force and due_at and now < due_at:
        return None
    if not AUTO_BACKUP_LOCK.acquire(blocking=False):
        return None
    try:
        settings = api_auto_backup_settings()
        now = int(time.time())
        due_at = settings['last_run_at'] + settings['interval_hours'] * 3600 if settings['last_run_at'] else 0
        if not force and settings['last_run_at'] and now < due_at:
            return None
        path = api_create_backup_archive('auto')
        settings['last_run_at'] = int(path.stat().st_mtime)
        saved = api_save_auto_backup_settings(settings)
        deleted = api_prune_auto_backups(saved['keep_last'])
        return {'backup': api_backup_payload(path), 'deleted': deleted, 'auto': saved}
    finally:
        AUTO_BACKUP_LOCK.release()


def auto_backup_worker() -> None:
    while True:
        try:
            api_maybe_run_auto_backup()
        except Exception as e:
            print(f"Auto backup failed: {e}")
        time.sleep(60)


def start_auto_backup_worker() -> None:
    global AUTO_BACKUP_THREAD_STARTED
    if IS_EASY:
        return
    if AUTO_BACKUP_THREAD_STARTED:
        return
    AUTO_BACKUP_THREAD_STARTED = True
    threading.Thread(target=auto_backup_worker, daemon=True).start()


def api_backup_path(name: str) -> Path:
    clean = Path(str(name or '')).name
    if not clean or clean != str(name or '') or not clean.endswith('.tgz'):
        raise HTTPException(status_code=400, detail='Некорректное имя backup')
    path = (api_manual_backup_dir() / clean).resolve()
    root = api_manual_backup_dir().resolve()
    if root not in path.parents:
        raise HTTPException(status_code=400, detail='Некорректный путь backup')
    if not path.exists() or not path.is_file():
        raise HTTPException(status_code=404, detail='Backup не найден')
    return path


def api_backup_payload(path: Path) -> dict:
    stat = path.stat()
    return {
        'name': path.name,
        'size': int(stat.st_size),
        'created_at': int(stat.st_mtime),
        'download_url': f'/api/backups/{path.name}/download',
    }


def api_list_backups() -> list[dict]:
    return [
        api_backup_payload(p)
        for p in sorted(api_manual_backup_dir().glob('*.tgz'), key=lambda x: x.stat().st_mtime, reverse=True)
        if p.is_file()
    ]


def api_migration_path(name: str) -> Path:
    clean = Path(str(name or '')).name
    if not clean or clean != str(name or '') or not clean.endswith('.tgz'):
        raise HTTPException(status_code=400, detail='Некорректное имя migration bundle')
    path = (api_migration_dir() / clean).resolve()
    root = api_migration_dir().resolve()
    if root not in path.parents:
        raise HTTPException(status_code=400, detail='Некорректный путь migration bundle')
    if not path.exists() or not path.is_file():
        raise HTTPException(status_code=404, detail='Migration bundle не найден')
    return path


def api_migration_payload(path: Path) -> dict:
    stat = path.stat()
    return {
        'name': path.name,
        'size': int(stat.st_size),
        'created_at': int(stat.st_mtime),
        'download_url': f'/api/migration/{path.name}/download',
    }


def api_list_migration_bundles() -> list[dict]:
    return [
        api_migration_payload(p)
        for p in sorted(api_migration_dir().glob('*.tgz'), key=lambda x: x.stat().st_mtime, reverse=True)
        if p.is_file()
    ]


def api_env_snapshot() -> bytes:
    keys = [
        'PANEL_USER', 'PANEL_PASSWORD', 'PANEL_CONTAINER',
        'PANEL_HOST', 'ENDPOINT_HOST', 'VPN_ENDPOINT_HOST', 'VPN_EGRESS_IP',
        'WG_CONTAINER', 'WG_INTERFACE', 'WG_PORT', 'WG_CONFIG_PATH', 'WG_NETWORK',
        'AWG_CONTAINER', 'AWG_INTERFACE', 'AWG_PORT', 'AWG_CONFIG_PATH', 'AWG_NETWORK',
        'DNS_SERVERS', 'SESSION_SECRET', 'HIDE_EXISTING_PEERS',
        'METRICS_ENABLED', 'METRICS_REQUIRE_TOKEN', 'METRICS_TOKEN',
        'TELEGRAM_ENABLED', 'TELEGRAM_BOT_TOKEN', 'TELEGRAM_CHAT_ID',
        'UPDATE_RUNNER_ENABLED', 'UPDATE_RUNNER_SOCKET',
        'MIGRATION_RUNNER_ENABLED', 'MIGRATION_RUNNER_SOCKET',
    ]
    lines = []
    for key in keys:
        if key in os.environ:
            value = str(os.environ.get(key, '')).replace('\n', '')
            lines.append(f'{key}={value}')
    return ('\n'.join(lines) + '\n').encode('utf-8')


def api_tar_add_bytes(tar: tarfile.TarFile, arcname: str, payload: bytes, mode: int = 0o600) -> None:
    info = tarfile.TarInfo(arcname)
    info.size = len(payload)
    info.mtime = int(time.time())
    info.mode = mode
    tar.addfile(info, io.BytesIO(payload))


def api_container_file_bytes(container_name: str, path: str) -> bytes | None:
    if BROKERED:
        for protocol, cfg in PROTOCOLS.items():
            if (container_name, path) == (cfg['container'], cfg['config_path']):
                return (read_server_config(protocol).rstrip() + '\n').encode()
        return None
    if not container_name or not path:
        return None
    try:
        container = dc().containers.get(container_name)
        stream, _ = container.get_archive(path)
        raw = b''.join(stream)
        with tarfile.open(fileobj=io.BytesIO(raw), mode='r:') as src_tar:
            member = next((m for m in src_tar.getmembers() if m.isfile()), None)
            if not member:
                return None
            extracted = src_tar.extractfile(member)
            return extracted.read() if extracted else None
    except Exception:
        return None


def api_create_migration_bundle(include_backups: bool = False) -> Path:
    migration_dir = api_migration_dir()
    ts = time.strftime('%Y-%m-%d_%H-%M-%S', time.localtime())
    safe_host = re.sub(r'[^A-Za-z0-9_.-]+', '-', PANEL_HOST or VPN_ENDPOINT_HOST or socket.gethostname()).strip('-') or 'node'
    path = migration_dir / f'3wg-core.migration.{safe_host}.{ts}.tgz'
    manifest = {
        'product': '3WG Core',
        'kind': 'migration-bundle',
        'version': APP_VERSION,
        'created_at': int(time.time()),
        'panel_host': PANEL_HOST,
        'endpoint_host': VPN_ENDPOINT_HOST,
        'legacy_endpoint_host': ENDPOINT_HOST,
        'vpn_egress_ip': VPN_EGRESS_IP,
        'include_backups': bool(include_backups),
        'includes': ['panel/.env', 'panel/data', 'panel/clients', 'protocols/*/config.conf'],
    }
    with tarfile.open(path, 'w:gz') as tar:
        api_tar_add_bytes(tar, 'metadata.json', json.dumps(manifest, ensure_ascii=False, indent=2).encode('utf-8'), 0o600)
        api_tar_add_bytes(tar, 'panel/.env', api_env_snapshot(), 0o600)
        if DATA_DIR.exists():
            tar.add(DATA_DIR, arcname='panel/data', recursive=True)
        if CLIENTS_DIR.exists():
            tar.add(CLIENTS_DIR, arcname='panel/clients', recursive=True)
        if include_backups:
            for child in BACKUPS_DIR.iterdir() if BACKUPS_DIR.exists() else []:
                if child.name == 'migration':
                    continue
                tar.add(child, arcname=f'panel/backups/{child.name}', recursive=True)
        for protocol, p in PROTOCOLS.items():
            config = api_container_file_bytes(p['container'], p['config_path'])
            if config:
                api_tar_add_bytes(tar, f'protocols/{protocol}/config.conf', config, 0o600)
                api_tar_add_bytes(tar, f'protocols/{protocol}/container.txt', str(p['container']).encode('utf-8') + b'\n', 0o600)
                api_tar_add_bytes(tar, f'protocols/{protocol}/config_path.txt', str(p['config_path']).encode('utf-8') + b'\n', 0o600)
    path.chmod(0o600)
    return path


def api_create_backup_archive(reason: str = 'manual') -> Path:
    backup_dir = api_manual_backup_dir()
    ts = time.strftime('%Y-%m-%d_%H-%M-%S', time.localtime())
    path = backup_dir / f'3wg-panel.{reason}.{ts}.{secrets.token_hex(4)}.tgz'
    manifest = {
        'app': '3wg-panel',
        'version': APP_VERSION,
        'created_at': int(time.time()),
        'reason': reason,
        'includes': ['data', 'clients'],
    }
    def include(member):
        if not (member.isfile() or member.isdir()):
            return None
        if member.name == 'data/panel.db' or member.name.startswith('data/panel.db-'):
            return None
        return member

    with tempfile.TemporaryDirectory(dir=backup_dir) as work:
        snapshot = Path(work) / 'panel.db'
        with closing(db()) as source, closing(sqlite3.connect(snapshot)) as dest:
            source.backup(dest)
        archive = Path(work) / 'backup.tmp'
        with tarfile.open(archive, 'w:gz', compresslevel=3) as tar:
            tar.add(DATA_DIR, arcname='data', filter=include)
            tar.add(snapshot, arcname='data/panel.db')
            if CLIENTS_DIR.exists():
                tar.add(CLIENTS_DIR, arcname='clients', filter=include)
            payload = json.dumps(manifest, ensure_ascii=False, indent=2).encode('utf-8')
            info = tarfile.TarInfo('manifest.json')
            info.size = len(payload)
            info.mtime = int(time.time())
            tar.addfile(info, io.BytesIO(payload))
        archive.chmod(0o600)
        archive.replace(path)
    return path


def api_extract_backup_archive(path: Path, target: Path) -> None:
    allowed_roots = {'data', 'clients', 'manifest.json'}
    try:
        with tarfile.open(path, 'r:gz') as tar:
            remaining = min(1024 ** 3, shutil.disk_usage(target).free // 3)
            for index, member in enumerate(tar):
                remaining -= member.size
                if index >= 50000 or remaining < 0 or member.size < 0:
                    raise HTTPException(status_code=400, detail='Превышен лимит распаковки')
                if not (member.isfile() or member.isdir()):
                    raise HTTPException(status_code=400, detail='Недопустимый тип файла')
                member_path = Path(member.name)
                if member_path.is_absolute() or '..' in member_path.parts:
                    raise HTTPException(status_code=400, detail='Backup содержит небезопасный путь')
                if not member_path.parts or member_path.parts[0] not in allowed_roots:
                    raise HTTPException(status_code=400, detail='Backup содержит неизвестные данные')
                tar.extract(member, target, filter='data')
        snapshot = target / 'data' / 'panel.db'
        if not snapshot.is_file():
            raise HTTPException(status_code=400, detail='В архиве отсутствует panel.db')
        with closing(sqlite3.connect(snapshot)) as check:
            check.execute('PRAGMA trusted_schema=OFF')
            if check.execute('PRAGMA quick_check').fetchone() != ('ok',):
                raise HTTPException(status_code=400, detail='Повреждена база данных')
            check.execute('SELECT id FROM clients LIMIT 0')
    except (tarfile.TarError, sqlite3.Error, EOFError, OSError) as e:
        raise HTTPException(status_code=400, detail='Некорректный backup') from e


def api_clear_directory(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    for child in path.iterdir():
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink()


def api_copy_directory_contents(src: Path, dst: Path) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    for child in src.iterdir():
        target = dst / child.name
        if child.is_dir() and not child.is_symlink():
            shutil.copytree(child, target, dirs_exist_ok=True)
        else:
            shutil.copy2(child, target)


def api_diag_item(group: str, name: str, status: str, message: str, details: dict | None = None) -> dict:
    return {
        'group': group,
        'name': name,
        'status': status if status in ('ok', 'warn', 'fail') else 'warn',
        'message': message,
        'details': api_json_safe(details or {}),
    }


def api_node_diagnostics_payload() -> dict:
    checks = []

    try:
        docker_client = dc()
        docker_client.ping()
        checks.append(api_diag_item('Docker', 'Docker socket', 'ok', 'Docker API доступен'))
    except Exception as e:
        checks.append(api_diag_item('Docker', 'Docker socket', 'fail', 'Docker API недоступен', {'error': str(e)}))
        return {'ok': False, 'ts': int(time.time()), 'summary': {'ok': 0, 'warn': 0, 'fail': 1}, 'checks': checks}

    try:
        panel = docker_client.containers.get(PANEL_CONTAINER)
        status = getattr(panel, 'status', 'unknown') or 'unknown'
        checks.append(api_diag_item('Panel', PANEL_CONTAINER, 'ok' if status == 'running' else 'fail', f'Container status: {status}'))
    except Exception as e:
        checks.append(api_diag_item('Panel', PANEL_CONTAINER, 'fail', 'Контейнер панели не найден', {'error': str(e)}))

    for path, label in ((DATA_DIR, 'Data directory'), (CLIENTS_DIR, 'Clients directory'), (BACKUPS_DIR, 'Backups directory')):
        writable = path.exists() and os.access(path, os.W_OK)
        checks.append(api_diag_item('Storage', label, 'ok' if writable else 'fail', str(path), {'exists': path.exists(), 'writable': writable}))

    try:
        ips = sorted({item[4][0] for item in socket.getaddrinfo(PANEL_HOST, None)})
        checks.append(api_diag_item('Network', 'Panel DNS', 'ok', f'{PANEL_HOST} resolves', {'ips': ips}))
    except Exception as e:
        checks.append(api_diag_item('Network', 'Panel DNS', 'fail', f'{PANEL_HOST} не резолвится', {'error': str(e)}))

    try:
        ips = sorted({item[4][0] for item in socket.getaddrinfo(VPN_ENDPOINT_HOST, None)})
        checks.append(api_diag_item('Network', 'VPN endpoint DNS', 'ok', f'{VPN_ENDPOINT_HOST} resolves', {'ips': ips}))
    except Exception as e:
        checks.append(api_diag_item('Network', 'VPN endpoint DNS', 'fail', f'{VPN_ENDPOINT_HOST} не резолвится', {'error': str(e)}))

    caddy_found = False
    try:
        for container in docker_client.containers.list(all=True):
            name = (container.name or '').lower()
            if 'caddy' in name:
                caddy_found = True
                status = getattr(container, 'status', 'unknown') or 'unknown'
                checks.append(api_diag_item('Reverse proxy', container.name, 'ok' if status == 'running' else 'warn', f'Container status: {status}'))
        if not caddy_found:
            checks.append(api_diag_item('Reverse proxy', 'Caddy', 'warn', 'Caddy container не найден. Если reverse proxy стоит на host/systemd, это нормально.'))
    except Exception as e:
        checks.append(api_diag_item('Reverse proxy', 'Caddy', 'warn', 'Не удалось проверить Caddy', {'error': str(e)}))

    for protocol, p in PROTOCOLS.items():
        title = p['title']
        container = None
        try:
            container = docker_client.containers.get(p['container'])
            status = getattr(container, 'status', 'unknown') or 'unknown'
            checks.append(api_diag_item(title, 'Container', 'ok' if status == 'running' else 'fail', f"{p['container']}: {status}"))
        except Exception as e:
            checks.append(api_diag_item(title, 'Container', 'fail', f"Контейнер {p['container']} не найден", {'error': str(e)}))
            continue

        try:
            config_test = exec_c(p['container'], ['sh', '-lc', f"test -f {shlex.quote(p['config_path'])} && echo ok || echo missing"], check=False)
            checks.append(api_diag_item(title, 'Config path', 'ok' if config_test.strip() == 'ok' else 'fail', p['config_path']))
        except Exception as e:
            checks.append(api_diag_item(title, 'Config path', 'fail', 'Не удалось проверить config path', {'error': str(e)}))

        try:
            raw = exec_c(p['container'], [p['tool'], 'show', p['interface']], check=True)
            checks.append(api_diag_item(title, f"{p['tool']} show", 'ok', f"Interface {p['interface']} отвечает", {'output_head': raw[:400]}))
        except Exception as e:
            checks.append(api_diag_item(title, f"{p['tool']} show", 'fail', f"Interface {p['interface']} не отвечает", {'error': str(e)}))

        try:
            listen_port = interface_listen_port(protocol)
            published_port = docker_published_udp_port(protocol)
            ports = (container.attrs.get('NetworkSettings') or {}).get('Ports') or {}
            bindings = {k: v for k, v in ports.items() if str(k).endswith('/udp')}
            status = 'ok' if str(published_port).strip() else 'warn'
            checks.append(api_diag_item(title, 'UDP endpoint', status, f"{VPN_ENDPOINT_HOST}:{published_port}", {'listen_port': listen_port, 'configured_port': p['port'], 'bindings': bindings, 'vpn_egress_ip': VPN_EGRESS_IP}))
        except Exception as e:
            checks.append(api_diag_item(title, 'UDP endpoint', 'warn', 'Не удалось определить published UDP port', {'error': str(e)}))

    summary = {
        'ok': sum(1 for item in checks if item['status'] == 'ok'),
        'warn': sum(1 for item in checks if item['status'] == 'warn'),
        'fail': sum(1 for item in checks if item['status'] == 'fail'),
    }
    return {'ok': summary['fail'] == 0, 'ts': int(time.time()), 'summary': summary, 'checks': checks}


def api_user_where(user: dict, alias: str = 'c') -> tuple[str, list]:
    if user.get('is_admin'):
        return '', []
    return f" AND {alias}.owner_id = ?", [user.get('id')]


def api_user_peer_count(user: dict) -> int:
    if user.get('is_admin'):
        return 0
    with db() as conn:
        row = conn.execute(
            'SELECT COUNT(*) AS n FROM clients WHERE COALESCE(deleted_at, 0) = 0 AND owner_id = ?',
            (user.get('id'),),
        ).fetchone()
    return int(row['n'])


def api_user_quota(user: dict) -> dict:
    if user.get('is_admin'):
        return {'limited': False, 'limit': None, 'used': 0, 'remaining': None}
    limit = int(user.get('peer_limit') or 0)
    used = api_user_peer_count(user)
    return {'limited': True, 'limit': limit, 'used': used, 'remaining': max(0, limit - used)}


def api_parse_expires_at(value) -> int | None:
    if value in (None, '', False):
        return None
    try:
        ts = int(value)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail='Некорректный срок действия peer')
    if ts <= 0:
        return None
    if ts < int(time.time()) - 86400:
        raise HTTPException(status_code=400, detail='Срок действия уже в прошлом')
    return ts


def api_parse_user_expires_at(value) -> int | None:
    ts = api_parse_expires_at(value)
    if not ts:
        return None
    if ts > int(time.time()) + 366 * 86400:
        raise HTTPException(status_code=400, detail='Срок пользователя не может быть больше 1 года')
    return ts


def api_parse_traffic_limit(value) -> int:
    if value in (None, '', False):
        return 0
    try:
        limit = int(value)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail='Некорректный лимит трафика')
    if limit < 0:
        raise HTTPException(status_code=400, detail='Лимит трафика не может быть отрицательным')
    return limit


def api_expiration_payload(expires_at: int | None, enabled: bool) -> dict:
    if not expires_at:
        return {'enabled': False, 'expires_at': None, 'expired': False, 'seconds_left': None, 'label': 'без срока'}
    now = int(time.time())
    seconds_left = int(expires_at) - now
    expired = seconds_left <= 0
    if expired:
        label = 'истек'
    elif seconds_left < 86400:
        label = f"истекает через {max(1, seconds_left // 3600)} ч"
    else:
        label = f"истекает через {max(1, seconds_left // 86400)} д"
    return {
        'enabled': True,
        'expires_at': int(expires_at),
        'expired': expired,
        'seconds_left': seconds_left,
        'label': label,
        'active': enabled and not expired,
    }


def api_traffic_limit_payload(limit_bytes: int, live_peer: dict | None, counter: dict | None = None) -> dict:
    limit = max(0, int(limit_bytes or 0))
    rx = int((live_peer or {}).get('rx') or 0)
    tx = int((live_peer or {}).get('tx') or 0)
    if counter:
        rx = int(counter.get('rx_total') or 0)
        tx = int(counter.get('tx_total') or 0)
    used = rx + tx
    if limit <= 0:
        return {'enabled': False, 'limit_bytes': 0, 'used_bytes': used, 'rx_bytes': rx, 'tx_bytes': tx, 'remaining_bytes': None, 'percent': 0, 'exceeded': False, 'label': 'без лимита'}
    remaining = max(0, limit - used)
    percent = min(100, round((used / limit) * 100, 1)) if limit else 0
    return {
        'enabled': True,
        'limit_bytes': limit,
        'used_bytes': used,
        'rx_bytes': rx,
        'tx_bytes': tx,
        'remaining_bytes': remaining,
        'percent': percent,
        'exceeded': used >= limit,
        'label': f"{human_bytes(used)} / {human_bytes(limit)}",
    }


def api_user_traffic_totals(user_id: int) -> dict:
    with db() as conn:
        row = conn.execute(
            """
            SELECT
                COALESCE(SUM(pt.rx_total), 0) AS rx_total,
                COALESCE(SUM(pt.tx_total), 0) AS tx_total
            FROM clients c
            LEFT JOIN peer_traffic_counters pt ON pt.client_id = c.id
            WHERE COALESCE(c.deleted_at, 0) = 0
              AND c.owner_id = ?
            """,
            (int(user_id),),
        ).fetchone()
    return {
        'rx_total': int(row['rx_total'] or 0),
        'tx_total': int(row['tx_total'] or 0),
    }


def api_user_traffic_limit_payload(user_id: int, limit_bytes: int) -> dict:
    return api_traffic_limit_payload(limit_bytes, None, api_user_traffic_totals(user_id))


def api_disable_expired_peers() -> int:
    now = int(time.time())
    with db() as conn:
        rows = conn.execute(
            """
            SELECT id, name, protocol, public_key, ip_cidr, expires_at
            FROM clients
            WHERE COALESCE(deleted_at, 0) = 0
              AND enabled = 1
              AND expires_at IS NOT NULL
              AND expires_at > 0
              AND expires_at <= ?
            """,
            (now,),
        ).fetchall()
    for row in rows:
        try:
            remove_peer(row['protocol'], row['public_key'])
            with db() as conn:
                conn.execute('UPDATE clients SET enabled = 0 WHERE id = ?', (int(row['id']),))
                conn.commit()
            api_audit_log(
                None,
                {'username': 'system', 'role': 'system', 'is_admin': True},
                'peer.expire',
                'peer',
                int(row['id']),
                row['name'],
                {'protocol': row['protocol'], 'ip_cidr': row['ip_cidr'], 'expires_at': int(row['expires_at'])},
            )
            telegram_notify(
                "peer отключён по сроку",
                [f"{row['name']} / {row['protocol']}", f"IP: {row['ip_cidr']}"],
            )
        except Exception as e:
            print(f"Failed to auto-disable expired peer {row['id']}: {e}")
    if rows:
        runtime_cache_clear()
    return len(rows)


def api_disable_traffic_limited_peers(live: dict, counters: dict | None = None) -> int:
    counters = counters if counters is not None else api_record_peer_traffic_counters(live)
    with db() as conn:
        rows = conn.execute(
            """
            SELECT id, name, protocol, public_key, ip_cidr, traffic_limit_bytes
            FROM clients
            WHERE COALESCE(deleted_at, 0) = 0
              AND enabled = 1
              AND traffic_limit_bytes > 0
            """
        ).fetchall()
    disabled = 0
    for row in rows:
        lp = (live.get(row['protocol']) or {}).get(row['public_key'])
        counter = counters.get(int(row['id'])) if counters else None
        if not lp and not counter:
            continue
        if counter:
            used = int(counter.get('rx_total') or 0) + int(counter.get('tx_total') or 0)
        else:
            used = int(lp.get('rx') or 0) + int(lp.get('tx') or 0)
        limit = int(row['traffic_limit_bytes'] or 0)
        if used < limit:
            continue
        try:
            remove_peer(row['protocol'], row['public_key'])
            with db() as conn:
                conn.execute('UPDATE clients SET enabled = 0 WHERE id = ?', (int(row['id']),))
                conn.commit()
            disabled += 1
            api_audit_log(
                None,
                {'username': 'system', 'role': 'system', 'is_admin': True},
                'peer.traffic_limit',
                'peer',
                int(row['id']),
                row['name'],
                {'protocol': row['protocol'], 'ip_cidr': row['ip_cidr'], 'used_bytes': used, 'limit_bytes': limit},
            )
            telegram_notify(
                "peer отключён по лимиту трафика",
                [f"{row['name']} / {row['protocol']}", f"Использовано: {human_bytes(used)} из {human_bytes(limit)}"],
            )
        except Exception as e:
            print(f"Failed to auto-disable traffic-limited peer {row['id']}: {e}")
    if disabled:
        runtime_cache_clear()
    return disabled


def api_disable_user_traffic_limited_peers() -> int:
    with db() as conn:
        users = users_with_totals(conn, limited=True)
    disabled = 0
    for panel_user in users:
        limit = int(panel_user['traffic_limit_bytes'] or 0)
        traffic = api_traffic_limit_payload(limit, None, dict(panel_user))
        if not traffic['exceeded']:
            continue
        with db() as conn:
            peers = conn.execute(
                """
                SELECT id, name, protocol, public_key, ip_cidr
                FROM clients
                WHERE COALESCE(deleted_at, 0) = 0
                  AND enabled = 1
                  AND owner_id = ?
                """,
                (int(panel_user['id']),),
            ).fetchall()
        user_disabled = 0
        for row in peers:
            try:
                remove_peer(row['protocol'], row['public_key'])
                with db() as conn:
                    conn.execute('UPDATE clients SET enabled = 0 WHERE id = ?', (int(row['id']),))
                    conn.commit()
                disabled += 1
                user_disabled += 1
            except Exception as e:
                print(f"Failed to auto-disable user traffic-limited peer {row['id']}: {e}")
        if user_disabled:
            api_audit_log(
                None,
                {'username': 'system', 'role': 'system', 'is_admin': True},
                'user.traffic_limit',
                'panel_user',
                int(panel_user['id']),
                panel_user['username'],
                {
                    'disabled_peers': user_disabled,
                    'used_bytes': traffic['used_bytes'],
                    'limit_bytes': limit,
                },
            )
            telegram_notify(
                "пользователь превысил лимит трафика",
                [
                    f"Пользователь: {panel_user['username']}",
                    f"Отключено peer'ов: {user_disabled}",
                    f"Использовано: {human_bytes(traffic['used_bytes'])} из {human_bytes(limit)}",
                ],
            )
    if disabled:
        runtime_cache_clear()
    return disabled


def api_error(message: str, status_code: int = 400, **extra):
    payload = {'ok': False, 'error': message}
    payload.update(extra)
    return JSONResponse(payload, status_code=status_code)


def telegram_enabled() -> bool:
    value = panel_setting_get("telegram_enabled")
    if value is None:
        return TELEGRAM_ENABLED
    return value == "1"


def telegram_bot_token() -> str:
    return panel_setting_get("telegram_bot_token", TELEGRAM_BOT_TOKEN) or ""


def telegram_chat_id() -> str:
    return panel_setting_get("telegram_chat_id", TELEGRAM_CHAT_ID) or ""


def telegram_token_suffix() -> str:
    token = telegram_bot_token()
    return token[-6:] if token else ""


def telegram_configured() -> bool:
    return bool(telegram_bot_token() and telegram_chat_id())


def telegram_status_payload() -> dict:
    return {
        "ok": True,
        "enabled": telegram_enabled(),
        "configured": telegram_configured(),
        "chat_id": telegram_chat_id(),
        "token_suffix": telegram_token_suffix(),
        "env_token_present": bool(TELEGRAM_BOT_TOKEN),
        "env_chat_present": bool(TELEGRAM_CHAT_ID),
        "db_token_present": bool(panel_setting_get("telegram_bot_token", "")),
        "db_chat_present": bool(panel_setting_get("telegram_chat_id", "")),
    }


def telegram_send_message(title: str, lines: list[str] | None = None) -> bool:
    if not telegram_enabled() or not telegram_configured():
        return False
    text_lines = [f"3WG Core: {title}"]
    for line in lines or []:
        clean = str(line).strip()
        if clean:
            text_lines.append(clean)
    payload = json.dumps({
        "chat_id": telegram_chat_id(),
        "text": "\n".join(text_lines),
        "disable_web_page_preview": True,
    }).encode("utf-8")
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{telegram_bot_token()}/sendMessage",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=7) as resp:
            return 200 <= int(resp.status) < 300
    except Exception as e:
        print(f"Telegram notify failed: {e}")
        return False


def telegram_notify(title: str, lines: list[str] | None = None, wait: bool = False) -> bool:
    if wait:
        return telegram_send_message(title, lines)
    if not telegram_enabled() or not telegram_configured():
        return False
    threading.Thread(target=telegram_send_message, args=(title, lines), daemon=True).start()
    return True


async def api_read_payload(request: Request) -> dict:
    ctype = request.headers.get('content-type', '')
    if 'application/json' in ctype:
        try:
            data = await request.json()
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}
    try:
        form = await request.form()
        data = dict(form)
        if hasattr(form, 'getlist'):
            values = form.getlist('protocols') or form.getlist('protocol')
            if values:
                data['protocols'] = values
        return data
    except Exception:
        return {}


def api_protocol_state(protocol: str, include_raw: bool = False) -> dict:
    def load():
        p = proto(protocol)
        endpoint_port = docker_published_udp_port(protocol)
        item = {
            'protocol': protocol,
            'title': p['title'],
            'container': p['container'],
            'interface': p['interface'],
            'tool': p['tool'],
            'port': int(str(endpoint_port)),
            'configured_port': int(str(p['port'])),
            'panel_host': PANEL_HOST,
            'endpoint_host': VPN_ENDPOINT_HOST,
            'legacy_endpoint_host': ENDPOINT_HOST,
            'vpn_egress_ip': VPN_EGRESS_IP,
            'endpoint': f"{VPN_ENDPOINT_HOST}:{endpoint_port}",
            'network': p['network'],
            'available': False,
            'container_status': 'unknown',
            'reason': 'not checked',
        }
        try:
            container = dc().containers.get(p['container'])
            item['container_status'] = getattr(container, 'status', 'unknown') or 'unknown'
        except Exception as e:
            item['reason'] = 'container unavailable: ' + str(e)
            return item
        try:
            raw = exec_c(p['container'], [p['tool'], 'show', p['interface']], check=True)
            item['available'] = True
            item['reason'] = 'ok'
            item['raw'] = raw
        except Exception as e:
            item['reason'] = str(e)
        return item

    item = dict(cache_value(("protocol_state", protocol), RUNTIME_CACHE_TTL_SECONDS, load))
    if not include_raw:
        item.pop('raw', None)
    return item


def api_live_maps() -> tuple[dict, dict]:
    live = {}
    errors = {}
    for protocol in PROTOCOLS:
        try:
            live[protocol] = {x['public_key']: x for x in live_peers(protocol)}
        except Exception as e:
            live[protocol] = {}
            errors[protocol] = str(e)
    return live, errors


def api_protocol_traffic_totals(live: dict | None = None) -> dict:
    live = live if live is not None else api_live_maps()[0]
    totals = {}
    for protocol, p in PROTOCOLS.items():
        rows = live.get(protocol, {}) if live else {}
        rx = sum(int(peer.get('rx') or 0) for peer in rows.values())
        tx = sum(int(peer.get('tx') or 0) for peer in rows.values())
        totals[protocol] = {
            'protocol': protocol,
            'title': p['title'],
            'interface': p['interface'],
            'rx': rx,
            'tx': tx,
            'total': rx + tx,
        }
    return totals


def api_record_traffic_snapshot(live: dict | None = None, min_interval: int = 60) -> dict:
    now = int(time.time())
    totals = api_protocol_traffic_totals(live)
    with db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS traffic_snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts INTEGER NOT NULL,
                protocol TEXT NOT NULL,
                interface TEXT NOT NULL,
                rx INTEGER NOT NULL,
                tx INTEGER NOT NULL
            )
        """)
        conn.execute('CREATE INDEX IF NOT EXISTS idx_traffic_snapshots_protocol_ts ON traffic_snapshots(protocol, ts)')
        for protocol, item in totals.items():
            row = conn.execute(
                'SELECT ts, rx, tx FROM traffic_snapshots WHERE protocol = ? ORDER BY ts DESC LIMIT 1',
                (protocol,),
            ).fetchone()
            if row and int(row['ts']) > now - min_interval:
                continue
            conn.execute(
                'INSERT INTO traffic_snapshots(ts, protocol, interface, rx, tx) VALUES (?, ?, ?, ?, ?)',
                (now, protocol, item['interface'], int(item['rx']), int(item['tx'])),
            )
        conn.commit()
    return totals


def api_record_peer_traffic_counters(live: dict | None = None) -> dict[int, dict]:
    return record_samples(db, live if live is not None else api_live_maps()[0], int(time.time()))


def api_traffic_history_payload(protocol: str, days: int = 30) -> dict:
    if protocol not in PROTOCOLS:
        raise HTTPException(status_code=404, detail='Unknown protocol')
    days = max(1, min(int(days or 30), 90))
    live, _ = api_live_maps()
    counters = api_record_peer_traffic_counters(live)
    current = api_record_traffic_snapshot(live, min_interval=60).get(protocol)
    since = int(time.time()) - days * 86400
    with db() as conn:
        rows = conn.execute(
            'SELECT ts, rx, tx FROM traffic_snapshots WHERE protocol = ? AND ts >= ? ORDER BY ts ASC',
            (protocol, since),
        ).fetchall()
    buckets = {}
    for row in rows:
        day_ts = int(time.mktime(time.gmtime(int(row['ts']))[:3] + (0, 0, 0, 0, 0, 0)))
        item = buckets.setdefault(day_ts, {'day': day_ts, 'first_rx': int(row['rx']), 'first_tx': int(row['tx']), 'last_rx': int(row['rx']), 'last_tx': int(row['tx'])})
        item['last_rx'] = int(row['rx'])
        item['last_tx'] = int(row['tx'])
    today = int(time.mktime(time.gmtime(int(time.time()))[:3] + (0, 0, 0, 0, 0, 0)))
    series = []
    for i in range(days - 1, -1, -1):
        day = today - i * 86400
        item = buckets.get(day)
        rx = max(0, item['last_rx'] - item['first_rx']) if item else 0
        tx = max(0, item['last_tx'] - item['first_tx']) if item else 0
        series.append({'day': day, 'rx': rx, 'tx': tx, 'total': rx + tx})
    return {
        'ok': True,
        'protocol': protocol,
        'title': PROTOCOLS[protocol]['title'],
        'interface': PROTOCOLS[protocol]['interface'],
        'days': days,
        'current': current,
        'series': series,
        'month_total': sum(x['total'] for x in series),
        'note': 'История начинает накапливаться с момента включения snapshots.',
    }


ONLINE_HANDSHAKE_WINDOW_SECONDS = 180


def api_recent_handshake(lp: dict | None) -> tuple[bool, int | None]:
    if not lp:
        return False, None
    try:
        latest = int(str(lp.get('latest_handshake') or '0'))
    except (TypeError, ValueError):
        return False, None
    if latest <= 0:
        return False, None
    age = max(0, int(time.time()) - latest)
    return age <= ONLINE_HANDSHAKE_WINDOW_SECONDS, age


def api_clean_category_name(name: str) -> str:
    return re.sub(r'\s+', ' ', str(name or '').strip())[:64]


def api_category_id(value) -> int | None:
    if value in (None, '', 'null', 'none', 0, '0'):
        return None
    try:
        category_id = int(value)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail='Некорректная категория')
    with db() as conn:
        row = conn.execute('SELECT id FROM categories WHERE id = ?', (category_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail='Категория не найдена')
    return category_id


def api_categories_payload() -> list[dict]:
    with db() as conn:
        rows = conn.execute("""
            SELECT
                cat.id,
                cat.name,
                cat.created_at,
                COUNT(c.id) AS peers_count
            FROM categories cat
            LEFT JOIN clients c
                ON c.category_id = cat.id
                AND COALESCE(c.deleted_at, 0) = 0
            GROUP BY cat.id
            ORDER BY lower(cat.name)
        """).fetchall()
    return [
        {
            'id': int(row['id']),
            'name': row['name'],
            'created_at': int(row['created_at']),
            'peers_count': int(row['peers_count']),
        }
        for row in rows
    ]


def api_panel_user_payload(row) -> dict:
    count = row['peers_used']
    traffic_limit_bytes = int(row['traffic_limit_bytes']) if 'traffic_limit_bytes' in row.keys() and row['traffic_limit_bytes'] else 0
    traffic_limit = api_traffic_limit_payload(traffic_limit_bytes, None, dict(row))
    expires_at = int(row['expires_at']) if 'expires_at' in row.keys() and row['expires_at'] else None
    return {
        'id': int(row['id']),
        'username': row['username'],
        'role': row['role'],
        'peer_limit': int(row['peer_limit']),
        'peers_used': int(count),
        'traffic_limit_bytes': traffic_limit_bytes,
        'traffic_limit': traffic_limit,
        'expires_at': expires_at,
        'expiration': api_expiration_payload(expires_at, bool(row['enabled'])),
        'enabled': bool(row['enabled']),
        'created_at': int(row['created_at']),
    }


def api_panel_users_payload() -> list[dict]:
    with db() as conn:
        rows = users_with_totals(conn)
    return [api_panel_user_payload(row) for row in rows]


def api_peer_payload(c, live: dict | None = None, include_config: bool = False, counters: dict | None = None) -> dict:
    protocol = c['protocol']
    p = PROTOCOLS[protocol]
    endpoint = client_endpoint(protocol)
    lp = live.get(protocol, {}).get(c['public_key']) if live else None
    active, handshake_age = api_recent_handshake(lp)
    enabled = bool(c['enabled'])
    expires_at = int(c['expires_at']) if 'expires_at' in c.keys() and c['expires_at'] else None
    expiration = api_expiration_payload(expires_at, enabled)
    traffic_limit_bytes = int(c['traffic_limit_bytes']) if 'traffic_limit_bytes' in c.keys() and c['traffic_limit_bytes'] else 0
    counter = counters.get(int(c['id'])) if counters else None
    traffic_limit = api_traffic_limit_payload(traffic_limit_bytes, lp, counter)
    owner_username = c['owner_username'] if 'owner_username' in c.keys() and c['owner_username'] else PANEL_USER
    payload = {
        'id': int(c['id']),
        'name': c['name'],
        'protocol': protocol,
        'protocol_title': p['title'],
        'category_id': int(c['category_id']) if 'category_id' in c.keys() and c['category_id'] is not None else None,
        'category_name': c['category_name'] if 'category_name' in c.keys() else None,
        'owner_id': int(c['owner_id']) if 'owner_id' in c.keys() and c['owner_id'] is not None else None,
        'owner_username': owner_username,
        'created_by_label': owner_username,
        'note': c['note'] if 'note' in c.keys() and c['note'] else '',
        'ip_cidr': c['ip_cidr'],
        'public_key': c['public_key'],
        'enabled': enabled,
        'created_at': int(c['created_at']),
        'expires_at': expires_at,
        'expiration': expiration,
        'traffic_limit_bytes': traffic_limit_bytes,
        'traffic_limit': traffic_limit,
        'traffic_counter': counter,
        'deleted_at': int(c['deleted_at']) if 'deleted_at' in c.keys() else 0,
        'endpoint': endpoint,
        'status': 'limited' if traffic_limit['exceeded'] else ('expired' if expiration['expired'] else ('active' if enabled and active else ('offline' if enabled else 'disabled'))),
        'online_window_seconds': ONLINE_HANDSHAKE_WINDOW_SECONDS,
        'handshake_age_seconds': handshake_age,
        'live': lp or None,
        'links': {
            'html': f"/client/{c['id']}",
            'download': f"/client/{c['id']}/download",
            'download_vpn': f"/client/{c['id']}/download-vpn" if protocol == 'amneziawg' else None,
            'qr_native': f"/client/{c['id']}/qr/native",
            'qr_native_png': f"/client/{c['id']}/qr/native/download",
            'qr_amnezia_vpn': f"/client/{c['id']}/qr/amnezia-vpn" if protocol == 'amneziawg' else None,
            'qr_amnezia_vpn_png': f"/client/{c['id']}/qr/amnezia-vpn/download" if protocol == 'amneziawg' else None,
            'enable': f"/api/peers/{c['id']}/enable",
            'disable': f"/api/peers/{c['id']}/disable",
            'traffic_reset': f"/api/peers/{c['id']}/traffic-reset",
            'delete': f"/api/peers/{c['id']}",
        },
    }
    if include_config:
        payload['config'] = read_conf(c)
    return payload


def api_check_payload(status: str, name: str, message: str, details: dict | None = None) -> dict:
    return {'status': status, 'name': name, 'message': message, 'details': details or {}}


def api_peer_diagnostics_payload(c) -> dict:
    live, errors = api_live_maps()
    counters = api_record_peer_traffic_counters(live)
    peer = api_peer_payload(c, live=live, include_config=False, counters=counters)
    protocol = c['protocol']
    p = PROTOCOLS[protocol]
    lp = (live.get(protocol) or {}).get(c['public_key'])
    active, handshake_age = api_recent_handshake(lp)
    checks = []

    protocol_state = api_protocol_state(protocol)
    if protocol_state.get('available'):
        checks.append(api_check_payload('ok', 'Protocol interface', f"{p['title']} доступен: {p['container']} / {p['interface']}", protocol_state))
    else:
        checks.append(api_check_payload('fail', 'Protocol interface', protocol_state.get('reason') or 'protocol unavailable', protocol_state))

    try:
        status = protocol_state.get('container_status') or 'unknown'
        checks.append(api_check_payload('ok' if status == 'running' else 'fail', 'Docker container', f"{p['container']} status: {status}", {'container': p['container'], 'status': status}))
    except Exception as exc:
        checks.append(api_check_payload('fail', 'Docker container', str(exc), {'container': p['container']}))

    config_path = Path(c['config_path'])
    if config_path.exists():
        checks.append(api_check_payload('ok', 'Client config file', str(config_path), {'path': str(config_path), 'size': config_path.stat().st_size}))
    else:
        checks.append(api_check_payload('fail', 'Client config file', f"Файл не найден: {config_path}", {'path': str(config_path)}))

    if lp:
        checks.append(api_check_payload('ok', 'Peer in live interface', 'Peer найден в live выводе контейнера', {'public_key': short_key(c['public_key']), 'endpoint': lp.get('endpoint')}))
    elif peer.get('enabled'):
        checks.append(api_check_payload('fail', 'Peer in live interface', 'Peer включён в панели, но не найден в live-интерфейсе', {'public_key': short_key(c['public_key'])}))
    else:
        checks.append(api_check_payload('warn', 'Peer in live interface', 'Peer отключён, поэтому в live-интерфейсе может отсутствовать', {'public_key': short_key(c['public_key'])}))

    if not peer.get('enabled'):
        checks.append(api_check_payload('warn', 'Access state', 'Peer отключён администратором', {'enabled': False}))
    elif peer.get('expiration', {}).get('expired'):
        checks.append(api_check_payload('fail', 'Access state', 'Срок действия peer истёк', peer.get('expiration')))
    elif peer.get('traffic_limit', {}).get('exceeded'):
        checks.append(api_check_payload('fail', 'Access state', 'Лимит трафика peer исчерпан', peer.get('traffic_limit')))
    else:
        checks.append(api_check_payload('ok', 'Access state', 'Peer разрешён к подключению', {'status': peer.get('status')}))

    endpoint = (lp or {}).get('endpoint')
    if endpoint and endpoint != '(none)':
        checks.append(api_check_payload('ok', 'Client endpoint', endpoint, {'endpoint': endpoint}))
    elif active:
        checks.append(api_check_payload('warn', 'Client endpoint', 'Handshake есть, endpoint не определён', {'endpoint': endpoint or '(none)'}))
    else:
        checks.append(api_check_payload('warn', 'Client endpoint', 'Клиент ещё не подключался или endpoint пустой', {'endpoint': endpoint or '(none)'}))

    if active:
        checks.append(api_check_payload('ok', 'Handshake freshness', f"Последний handshake {handshake_age} сек. назад", {'age_seconds': handshake_age, 'window_seconds': ONLINE_HANDSHAKE_WINDOW_SECONDS}))
    elif handshake_age is not None:
        checks.append(api_check_payload('warn', 'Handshake freshness', f"Handshake был {handshake_age} сек. назад, сейчас не считаем online", {'age_seconds': handshake_age, 'window_seconds': ONLINE_HANDSHAKE_WINDOW_SECONDS}))
    else:
        checks.append(api_check_payload('warn', 'Handshake freshness', 'Handshake ещё не зафиксирован', {'age_seconds': None}))

    rx = int((lp or {}).get('rx') or 0)
    tx = int((lp or {}).get('tx') or 0)
    if rx or tx:
        checks.append(api_check_payload('ok', 'Traffic counters', f"RX {human_bytes(rx)} / TX {human_bytes(tx)}", {'rx': rx, 'tx': tx}))
    else:
        checks.append(api_check_payload('warn', 'Traffic counters', 'Трафика пока нет', {'rx': rx, 'tx': tx}))

    if errors:
        checks.append(api_check_payload('warn', 'Live map errors', '; '.join(errors[:3]), {'errors': errors}))

    summary = {
        'ok': sum(1 for item in checks if item['status'] == 'ok'),
        'warn': sum(1 for item in checks if item['status'] == 'warn'),
        'fail': sum(1 for item in checks if item['status'] == 'fail'),
    }
    return {'ok': True, 'peer': peer, 'summary': summary, 'checks': checks, 'checked_at': int(time.time())}




node_routes.register(app, sys.modules[__name__])


archive_routes.register(app, sys.modules[__name__])


account_routes.register(app, sys.modules[__name__])


peer_routes.register(app, sys.modules[__name__])
# === 3WG P2P GUARD API START ===
P2P_GUARD_CHAIN = '3WG-P2P-GUARD'
P2P_GUARD_DEFAULTS = {
    'enabled': False,
    'mode': 'soft',
    'allow_udp_ports': '53,123,443',
    'updated_at': 0,
}
P2P_GUARD_PORTS = '6881:6999,6969,51413,2710,4444,45100:45199'
P2P_GUARD_SIGNATURES = [
    'BitTorrent protocol',
    'announce_peer',
    'find_node',
    'get_peers',
    'info_hash',
    'peer_id=',
    'torrent',
]


def p2p_guard_settings() -> dict:
    raw = panel_setting_get('p2p_guard')
    settings = dict(P2P_GUARD_DEFAULTS)
    if raw:
        try:
            loaded = json.loads(raw)
            if isinstance(loaded, dict):
                settings.update(loaded)
        except Exception:
            pass
    mode = str(settings.get('mode') or 'soft').strip().lower()
    if mode not in ('soft', 'strict'):
        mode = 'soft'
    settings['mode'] = mode
    settings['enabled'] = bool(settings.get('enabled'))
    settings['allow_udp_ports'] = p2p_guard_normalize_ports(settings.get('allow_udp_ports') or '53,123,443')
    try:
        settings['updated_at'] = int(settings.get('updated_at') or 0)
    except (TypeError, ValueError):
        settings['updated_at'] = 0
    return settings


def p2p_guard_save_settings(settings: dict) -> dict:
    clean = dict(P2P_GUARD_DEFAULTS)
    clean.update(settings or {})
    clean['enabled'] = bool(clean.get('enabled'))
    clean['mode'] = str(clean.get('mode') or 'soft').strip().lower()
    if clean['mode'] not in ('soft', 'strict'):
        clean['mode'] = 'soft'
    clean['allow_udp_ports'] = p2p_guard_normalize_ports(clean.get('allow_udp_ports') or '53,123,443')
    clean['updated_at'] = int(time.time())
    panel_setting_set('p2p_guard', json.dumps(clean, ensure_ascii=False, separators=(',', ':')))
    return p2p_guard_settings()


def p2p_guard_normalize_ports(value) -> str:
    raw = str(value or '').replace(' ', '')
    if not raw:
        return '53,123,443'
    parts = []
    for item in raw.split(','):
        if not item:
            continue
        if ':' in item or '-' in item:
            sep = ':' if ':' in item else '-'
            left, right = item.split(sep, 1)
            if not left.isdigit() or not right.isdigit():
                raise HTTPException(status_code=400, detail='Некорректный список UDP портов')
            a, b = int(left), int(right)
            if a < 1 or b > 65535 or a > b:
                raise HTTPException(status_code=400, detail='Некорректный диапазон UDP портов')
            parts.append(f'{a}:{b}')
        else:
            if not item.isdigit():
                raise HTTPException(status_code=400, detail='Некорректный список UDP портов')
            port = int(item)
            if port < 1 or port > 65535:
                raise HTTPException(status_code=400, detail='Некорректный UDP порт')
            parts.append(str(port))
    return ','.join(dict.fromkeys(parts)) or '53,123,443'


def p2p_guard_exec(protocol: str, args: list[str]) -> dict:
    p = proto(protocol)
    started = time.time()
    try:
        container = dc().containers.get(p['container'])
        result = container.exec_run(args, stdout=True, stderr=True)
        output = result.output.decode('utf-8', errors='replace') if isinstance(result.output, (bytes, bytearray)) else str(result.output or '')
        return {
            'ok': result.exit_code == 0,
            'exit_code': int(result.exit_code or 0),
            'output': output.strip(),
            'duration_ms': int((time.time() - started) * 1000),
        }
    except Exception as e:
        return {'ok': False, 'exit_code': 125, 'output': str(e), 'duration_ms': int((time.time() - started) * 1000)}


def p2p_guard_iptables(protocol: str, args: list[str], check: bool = False) -> dict:
    result = p2p_guard_exec(protocol, ['iptables', *args])
    if check and not result['ok']:
        raise RuntimeError(result.get('output') or 'iptables failed')
    return result


def p2p_guard_chain_exists(protocol: str) -> bool:
    return p2p_guard_iptables(protocol, ['-S', P2P_GUARD_CHAIN])['ok']


def p2p_guard_hook_exists(protocol: str) -> bool:
    iface = PROTOCOLS[protocol]['interface']
    in_hook = p2p_guard_iptables(protocol, ['-C', 'FORWARD', '-i', iface, '-j', P2P_GUARD_CHAIN])['ok']
    out_hook = p2p_guard_iptables(protocol, ['-C', 'FORWARD', '-o', iface, '-j', P2P_GUARD_CHAIN])['ok']
    return in_hook and out_hook


def p2p_guard_status_for(protocol: str) -> dict:
    p = PROTOCOLS[protocol]
    state = api_protocol_state(protocol)
    chain = p2p_guard_chain_exists(protocol)
    hook = p2p_guard_hook_exists(protocol) if chain else False
    rules = p2p_guard_iptables(protocol, ['-S', P2P_GUARD_CHAIN]) if chain else {'ok': True, 'output': ''}
    rule_lines = [line for line in (rules.get('output') or '').splitlines() if line.strip()]
    return {
        'protocol': protocol,
        'title': p['title'],
        'container': p['container'],
        'interface': p['interface'],
        'available': bool(state.get('available')),
        'chain': chain,
        'hook': hook,
        'active': chain and hook,
        'rules_count': max(0, len([line for line in rule_lines if line.startswith('-A ')])),
        'rules': rule_lines[:80],
        'error': '' if rules.get('ok', True) else rules.get('output', ''),
    }


def p2p_guard_status_payload() -> dict:
    settings = p2p_guard_settings()
    protocols = {protocol: p2p_guard_status_for(protocol) for protocol in PROTOCOLS}
    return {'ok': True, 'settings': settings, 'protocols': protocols}


def p2p_guard_rule_args(iface: str, settings: dict) -> list[list[str]]:
    rules = [
        ['-N', P2P_GUARD_CHAIN],
        ['-F', P2P_GUARD_CHAIN],
        ['-I', 'FORWARD', '1', '-i', iface, '-j', P2P_GUARD_CHAIN],
        ['-I', 'FORWARD', '1', '-o', iface, '-j', P2P_GUARD_CHAIN],
    ]
    for cidr in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16'):
        rules.append(['-A', P2P_GUARD_CHAIN, '-d', cidr, '-j', 'RETURN'])
    for proto_name in ('tcp', 'udp'):
        rules.append(['-A', P2P_GUARD_CHAIN, '-p', proto_name, '-m', 'multiport', '--dports', P2P_GUARD_PORTS, '-j', 'REJECT'])
    for signature in P2P_GUARD_SIGNATURES:
        for proto_name in ('tcp', 'udp'):
            rules.append(['-A', P2P_GUARD_CHAIN, '-p', proto_name, '-m', 'string', '--algo', 'bm', '--string', signature, '-j', 'REJECT'])
    if settings.get('mode') == 'strict':
        allowed = p2p_guard_normalize_ports(settings.get('allow_udp_ports') or '53,123,443')
        rules.append(['-A', P2P_GUARD_CHAIN, '-p', 'udp', '-m', 'multiport', '--dports', allowed, '-j', 'RETURN'])
        rules.append(['-A', P2P_GUARD_CHAIN, '-p', 'udp', '-j', 'REJECT'])
    rules.append(['-A', P2P_GUARD_CHAIN, '-j', 'RETURN'])
    return rules


def p2p_guard_script_text(protocol: str, settings: dict) -> str:
    iface = PROTOCOLS[protocol]['interface']
    lines = [
        '#!/bin/sh',
        'set -u',
        f'CHAIN={shlex.quote(P2P_GUARD_CHAIN)}',
        f'IFACE={shlex.quote(iface)}',
        'iptables -N "$CHAIN" 2>/dev/null || true',
        'while iptables -C FORWARD -i "$IFACE" -j "$CHAIN" 2>/dev/null; do iptables -D FORWARD -i "$IFACE" -j "$CHAIN" || break; done',
        'while iptables -C FORWARD -o "$IFACE" -j "$CHAIN" 2>/dev/null; do iptables -D FORWARD -o "$IFACE" -j "$CHAIN" || break; done',
        'iptables -F "$CHAIN"',
    ]
    for args in p2p_guard_rule_args(iface, settings):
        if args[0] in ('-N', '-F'):
            continue
        lines.append('iptables ' + ' '.join(shlex.quote(arg) for arg in args))
    return '\n'.join(lines) + '\n'


def p2p_guard_install_script(protocol: str, settings: dict) -> None:
    p = proto(protocol)
    container = dc().containers.get(p['container'])
    put_container_text_file(container, '/opt/amnezia/3wg-p2p-guard.sh', p2p_guard_script_text(protocol, settings), mode=0o755)
    ensure_protocol_autostart(protocol)


def p2p_guard_remove_script(protocol: str) -> None:
    p2p_guard_exec(protocol, ['sh', '-lc', 'rm -f /opt/amnezia/3wg-p2p-guard.sh'])
    try:
        ensure_protocol_autostart(protocol)
    except Exception:
        pass


def p2p_guard_reset_protocol(protocol: str) -> dict:
    iface = PROTOCOLS[protocol]['interface']
    # Delete all matching hooks; Docker/container restarts can occasionally leave duplicates.
    while p2p_guard_iptables(protocol, ['-C', 'FORWARD', '-i', iface, '-j', P2P_GUARD_CHAIN])['ok']:
        p2p_guard_iptables(protocol, ['-D', 'FORWARD', '-i', iface, '-j', P2P_GUARD_CHAIN])
    while p2p_guard_iptables(protocol, ['-C', 'FORWARD', '-o', iface, '-j', P2P_GUARD_CHAIN])['ok']:
        p2p_guard_iptables(protocol, ['-D', 'FORWARD', '-o', iface, '-j', P2P_GUARD_CHAIN])
    p2p_guard_iptables(protocol, ['-F', P2P_GUARD_CHAIN])
    p2p_guard_iptables(protocol, ['-X', P2P_GUARD_CHAIN])
    p2p_guard_remove_script(protocol)
    return p2p_guard_status_for(protocol)


def p2p_guard_apply_protocol(protocol: str, settings: dict) -> dict:
    iface = PROTOCOLS[protocol]['interface']
    p2p_guard_iptables(protocol, ['-N', P2P_GUARD_CHAIN])
    p2p_guard_iptables(protocol, ['-F', P2P_GUARD_CHAIN], check=True)
    while p2p_guard_iptables(protocol, ['-C', 'FORWARD', '-i', iface, '-j', P2P_GUARD_CHAIN])['ok']:
        p2p_guard_iptables(protocol, ['-D', 'FORWARD', '-i', iface, '-j', P2P_GUARD_CHAIN])
    while p2p_guard_iptables(protocol, ['-C', 'FORWARD', '-o', iface, '-j', P2P_GUARD_CHAIN])['ok']:
        p2p_guard_iptables(protocol, ['-D', 'FORWARD', '-o', iface, '-j', P2P_GUARD_CHAIN])
    p2p_guard_iptables(protocol, ['-I', 'FORWARD', '1', '-i', iface, '-j', P2P_GUARD_CHAIN], check=True)
    p2p_guard_iptables(protocol, ['-I', 'FORWARD', '1', '-o', iface, '-j', P2P_GUARD_CHAIN], check=True)
    for args in p2p_guard_rule_args(iface, settings):
        if args[0] in ('-N', '-F', '-I'):
            continue
        p2p_guard_iptables(protocol, args)
    p2p_guard_install_script(protocol, settings)
    return p2p_guard_status_for(protocol)


def p2p_guard_apply_all(settings: dict) -> dict:
    result = {}
    for protocol in PROTOCOLS:
        try:
            result[protocol] = p2p_guard_apply_protocol(protocol, settings) if settings.get('enabled') else p2p_guard_reset_protocol(protocol)
        except Exception as e:
            status = p2p_guard_status_for(protocol)
            status['error'] = str(e)
            result[protocol] = status
    return result


@app.get('/api/p2p-guard')
def api_p2p_guard_get(user=Depends(api_require_admin)):
    return p2p_guard_status_payload()


@app.patch('/api/p2p-guard')
async def api_p2p_guard_update(request: Request, user=Depends(api_require_admin)):
    data = await api_read_payload(request)
    before = p2p_guard_settings()
    settings = p2p_guard_save_settings({
        'enabled': bool(data.get('enabled')),
        'mode': data.get('mode') or before.get('mode') or 'soft',
        'allow_udp_ports': data.get('allow_udp_ports') or before.get('allow_udp_ports') or '53,123,443',
    })
    protocols = await run_in_threadpool(p2p_guard_apply_all, settings)
    api_audit_log(request, user, 'p2p_guard.update', 'security', 'p2p_guard', 'P2P Guard', {'before': before, 'after': settings})
    telegram_notify(
        'P2P Guard обновлён',
        [f"Режим: {'enabled' if settings['enabled'] else 'disabled'} / {settings['mode']}", f"Кто: {user.get('username')}"],
    )
    return {'ok': True, 'settings': settings, 'protocols': protocols}


@app.post('/api/p2p-guard/apply')
async def api_p2p_guard_apply(request: Request, user=Depends(api_require_admin)):
    settings = p2p_guard_settings()
    protocols = await run_in_threadpool(p2p_guard_apply_all, settings)
    api_audit_log(request, user, 'p2p_guard.apply', 'security', 'p2p_guard', 'P2P Guard', {'settings': settings})
    return {'ok': True, 'settings': settings, 'protocols': protocols}
# === 3WG P2P GUARD API END ===


@app.post('/api/auth/password')
async def api_admin_password_change(request: Request):
    current = verify_user_session(request.cookies.get(SESSION_COOKIE) or '')
    if not current or not current.get('is_env_admin'):
        raise HTTPException(status_code=403, detail='Требуется вход основного администратора')
    data = await api_read_payload(request)
    old = str(data.get('current_password', ''))
    new = str(data.get('new_password', ''))
    if not authenticate_user(PANEL_USER, old):
        return api_error('Текущий пароль неверен', status_code=400)
    if len(new) < 12 or len(new) > 1024:
        return api_error('Пароль должен содержать от 12 до 1024 символов', status_code=400)
    if new != str(data.get('confirm_password', '')) or new == old:
        return api_error('Подтвердите новый пароль, отличающийся от текущего', status_code=400)
    hashed = password_hash(new)
    with db() as conn:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute("SELECT value FROM panel_settings WHERE key='admin_password_hash'").fetchone()
        valid = password_verify(old, row['value']) if row else secrets.compare_digest(old.encode('utf-8'), PANEL_PASSWORD.encode('utf-8'))
        if not valid:
            return api_error('Пароль уже изменён. Войдите заново.', status_code=409)
        conn.execute("INSERT INTO panel_settings(key,value,updated_at) VALUES('admin_password_hash',?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at", (hashed, int(time.time())))
    api_audit_log(request, current, 'admin.password.change', 'user', PANEL_USER, 'admin')
    response = JSONResponse({'ok': True})
    response.delete_cookie(SESSION_COOKIE)
    return response


@app.get('/api/node/network')
def api_node_network(user=Depends(api_require_admin)):
    try:
        return update_runner_request('network-status', request_timeout=45)
    except (OSError, RuntimeError, ValueError) as exc:
        return api_error(str(exc), status_code=503)


@app.post('/api/node/network/{action}')
async def api_node_network_action(action: str, request: Request, user=Depends(api_require_admin)):
    if action not in {'preview', 'apply', 'confirm', 'rollback'}:
        return api_error('Неизвестная операция', status_code=404)
    data = await api_read_payload(request)
    if action != 'preview' and data.get('confirm') != 'NETWORK':
        return api_error('Нужно подтверждение NETWORK', status_code=400)
    try:
        result = update_runner_request('network-' + action, request_timeout=45, ip=str(data.get('ip', '')))
    except (OSError, RuntimeError, ValueError) as exc:
        return api_error(str(exc), status_code=409)
    if action != 'preview':
        api_audit_log(request, user, 'network.' + action, 'network', 'ipv4', 'host', {'ip': data.get('ip')})
    return result

# === 3WG REACT API END ===

def _container_system_metric(name: str) -> dict:
    payload = {
        'name': name,
        'running': False,
        'status': 'missing',
        'image': '',
        'restart_count': 0,
        'ports': [],
        'cpu_percent': 0.0,
        'memory': {'usage': 0, 'limit': 0, 'percent': 0.0},
    }
    try:
        c = dc().containers.get(name)
        payload['status'] = c.status
        payload['running'] = c.status == 'running'
        payload['image'] = c.image.tags[0] if c.image.tags else c.image.short_id
        payload['restart_count'] = int(c.attrs.get('RestartCount') or 0)
        ports = c.attrs.get('NetworkSettings', {}).get('Ports') or {}
        payload['ports'] = [
            {'container': key, 'host': ', '.join(f"{p.get('HostIp', '')}:{p.get('HostPort', '')}".strip(':') for p in (value or []))}
            for key, value in sorted(ports.items())
        ]
    except Exception as exc:
        payload['status'] = f'error: {exc}'
    return payload




system_routes.register(app, sys.modules[__name__])


# === 3WG NETWORK TOOLS API START ===
import shutil as _shutil
import subprocess as _subprocess


def _tool_target(value: str) -> str:
    target = str(value or '').strip().rstrip('.')
    if not target or len(target) > 253:
        raise HTTPException(status_code=400, detail='Введите IP-адрес или hostname')
    if any(ch.isspace() for ch in target) or '/' in target or ':' in target and target.count(':') == 1:
        raise HTTPException(status_code=400, detail='Некорректный target')
    try:
        return str(ipaddress.ip_address(target))
    except ValueError:
        pass
    if not re.match(r'^(?=.{1,253}$)([a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)*[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])$', target):
        raise HTTPException(status_code=400, detail='Некорректный hostname')
    return target


def _tool_run(command: list[str], timeout: int = 20) -> dict:
    started = time.time()
    try:
        proc = _subprocess.run(
            command,
            text=True,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
        output = ((proc.stdout or '') + (proc.stderr or '')).strip()
        lines = output.splitlines()[:120]
        return {
            'ok': proc.returncode == 0,
            'return_code': proc.returncode,
            'duration_ms': int((time.time() - started) * 1000),
            'command': ' '.join(shlex.quote(x) for x in command),
            'output': '\n'.join(lines),
            'truncated': len(output.splitlines()) > len(lines),
        }
    except _subprocess.TimeoutExpired as exc:
        output = ((exc.stdout or '') + (exc.stderr or '')).strip()
        return {
            'ok': False,
            'return_code': 124,
            'duration_ms': int((time.time() - started) * 1000),
            'command': ' '.join(shlex.quote(x) for x in command),
            'output': output or 'Timeout',
            'truncated': False,
        }


def _tool_protocol(value: str | None) -> str | None:
    protocol = str(value or '').strip()
    if not protocol:
        return None
    if protocol not in PROTOCOLS:
        raise HTTPException(status_code=400, detail='Некорректный protocol')
    return protocol


def _tool_run_in_protocol(protocol: str | None, command: list[str], timeout: int = 20) -> dict:
    if not protocol:
        payload = _tool_run(command, timeout=timeout)
        payload['source'] = {'type': 'panel', 'label': PANEL_CONTAINER, 'protocol': None}
        return payload

    container_name = PROTOCOLS[protocol]['container']
    started = time.time()
    try:
        container = dc().containers.get(container_name)
        result = container.exec_run(command, stdout=True, stderr=True)
        raw = result.output.decode('utf-8', errors='replace') if isinstance(result.output, (bytes, bytearray)) else str(result.output or '')
        output = raw.strip()
        lines = output.splitlines()[:120]
        return {
            'ok': int(result.exit_code or 0) == 0,
            'return_code': int(result.exit_code or 0),
            'duration_ms': int((time.time() - started) * 1000),
            'command': f"{container_name}$ " + ' '.join(shlex.quote(x) for x in command),
            'output': '\n'.join(lines),
            'truncated': len(output.splitlines()) > len(lines),
            'source': {'type': 'protocol', 'label': container_name, 'protocol': protocol},
        }
    except Exception as exc:
        return {
            'ok': False,
            'return_code': 125,
            'duration_ms': int((time.time() - started) * 1000),
            'command': f"{container_name}$ " + ' '.join(shlex.quote(x) for x in command),
            'output': str(exc),
            'truncated': False,
            'source': {'type': 'protocol', 'label': container_name, 'protocol': protocol},
        }


@app.post('/api/tools/ping')
async def api_tools_ping(request: Request, user=Depends(api_require_admin)):
    payload = await api_read_payload(request)
    target = _tool_target(payload.get('target', ''))
    protocol = _tool_protocol(payload.get('protocol'))
    count = max(1, min(10, int(payload.get('count') or 4)))
    binary = 'ping' if protocol else _shutil.which('ping')
    if not binary:
        raise HTTPException(status_code=500, detail='ping не установлен в контейнере')
    return await run_in_threadpool(_tool_run_in_protocol, protocol, [binary, '-n', '-c', str(count), '-W', '2', target], timeout=count * 3 + 3)


@app.post('/api/tools/traceroute')
async def api_tools_traceroute(request: Request, user=Depends(api_require_admin)):
    payload = await api_read_payload(request)
    target = _tool_target(payload.get('target', ''))
    protocol = _tool_protocol(payload.get('protocol'))
    max_hops = max(3, min(30, int(payload.get('max_hops') or 20)))
    binary = 'traceroute' if protocol else _shutil.which('traceroute')
    if not binary:
        raise HTTPException(status_code=500, detail='traceroute не установлен в контейнере')
    return await run_in_threadpool(_tool_run_in_protocol, protocol, [binary, '-n', '-w', '2', '-q', '1', '-m', str(max_hops), target], timeout=max_hops * 3)
# === 3WG NETWORK TOOLS API END ===


# === 3WG API KEYS START ===
def api_key_valid(token: str) -> bool:
    return valid_api_key(DB_PATH, token)


init_api_keys(DB_PATH)


def _apikey_session_only(request: Request):
    """Управление ключами — только через cookie-сессию (не по самому ключу)."""
    cookie_token = request.cookies.get(SESSION_COOKIE)
    current = verify_user_session(cookie_token or "")
    if current and current.get('is_admin'):
        return current
    raise HTTPException(status_code=401, detail='Unauthorized')




monitoring_tokens, monitoring_enabled = integration_routes.register(app, sys.modules[__name__])


# === 3WG PROMETHEUS METRICS START ===
def metrics_bool(value) -> int:
    return 1 if value else 0


def metrics_label(value) -> str:
    return str(value or "").replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def metrics_line(name: str, value, labels: dict | None = None) -> str:
    label_text = ""
    if labels:
        label_text = "{" + ",".join(f'{key}="{metrics_label(val)}"' for key, val in labels.items()) + "}"
    return f"{name}{label_text} {value}"


def metrics_authorized(request: Request) -> bool:
    stored_hashes = [item.get("hash", "") for item in monitoring_tokens()]
    if not METRICS_REQUIRE_TOKEN and not METRICS_TOKEN and not stored_hashes:
        return True
    tokens = []
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        tokens.append(auth.split(" ", 1)[1].strip())
    header_token = request.headers.get("x-metrics-token", "")
    if header_token:
        tokens.append(header_token)
    query_token = request.query_params.get("token", "")
    if query_token:
        tokens.append(query_token)
    for token in tokens:
        if METRICS_TOKEN and secrets.compare_digest(token, METRICS_TOKEN):
            return True
        if any(stored_hash and password_verify(token, stored_hash) for stored_hash in stored_hashes):
            return True
    return False


def docker_container_metric(name: str, role: str) -> dict:
    item = {"name": name, "role": role, "exists": 0, "running": 0, "status": "missing"}
    try:
        container = dc().containers.get(name)
        item["exists"] = 1
        item["status"] = getattr(container, "status", "unknown") or "unknown"
        item["running"] = 1 if item["status"] == "running" else 0
    except Exception:
        pass
    return item


def metrics_int(value, default: int = 0) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def prometheus_metrics_payload() -> str:
    now = int(time.time())
    live, live_errors = api_live_maps()
    protocols = {protocol: api_protocol_state(protocol) for protocol in PROTOCOLS}

    with db() as conn:
        clients_total = int(conn.execute("SELECT COUNT(*) AS n FROM clients WHERE COALESCE(deleted_at, 0) = 0").fetchone()["n"])
        clients_enabled = int(conn.execute("SELECT COUNT(*) AS n FROM clients WHERE COALESCE(deleted_at, 0) = 0 AND enabled = 1").fetchone()["n"])
        clients_disabled = int(conn.execute("SELECT COUNT(*) AS n FROM clients WHERE COALESCE(deleted_at, 0) = 0 AND enabled = 0").fetchone()["n"])
        users_total = int(conn.execute("SELECT COUNT(*) AS n FROM panel_users").fetchone()["n"])
        users_enabled = int(conn.execute("SELECT COUNT(*) AS n FROM panel_users WHERE enabled = 1").fetchone()["n"])
        categories_total = int(conn.execute("SELECT COUNT(*) AS n FROM categories").fetchone()["n"])

    lines = [
        "# HELP threewg_panel_build_info 3WG Core build information.",
        "# TYPE threewg_panel_build_info gauge",
        metrics_line("threewg_panel_build_info", 1, {"version": APP_VERSION, "panel_host": PANEL_HOST, "endpoint_host": VPN_ENDPOINT_HOST}),
        "# HELP threewg_panel_scrape_timestamp_seconds Last successful metrics scrape timestamp.",
        "# TYPE threewg_panel_scrape_timestamp_seconds gauge",
        metrics_line("threewg_panel_scrape_timestamp_seconds", now),
        "# HELP threewg_panel_clients_total Active clients in panel database.",
        "# TYPE threewg_panel_clients_total gauge",
        metrics_line("threewg_panel_clients_total", clients_total),
        "# HELP threewg_panel_clients_enabled Enabled clients in panel database.",
        "# TYPE threewg_panel_clients_enabled gauge",
        metrics_line("threewg_panel_clients_enabled", clients_enabled),
        "# HELP threewg_panel_clients_disabled Disabled clients in panel database.",
        "# TYPE threewg_panel_clients_disabled gauge",
        metrics_line("threewg_panel_clients_disabled", clients_disabled),
        "# HELP threewg_panel_users_total Panel users stored in database, excluding env admin.",
        "# TYPE threewg_panel_users_total gauge",
        metrics_line("threewg_panel_users_total", users_total),
        "# HELP threewg_panel_users_enabled Enabled panel users stored in database.",
        "# TYPE threewg_panel_users_enabled gauge",
        metrics_line("threewg_panel_users_enabled", users_enabled),
        "# HELP threewg_panel_categories_total Client categories in panel database.",
        "# TYPE threewg_panel_categories_total gauge",
        metrics_line("threewg_panel_categories_total", categories_total),
        "# HELP threewg_panel_protocol_available Protocol command is reachable inside configured container.",
        "# TYPE threewg_panel_protocol_available gauge",
        "# HELP threewg_panel_protocol_container_running Configured protocol Docker container is running.",
        "# TYPE threewg_panel_protocol_container_running gauge",
        "# HELP threewg_panel_protocol_peers_total Live peers reported by protocol tool.",
        "# TYPE threewg_panel_protocol_peers_total gauge",
        "# HELP threewg_panel_protocol_peers_online Peers with recent handshake inside online window.",
        "# TYPE threewg_panel_protocol_peers_online gauge",
        "# HELP threewg_panel_protocol_rx_bytes Total received bytes reported by protocol tool.",
        "# TYPE threewg_panel_protocol_rx_bytes gauge",
        "# HELP threewg_panel_protocol_tx_bytes Total transmitted bytes reported by protocol tool.",
        "# TYPE threewg_panel_protocol_tx_bytes gauge",
        "# HELP threewg_panel_protocol_listen_port Configured or detected UDP listen port.",
        "# TYPE threewg_panel_protocol_listen_port gauge",
        "# HELP threewg_panel_protocol_error Protocol live collection error flag.",
        "# TYPE threewg_panel_protocol_error gauge",
    ]

    for protocol, p in PROTOCOLS.items():
        state = protocols.get(protocol, {})
        container = docker_container_metric(p["container"], f"protocol:{protocol}")
        rows = list((live.get(protocol) or {}).values())
        online = sum(1 for item in rows if api_recent_handshake(item)[0])
        rx = sum(int(item.get("rx") or 0) for item in rows)
        tx = sum(int(item.get("tx") or 0) for item in rows)
        labels = {
            "protocol": protocol,
            "title": p["title"],
            "interface": p["interface"],
            "container": p["container"],
        }
        lines.extend([
            metrics_line("threewg_panel_protocol_available", metrics_bool(state.get("available")), labels),
            metrics_line("threewg_panel_protocol_container_running", container["running"], {**labels, "status": container["status"]}),
            metrics_line("threewg_panel_protocol_peers_total", len(rows), labels),
            metrics_line("threewg_panel_protocol_peers_online", online, labels),
            metrics_line("threewg_panel_protocol_rx_bytes", rx, labels),
            metrics_line("threewg_panel_protocol_tx_bytes", tx, labels),
            metrics_line("threewg_panel_protocol_listen_port", metrics_int(interface_listen_port(protocol) or p["port"]), labels),
            metrics_line("threewg_panel_protocol_error", metrics_bool(protocol in live_errors), {**labels, "reason": live_errors.get(protocol, "")}),
        ])

    lines.extend([
        "# HELP threewg_panel_docker_container_running Docker container running state for important containers.",
        "# TYPE threewg_panel_docker_container_running gauge",
    ])
    seen_containers = set()
    for role, name in [("panel", PANEL_CONTAINER), *[(f"protocol:{protocol}", p["container"]) for protocol, p in PROTOCOLS.items()]]:
        if name in seen_containers:
            continue
        seen_containers.add(name)
        item = docker_container_metric(name, role)
        lines.append(metrics_line("threewg_panel_docker_container_running", item["running"], {"name": name, "role": role, "status": item["status"]}))

    return "\n".join(lines) + "\n"


@app.get("/metrics")
def prometheus_metrics(request: Request):
    if not monitoring_enabled():
        raise HTTPException(status_code=404, detail="Metrics disabled")
    if not metrics_authorized(request):
        raise HTTPException(status_code=401, detail="Unauthorized")
    return PlainTextResponse(prometheus_metrics_payload(), media_type="text/plain; version=0.0.4; charset=utf-8")
# === 3WG PROMETHEUS METRICS END ===


# Restrict the actual route table, including legacy mutation endpoints.
if IS_EASY:
    app.router.routes[:] = [route for route in app.router.routes if easy_route_allowed(getattr(route, 'path', ''))]



api_dashboard_payload = dashboard_routes.register(app, sys.modules[__name__])

if BROKERED:
    import runtime_broker
    runtime_broker.install(sys.modules[__name__])
