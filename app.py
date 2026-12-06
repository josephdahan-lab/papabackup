#!/usr/bin/env python3
import getpass
import hmac
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import shutil
from datetime import datetime, date, timedelta
from pathlib import Path

from flask import Flask, jsonify, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

app = Flask(__name__)

VERSION = "3.1"


@app.context_processor
def _inject_version():
    return {"version": VERSION, "csrf": session.get("csrf", "")}


CONFIG_DIR = Path.home() / ".config" / "papabackup"
CONFIG_FILE = CONFIG_DIR / "config.json"
LOG_DIR = CONFIG_DIR / "logs"
SIZES_CACHE_FILE = CONFIG_DIR / "sizes_cache.json"

# ---------------------------------------------------------------------------
# Login. Every page and API call needs either a browser login (password,
# scrypt hash in auth.json) or the API token (api-token, for run_job.sh from
# cron). Changes from the page also carry the session's CSRF token. Wrong
# passwords are throttled per address. All these files are owner-only.
#   python3 app.py --set-password    change the password
# ---------------------------------------------------------------------------
AUTH_FILE = CONFIG_DIR / "auth.json"
INITIAL_PASSWORD_FILE = CONFIG_DIR / "initial-password.txt"
API_TOKEN_FILE = CONFIG_DIR / "api-token"
SECRET_KEY_FILE = CONFIG_DIR / "secret.key"
LOGIN_FAILS = {}  # address -> times of recent wrong passwords


def _write_private(path, text):
    tmp = path.with_name(path.name + ".tmp")
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        f.write(text)
    os.replace(tmp, path)


def _private_value(path):
    """The secret kept in path, made on first use."""
    if not path.exists():
        _write_private(path, secrets.token_urlsafe(32) + "\n")
    return path.read_text().strip()


def _password_hash():
    try:
        return json.loads(AUTH_FILE.read_text()).get("hash", "")
    except (OSError, ValueError):
        return ""


def set_password(pw):
    _write_private(AUTH_FILE, json.dumps({"hash": generate_password_hash(pw, method="scrypt"),
                                          "changed": datetime.now().isoformat(timespec="seconds")}))
    INITIAL_PASSWORD_FILE.unlink(missing_ok=True)


def _ensure_password():
    """First start: a random password, left in initial-password.txt until it is changed."""
    if not _password_hash():
        pw = secrets.token_urlsafe(12)
        set_password(pw)
        _write_private(INITIAL_PASSWORD_FILE, pw + "\n")


def _same(a, b):
    return bool(a) and bool(b) and hmac.compare_digest(a.encode(), b.encode())


CONFIG_DIR.mkdir(parents=True, exist_ok=True)
_ensure_password()
API_TOKEN = _private_value(API_TOKEN_FILE)
app.secret_key = _private_value(SECRET_KEY_FILE)
app.config.update(SESSION_COOKIE_NAME="papabackup",  # cookies are shared by every port on the host
                  SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Strict",
                  PERMANENT_SESSION_LIFETIME=timedelta(days=7))


@app.before_request
def _require_login():
    if request.endpoint in ("login", "static"):
        return None
    token = request.headers.get("X-PapaBackup-Token")
    if token is not None:
        return None if _same(token, API_TOKEN) else (jsonify({"error": "wrong API token"}), 401)
    if not session.get("ok"):
        if request.path.startswith("/api/"):
            return jsonify({"error": "login needed"}), 401
        return redirect(url_for("login", next=request.path))
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        sent = request.headers.get("X-CSRF-Token") or request.form.get("csrf", "")
        if not _same(sent, session.get("csrf", "")):
            return jsonify({"error": "The page is out of date. Reload it and try again."}), 400
    return None


@app.after_request
def _security_headers(r):
    r.headers["X-Frame-Options"] = "DENY"
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers["Referrer-Policy"] = "no-referrer"
    return r


@app.route("/login", methods=["GET", "POST"])
def login():
    err = None
    if request.method == "POST":
        ip = request.remote_addr
        recent = [t for t in LOGIN_FAILS.get(ip, []) if time.time() - t < 900]
        if len(recent) >= 5:
            err = "Too many wrong passwords. Wait 15 minutes."
        elif check_password_hash(_password_hash(), request.form.get("password", "")):
            session.clear()
            session.permanent = True
            session["ok"] = True
            session["csrf"] = secrets.token_urlsafe(24)
            LOGIN_FAILS.pop(ip, None)
            nxt = request.args.get("next", "/")
            return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else "/")
        else:
            LOGIN_FAILS[ip] = recent + [time.time()]
            time.sleep(1)
            err = "Wrong password."
    first = INITIAL_PASSWORD_FILE.exists()
    return render_template("login.html", err=err, first=first, path=str(INITIAL_PASSWORD_FILE))


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))

BACKUP_FILE_EXCLUDES = [
    "*.sql",
    "*.sql.gz",
    "*.bak",
    "*.backup",
    "*_backup*",
    "*_original*",
    "*.tar.gz",
    "*.tar",
    "*.zip",
    "thumbs/",
    "thumbnails/",
    "*.tmp",
    "*.log",
]

DEFAULT_CONFIG = {
    "backup_jobs": [
        {
            "id": "immich",
            "name": "Immich",
            "enabled": True,
            "sources": [
                "/home/joseph/immich-app/docker-compose.yml",
                "/home/joseph/immich-app/.env",
                "/mnt/plex/immich/backups/",
                "/mnt/plex/immich/library/",
                "/mnt/plex/immich/upload/",
                "/mnt/plex/immich/profile/",
            ],
            "excludes": [
                "*.bak",
                "*.backup",
                "*_original*",
                "*.tar",
                "*.zip",
                "*.tmp",
                "*.log",
                "thumbs/",
                "thumbnails/",
                "encoded-video/",
            ],
            "destination": "",
            "google_drive_path": "papabackup/immich",
            "use_local": True,
            "use_gdrive": False,
            "schedule": "manual",
            "date_filter": True,
            "date_from": "",
            "date_to": "",
            "stop_container": False,
            "containers": ["immich_server", "immich_machine_learning", "immich_redis", "immich_postgres"],
        },
        {
            "id": "jellyfin",
            "name": "Jellyfin",
            "enabled": True,
            "sources": [
                "/home/joseph/jellyfin/config/",
                "/home/joseph/jellyfin/cache/",
            ],
            "excludes": BACKUP_FILE_EXCLUDES,
            "destination": "",
            "google_drive_path": "papabackup/jellyfin",
            "use_local": True,
            "use_gdrive": False,
            "schedule": "manual",
        },
        {
            "id": "home",
            "name": "Home Directory",
            "enabled": True,
            "sources": [str(Path.home())],
            "excludes": [
                ".cache",
                ".local/share/Trash",
                "node_modules",
                "__pycache__",
                ".npm",
                "snap",
            ] + BACKUP_FILE_EXCLUDES,
            "destination": "",
            "google_drive_path": "papabackup/home",
            "use_local": True,
            "use_gdrive": False,
            "schedule": "manual",
        },
        {
            "id": "media",
            "name": "Media Library",
            "enabled": False,
            "sources": ["/mnt/plex/Videos/"],
            "excludes": BACKUP_FILE_EXCLUDES,
            "destination": "",
            "google_drive_path": "papabackup/media",
            "use_local": True,
            "use_gdrive": False,
            "schedule": "manual",
        },
    ],
    "custom_jobs": [],
    "google_drive": {
        "configured": False,
        "remote_name": "gdrive",
    },
    "settings": {
        "max_log_entries": 500,
        "compression": True,
        "verify_after_backup": True,
    },
}

running_jobs = {}
cached_sizes = {}
sizes_lock = threading.Lock()
sizes_computing = False


def load_config():
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    if CONFIG_FILE.exists():
        with open(CONFIG_FILE) as f:
            return json.load(f)
    save_config(DEFAULT_CONFIG)
    return DEFAULT_CONFIG.copy()


def save_config(config):
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    with open(CONFIG_FILE, "w") as f:
        json.dump(config, f, indent=2)


def load_sizes_cache():
    global cached_sizes
    if SIZES_CACHE_FILE.exists():
        with open(SIZES_CACHE_FILE) as f:
            cached_sizes = json.load(f)


def save_sizes_cache():
    with open(SIZES_CACHE_FILE, "w") as f:
        json.dump(cached_sizes, f, indent=2)


def get_dir_size(path):
    try:
        result = subprocess.run(
            ["du", "-sh", "--exclude=*.sql", "--exclude=*.bak",
             "--exclude=*.backup", "--exclude=*_backup*",
             "--exclude=*_original*", path],
            capture_output=True, text=True, timeout=120
        )
        if result.returncode == 0:
            return result.stdout.split()[0]
    except Exception:
        pass
    return "unknown"


def get_dir_size_with_dates(path, date_from=None, date_to=None):
    """Get size of files within a date range using find."""
    cmd = ["find", path, "-type", "f"]
    if date_from:
        cmd.extend(["-newermt", date_from])
    if date_to:
        cmd.extend(["!", "-newermt", date_to])
    for exc in BACKUP_FILE_EXCLUDES:
        if exc.endswith("/"):
            cmd.extend(["-not", "-path", f"*/{exc}*"])
        elif exc.startswith("*"):
            cmd.extend(["-not", "-name", exc])
    cmd.extend(["-printf", "%s\n"])
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        if result.returncode == 0:
            total = sum(int(line) for line in result.stdout.strip().split("\n") if line.strip())
            return format_size(total)
    except Exception:
        pass
    return "unknown"


def format_size(size_bytes):
    if size_bytes < 1024:
        return f"{size_bytes}B"
    elif size_bytes < 1024 ** 2:
        return f"{size_bytes / 1024:.1f}K"
    elif size_bytes < 1024 ** 3:
        return f"{size_bytes / 1024 ** 2:.1f}M"
    elif size_bytes < 1024 ** 4:
        return f"{size_bytes / 1024 ** 3:.1f}G"
    else:
        return f"{size_bytes / 1024 ** 4:.1f}T"


def count_files_with_dates(path, date_from=None, date_to=None):
    """Count files within a date range."""
    cmd = ["find", path, "-type", "f"]
    if date_from:
        cmd.extend(["-newermt", date_from])
    if date_to:
        cmd.extend(["!", "-newermt", date_to])
    for exc in BACKUP_FILE_EXCLUDES:
        if exc.endswith("/"):
            cmd.extend(["-not", "-path", f"*/{exc}*"])
        elif exc.startswith("*"):
            cmd.extend(["-not", "-name", exc])
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        if result.returncode == 0:
            lines = [l for l in result.stdout.strip().split("\n") if l.strip()]
            return len(lines)
    except Exception:
        pass
    return 0


def compute_all_sizes():
    """Background task to compute sizes for all jobs."""
    global sizes_computing
    sizes_computing = True
    config = load_config()
    all_jobs = config["backup_jobs"] + config.get("custom_jobs", [])

    for job in all_jobs:
        _compute_sizes_for_job(job)

    with sizes_lock:
        save_sizes_cache()

    sizes_computing = False


def _compute_sizes_for_job(job):
    """Compute sizes for a single job and store in cached_sizes."""
    job_id = job["id"]
    per_source = []
    total_bytes = 0
    subdir_exc = get_subdir_excludes(job)

    for src in get_active_sources(job):
        if not os.path.exists(src):
            continue
        if os.path.isfile(src):
            sz = os.path.getsize(src)
            total_bytes += sz
            per_source.append({"path": src, "size": format_size(sz)})
            continue
        try:
            du_cmd = ["du", "-sb"]
            for exc in job.get("excludes", []):
                du_cmd.append(f"--exclude={exc}")
            for exc in subdir_exc:
                du_cmd.append(f"--exclude={exc}")
            du_cmd.append(src)
            result = subprocess.run(
                du_cmd, capture_output=True, text=True, timeout=120
            )
            last_line = result.stdout.strip().split("\n")[-1] if result.stdout.strip() else ""
            if last_line and last_line.split()[0].isdigit():
                sz = int(last_line.split()[0])
                total_bytes += sz
                per_source.append({"path": src, "size": format_size(sz)})
            else:
                per_source.append({"path": src, "size": "unknown"})
        except Exception:
            per_source.append({"path": src, "size": "unknown"})

    with sizes_lock:
        cached_sizes[job_id] = {
            "total": format_size(total_bytes),
            "sources": per_source,
            "computed_at": datetime.now().isoformat(),
        }


def check_rclone():
    try:
        result = subprocess.run(
            ["rclone", "version"], capture_output=True, text=True, timeout=10
        )
        return result.returncode == 0
    except FileNotFoundError:
        return False


def check_rclone_remote(remote_name):
    try:
        result = subprocess.run(
            ["rclone", "listremotes"], capture_output=True, text=True, timeout=10
        )
        return f"{remote_name}:" in result.stdout
    except Exception:
        return False


def append_log(job_id, message):
    log_file = LOG_DIR / f"{job_id}.log"
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with open(log_file, "a") as f:
        f.write(f"[{timestamp}] {message}\n")


def read_log(job_id, lines=100):
    log_file = LOG_DIR / f"{job_id}.log"
    if not log_file.exists():
        return ""
    with open(log_file) as f:
        all_lines = f.readlines()
    return "".join(all_lines[-lines:])


def build_rsync_cmd(job, source, target, date_from=None, date_to=None):
    """Build rsync command with optional date filtering and backup exclusions."""
    cmd = ["rsync", "-avh", "--delete", "--progress"]

    for exc in job.get("excludes", []):
        cmd.extend(["--exclude", exc])
    for exc in get_subdir_excludes(job):
        cmd.extend(["--exclude", exc])

    if date_from or date_to:
        filter_file = LOG_DIR / f"{job['id']}_filelist.txt"
        find_cmd = ["find", source, "-type", "f"]
        if date_from:
            find_cmd.extend(["-newermt", date_from])
        if date_to:
            find_cmd.extend(["!", "-newermt", date_to])
        for exc in job.get("excludes", []):
            if exc.endswith("/"):
                find_cmd.extend(["-not", "-path", f"*/{exc}*"])
            elif exc.startswith("*"):
                find_cmd.extend(["-not", "-name", exc])

        result = subprocess.run(find_cmd, capture_output=True, text=True, timeout=300)
        if result.returncode == 0:
            files = result.stdout.strip().split("\n")
            rel_files = []
            for f in files:
                if f.strip():
                    rel = os.path.relpath(f.strip(), source)
                    rel_files.append(rel)
            with open(filter_file, "w") as fh:
                fh.write("\n".join(rel_files))
            cmd = ["rsync", "-avh", "--progress", f"--files-from={filter_file}"]
            cmd.extend([source, target + "/"])
            return cmd, len(rel_files)

    cmd.extend([source, target + "/"])
    return cmd, None


def get_active_sources(job):
    excluded = set(job.get("excluded_sources", []))
    return [s for s in job.get("sources", []) if s not in excluded]


def get_subdir_excludes(job):
    """Get rsync/rclone exclude patterns for excluded subdirectories."""
    excluded = job.get("excluded_sources", [])
    sources = job.get("sources", [])
    subdir_excludes = []
    for exc_path in excluded:
        if exc_path in sources:
            continue
        for src in sources:
            src_norm = src.rstrip("/") + "/"
            if exc_path.startswith(src_norm):
                rel = os.path.relpath(exc_path, src_norm.rstrip("/"))
                subdir_excludes.append(rel)
                break
    return subdir_excludes


def run_cmd_with_progress(job_id, cmd, source_name, progress_prefix):
    """Run a subprocess and parse progress from its output in real time."""
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, bufsize=1
    )
    last_progress = ""
    for line in proc.stdout:
        line = line.strip()
        if not line:
            continue
        # rclone --stats-one-line format: "Transferred: 1.2 GiB / 3.4 GiB, 35%, 12.3 MiB/s, ETA 2m30s"
        m = re.search(r"Transferred:\s*[\d.]+ \S+ / ([\d.]+ \S+),\s*(\d+)%.*ETA\s*(\S+)", line)
        if m:
            total, pct, eta = m.group(1), m.group(2), m.group(3)
            last_progress = f"{progress_prefix} {source_name}: {pct}% of {total} (ETA {eta})"
            running_jobs[job_id]["progress"] = last_progress
            continue
        # rclone transferred count: "Transferred: 5 / 10, 50%"
        m2 = re.search(r"Transferred:\s*(\d+)\s*/\s*(\d+),\s*(\d+)%", line)
        if m2:
            done, total_f, pct = m2.group(1), m2.group(2), m2.group(3)
            last_progress = f"{progress_prefix} {source_name}: {pct}% ({done}/{total_f} files)"
            running_jobs[job_id]["progress"] = last_progress
            continue
        # rsync progress: "  1,234,567  45%  12.34MB/s  0:01:23"
        m3 = re.search(r"(\d+)%\s+([\d.]+\S+/s)\s+(\S+)", line)
        if m3:
            pct, speed, eta = m3.group(1), m3.group(2), m3.group(3)
            last_progress = f"{progress_prefix} {source_name}: {pct}% ({speed}, ETA {eta})"
            running_jobs[job_id]["progress"] = last_progress
            continue
        # rsync xfr line: "xfr#5, to-chk=10/20"
        m4 = re.search(r"to-chk=(\d+)/(\d+)", line)
        if m4:
            remaining, total_f = int(m4.group(1)), int(m4.group(2))
            done = total_f - remaining
            pct = int(done / total_f * 100) if total_f > 0 else 0
            last_progress = f"{progress_prefix} {source_name}: {pct}% ({done}/{total_f} files)"
            running_jobs[job_id]["progress"] = last_progress
            continue
        append_log(job_id, line)
    proc.wait()
    return proc.returncode


def save_last_backup(job_id, success):
    """Save last backup timestamp to config."""
    config = load_config()
    all_jobs = config["backup_jobs"] + config.get("custom_jobs", [])
    for job in all_jobs:
        if job["id"] == job_id:
            job["last_backup"] = datetime.now().isoformat()
            job["last_backup_ok"] = success
            break
    save_config(config)


def run_backup(job, date_from=None, date_to=None):
    job_id = job["id"]
    running_jobs[job_id] = {
        "status": "running",
        "started": datetime.now().isoformat(),
        "progress": "",
    }

    date_info = ""
    if date_from or date_to:
        date_info = f" (date filter: {date_from or 'any'} to {date_to or 'now'})"
    append_log(job_id, f"=== Backup started for {job['name']}{date_info} ===")

    had_error = False
    stopped_containers = []
    try:
        if job.get("stop_container") and job.get("containers"):
            append_log(job_id, "Stopping containers for safe backup...")
            for container in job["containers"]:
                result = subprocess.run(
                    ["docker", "stop", container],
                    capture_output=True, text=True, timeout=60,
                )
                if result.returncode == 0:
                    stopped_containers.append(container)
                    append_log(job_id, f"Stopped {container}")
                else:
                    append_log(job_id, f"Warning: could not stop {container}: {result.stderr.strip()}")

        if job.get("use_local") and job.get("destination"):
            dest = job["destination"]
            append_log(job_id, f"Backing up to local destination: {dest}")
            os.makedirs(dest, exist_ok=True)

            for source in get_active_sources(job):
                if not os.path.exists(source):
                    append_log(job_id, f"Source not found, skipping: {source}")
                    continue

                source_name = os.path.basename(source.rstrip("/"))
                target = os.path.join(dest, source_name)

                if os.path.isfile(source):
                    shutil.copy2(source, os.path.join(dest, os.path.basename(source)))
                    append_log(job_id, f"Copied file: {source}")
                    continue

                cmd, file_count = build_rsync_cmd(
                    job, source, target, date_from, date_to
                )

                if file_count is not None:
                    append_log(job_id, f"Date-filtered: {file_count} files to sync from {source_name}")
                append_log(job_id, f"rsync: {source} -> {target}")
                running_jobs[job_id]["progress"] = f"Syncing {source_name}..."

                rc = run_cmd_with_progress(job_id, cmd, source_name, "Syncing")
                if rc == 0:
                    append_log(job_id, f"Completed: {source_name}")
                else:
                    append_log(job_id, f"rsync error for {source_name} (exit code {rc})")
                    had_error = True

        if job.get("use_gdrive") and job.get("google_drive_path"):
            config = load_config()
            remote = config["google_drive"]["remote_name"]
            gdrive_path = job["google_drive_path"]

            if not check_rclone_remote(remote):
                append_log(job_id, "Google Drive remote not configured in rclone. Skipping.")
            else:
                for source in get_active_sources(job):
                    if not os.path.exists(source):
                        append_log(job_id, f"Source not found, skipping: {source}")
                        continue

                    source_name = os.path.basename(source.rstrip("/"))
                    remote_dest = f"{remote}:{gdrive_path}/{source_name}"

                    cmd = [
                        "rclone", "sync", source, remote_dest,
                        "--stats", "1s", "--stats-one-line", "-v",
                    ]
                    for exc in job.get("excludes", []):
                        cmd.extend(["--exclude", exc])
                    for exc in get_subdir_excludes(job):
                        cmd.extend(["--exclude", exc])

                    if date_from:
                        cmd.extend(["--max-age", f"{date_from}"])
                    if date_to:
                        cmd.extend(["--min-age", f"{date_to}"])

                    append_log(job_id, f"rclone sync: {source} -> {remote_dest}")
                    running_jobs[job_id]["progress"] = f"Uploading {source_name} to Google Drive..."

                    rc = run_cmd_with_progress(job_id, cmd, source_name, "Uploading")
                    if rc == 0:
                        append_log(job_id, f"Google Drive upload complete: {source_name}")
                    else:
                        append_log(job_id, f"rclone error for {source_name} (exit code {rc})")
                        had_error = True

        append_log(job_id, f"=== Backup completed for {job['name']} ===")
        running_jobs[job_id]["status"] = "completed"

    except Exception as e:
        append_log(job_id, f"ERROR: {str(e)}")
        running_jobs[job_id]["status"] = "failed"
        had_error = True
    finally:
        if stopped_containers:
            append_log(job_id, "Restarting containers...")
            for container in reversed(stopped_containers):
                result = subprocess.run(
                    ["docker", "start", container],
                    capture_output=True, text=True, timeout=60,
                )
                if result.returncode == 0:
                    append_log(job_id, f"Started {container}")
                else:
                    append_log(job_id, f"WARNING: failed to start {container}: {result.stderr.strip()}")

    running_jobs[job_id]["finished"] = datetime.now().isoformat()
    save_last_backup(job_id, not had_error)


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/config", methods=["GET"])
def get_config():
    config = load_config()
    return jsonify(config)


@app.route("/api/config", methods=["POST"])
def update_config():
    config = request.json
    save_config(config)
    return jsonify({"status": "ok"})


@app.route("/api/job/<job_id>", methods=["POST"])
def update_job(job_id):
    config = load_config()
    data = request.json

    all_jobs = config["backup_jobs"] + config.get("custom_jobs", [])
    for job in all_jobs:
        if job["id"] == job_id:
            job.update(data)
            break

    save_config(config)
    return jsonify({"status": "ok"})


@app.route("/api/job/custom", methods=["POST"])
def add_custom_job():
    config = load_config()
    data = request.json
    job_id = data.get("name", "custom").lower().replace(" ", "_")
    job_id = f"custom_{job_id}_{int(time.time())}"

    job = {
        "id": job_id,
        "name": data["name"],
        "enabled": True,
        "sources": data.get("sources", []),
        "excludes": data.get("excludes", []) + BACKUP_FILE_EXCLUDES,
        "destination": data.get("destination", ""),
        "google_drive_path": f"papabackup/{job_id}",
        "use_local": data.get("use_local", True),
        "use_gdrive": data.get("use_gdrive", False),
        "schedule": "manual",
    }

    if "custom_jobs" not in config:
        config["custom_jobs"] = []
    config["custom_jobs"].append(job)
    save_config(config)
    return jsonify({"status": "ok", "job": job})


@app.route("/api/job/<job_id>/delete", methods=["POST"])
def delete_custom_job(job_id):
    config = load_config()
    config["custom_jobs"] = [
        j for j in config.get("custom_jobs", []) if j["id"] != job_id
    ]
    save_config(config)
    return jsonify({"status": "ok"})


@app.route("/api/backup/<job_id>", methods=["POST"])
def start_backup(job_id):
    if job_id in running_jobs and running_jobs[job_id].get("status") == "running":
        return jsonify({"error": "Backup already running"}), 409

    config = load_config()
    all_jobs = config["backup_jobs"] + config.get("custom_jobs", [])
    job = next((j for j in all_jobs if j["id"] == job_id), None)

    if not job:
        return jsonify({"error": "Job not found"}), 404

    data = request.json or {}
    date_from = data.get("date_from", "")
    date_to = data.get("date_to", "")

    thread = threading.Thread(
        target=run_backup, args=(job, date_from or None, date_to or None),
        daemon=True
    )
    thread.start()
    return jsonify({"status": "started"})


@app.route("/api/backup/<job_id>/status", methods=["GET"])
def backup_status(job_id):
    if job_id in running_jobs:
        return jsonify(running_jobs[job_id])
    return jsonify({"status": "idle"})


@app.route("/api/backup/<job_id>/log", methods=["GET"])
def backup_log(job_id):
    return jsonify({"log": read_log(job_id)})


@app.route("/api/sizes", methods=["GET"])
def get_sizes():
    with sizes_lock:
        return jsonify({
            "sizes": cached_sizes,
            "computing": sizes_computing,
        })


@app.route("/api/sizes/refresh", methods=["POST"])
def refresh_sizes():
    global sizes_computing
    if sizes_computing:
        return jsonify({"status": "already_computing"})
    thread = threading.Thread(target=compute_all_sizes, daemon=True)
    thread.start()
    return jsonify({"status": "started"})


def compute_job_sizes(job_id):
    """Compute sizes for a single job."""
    config = load_config()
    all_jobs = config["backup_jobs"] + config.get("custom_jobs", [])
    job = next((j for j in all_jobs if j["id"] == job_id), None)
    if not job:
        return
    _compute_sizes_for_job(job)
    with sizes_lock:
        save_sizes_cache()


@app.route("/api/sizes/refresh/<job_id>", methods=["POST"])
def refresh_job_sizes(job_id):
    thread = threading.Thread(target=compute_job_sizes, args=(job_id,), daemon=True)
    thread.start()
    return jsonify({"status": "started"})


@app.route("/api/sizes/filtered", methods=["POST"])
def get_filtered_size():
    """Get estimated size for a date-filtered backup."""
    data = request.json
    job_id = data.get("job_id")
    date_from = data.get("date_from", "")
    date_to = data.get("date_to", "")

    config = load_config()
    all_jobs = config["backup_jobs"] + config.get("custom_jobs", [])
    job = next((j for j in all_jobs if j["id"] == job_id), None)
    if not job:
        return jsonify({"error": "Job not found"}), 404

    total_bytes = 0
    total_files = 0
    for src in get_active_sources(job):
        if not os.path.exists(src):
            continue
        if os.path.isfile(src):
            total_bytes += os.path.getsize(src)
            total_files += 1
            continue
        cmd = ["find", src, "-type", "f"]
        if date_from:
            cmd.extend(["-newermt", date_from])
        if date_to:
            cmd.extend(["!", "-newermt", date_to])
        for exc in job.get("excludes", []):
            if exc.endswith("/"):
                cmd.extend(["-not", "-path", f"*/{exc}*"])
            elif exc.startswith("*"):
                cmd.extend(["-not", "-name", exc])
        cmd.extend(["-printf", "%s\n"])
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
            if result.returncode == 0:
                lines = [l for l in result.stdout.strip().split("\n") if l.strip()]
                total_files += len(lines)
                total_bytes += sum(int(l) for l in lines)
        except Exception:
            pass

    return jsonify({
        "size": format_size(total_bytes),
        "files": total_files,
        "bytes": total_bytes,
    })


@app.route("/api/files/filtered", methods=["POST"])
def get_filtered_files():
    """Get the exact list of files that would be backed up for a date range."""
    data = request.json
    job_id = data.get("job_id")
    date_from = data.get("date_from", "")
    date_to = data.get("date_to", "")

    config = load_config()
    all_jobs = config["backup_jobs"] + config.get("custom_jobs", [])
    job = next((j for j in all_jobs if j["id"] == job_id), None)
    if not job:
        return jsonify({"error": "Job not found"}), 404

    files = []
    for src in get_active_sources(job):
        if not os.path.exists(src):
            continue
        if os.path.isfile(src):
            mtime = datetime.fromtimestamp(os.path.getmtime(src))
            include = True
            if date_from:
                include = include and mtime >= datetime.fromisoformat(date_from)
            if date_to:
                include = include and mtime <= datetime.fromisoformat(date_to)
            if include:
                sz = os.path.getsize(src)
                files.append({
                    "path": src,
                    "size": sz,
                    "size_fmt": format_size(sz),
                    "mtime": mtime.strftime("%Y-%m-%d %H:%M"),
                })
            continue

        cmd = ["find", src, "-type", "f"]
        if date_from:
            cmd.extend(["-newermt", date_from])
        if date_to:
            cmd.extend(["!", "-newermt", date_to])
        for exc in job.get("excludes", []):
            if exc.endswith("/"):
                cmd.extend(["-not", "-path", f"*/{exc}*"])
            elif exc.startswith("*"):
                cmd.extend(["-not", "-name", exc])
        cmd.extend(["-printf", "%p\\t%s\\t%T@\\n"])
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
            if result.returncode == 0:
                for line in result.stdout.strip().split("\n"):
                    if not line.strip():
                        continue
                    parts = line.split("\t")
                    if len(parts) >= 3:
                        fpath = parts[0]
                        sz = int(parts[1])
                        ts = float(parts[2])
                        files.append({
                            "path": fpath,
                            "size": sz,
                            "size_fmt": format_size(sz),
                            "mtime": datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M"),
                        })
        except Exception:
            pass

    files.sort(key=lambda f: f["path"])
    total_bytes = sum(f["size"] for f in files)
    return jsonify({
        "files": files,
        "total_files": len(files),
        "total_size": format_size(total_bytes),
        "total_bytes": total_bytes,
    })


@app.route("/api/job/<job_id>/subdirs", methods=["GET"])
def get_job_subdirs(job_id):
    """List top-level subdirectories for each source in a job, with sizes."""
    config = load_config()
    all_jobs = config["backup_jobs"] + config.get("custom_jobs", [])
    job = next((j for j in all_jobs if j["id"] == job_id), None)
    if not job:
        return jsonify({"error": "Job not found"}), 404

    result = {}
    for src in job.get("sources", []):
        if not os.path.exists(src) or os.path.isfile(src):
            continue
        original_src = src
        src = src.rstrip("/") + "/"
        entries = []
        try:
            for entry in sorted(os.scandir(src), key=lambda e: e.name):
                if entry.is_symlink():
                    continue
                path = entry.path
                if entry.is_file():
                    entries.append({
                        "path": path,
                        "name": entry.name,
                        "size": format_size(entry.stat().st_size),
                        "is_dir": False,
                    })
                elif entry.is_dir():
                    skip = False
                    for exc in job.get("excludes", []):
                        if exc.rstrip("/") == entry.name:
                            skip = True
                            break
                    if skip:
                        continue
                    try:
                        du_cmd = ["du", "-sb"]
                        for exc in job.get("excludes", []):
                            du_cmd.append(f"--exclude={exc}")
                        du_cmd.append(path)
                        du_result = subprocess.run(
                            du_cmd, capture_output=True, text=True, timeout=30
                        )
                        last_line = du_result.stdout.strip().split("\n")[-1] if du_result.stdout.strip() else ""
                        if last_line and last_line.split()[0].isdigit():
                            sz = last_line.split()[0]
                            entries.append({
                                "path": path,
                                "name": entry.name + "/",
                                "size": format_size(int(sz)),
                                "is_dir": True,
                            })
                        else:
                            entries.append({
                                "path": path,
                                "name": entry.name + "/",
                                "size": "unknown",
                                "is_dir": True,
                            })
                    except subprocess.TimeoutExpired:
                        entries.append({
                            "path": path,
                            "name": entry.name + "/",
                            "size": "calculating...",
                            "is_dir": True,
                        })
        except PermissionError:
            pass
        result[original_src] = entries

    return jsonify({"subdirs": result})


@app.route("/api/gdrive/status", methods=["GET"])
def gdrive_status():
    has_rclone = check_rclone()
    config = load_config()
    remote = config["google_drive"]["remote_name"]
    has_remote = check_rclone_remote(remote) if has_rclone else False
    return jsonify({
        "rclone_installed": has_rclone,
        "remote_configured": has_remote,
        "remote_name": remote,
    })


@app.route("/api/gdrive/setup", methods=["POST"])
def gdrive_setup_info():
    return jsonify({
        "instructions": [
            "1. Install rclone: curl https://rclone.org/install.sh | sudo bash",
            "2. Run: rclone config",
            "3. Choose 'n' for new remote",
            "4. Name it 'gdrive' (or your preferred name)",
            "5. Choose 'Google Drive' as the storage type",
            "6. Follow the authentication prompts",
            "7. Refresh this page to verify the connection",
        ]
    })


@app.route("/api/disks", methods=["GET"])
def list_disks():
    try:
        result = subprocess.run(
            ["lsblk", "-J", "-o", "NAME,SIZE,MOUNTPOINT,FSTYPE,TYPE"],
            capture_output=True, text=True, timeout=10,
        )
        if result.returncode == 0:
            data = json.loads(result.stdout)
            return jsonify(data)
    except Exception:
        pass

    try:
        result = subprocess.run(
            ["df", "-h", "--output=source,size,used,avail,pcent,target"],
            capture_output=True, text=True, timeout=10,
        )
        return jsonify({"raw": result.stdout})
    except Exception:
        return jsonify({"error": "Could not list disks"})


# ---------------------------------------------------------------------------
# Backup drives: external USB drives filled by drive_backup.py (recognised by their NTFS label)
# ---------------------------------------------------------------------------
import glob as _glob
import drive_backup

DRIVE_LOG_DIRS = [drive_backup.LOGDIR, "/home/joseph/backup/logs"]   # second one: runs started before the move
DRIVE_STATE_FILE = CONFIG_DIR / "drives_state.json"                   # last seen capacity of each drive
NAS_SIZES_FILE = CONFIG_DIR / "nas_sizes.json"
nas_sizes = {}
nas_sizes_lock = threading.Lock()


def _drive_sources():
    out = {}
    for d in drive_backup.DRIVES.values():
        for src, name in d["folders"]:
            out[src] = name
    return out


def _source_bytes(src):
    if src == "IMMICH":
        return sum(os.path.getsize(p) if os.path.isfile(p) else int(subprocess.run(
            ["du", "-sb", p], capture_output=True, text=True).stdout.split()[0])
            for p in drive_backup.immich_sources())
    r = subprocess.run(["sudo", "-n", "du", "-sb", os.path.join(drive_backup.NAS, src)], capture_output=True, text=True)
    return int(r.stdout.split()[0]) if r.stdout.strip() else None


def compute_nas_sizes(force=False):
    """du of every folder the drives back up; slow on big folders, so cached and refreshed every 12 h."""
    global nas_sizes
    try:
        nas_sizes = json.loads(NAS_SIZES_FILE.read_text())
    except Exception:
        nas_sizes = {}
    if not force and nas_sizes and time.time() - nas_sizes.get("_at", 0) < 12 * 3600:
        return
    fresh = {}
    for src in _drive_sources():
        try:
            fresh[src] = _source_bytes(src)
        except Exception:
            fresh[src] = nas_sizes.get(src)
    fresh["_at"] = time.time()
    with nas_sizes_lock:
        nas_sizes = fresh
        NAS_SIZES_FILE.write_text(json.dumps(nas_sizes))


def _nas_sizes_loop():
    while True:
        compute_nas_sizes()
        time.sleep(3600)


FOLDER_LINE = re.compile(r"^(\S+)\s+(ok|FAILED[^\n]*?) in (\d+) min: (\d+|\?) files copied \(([^)]*)\), (\d+|\?) removed, (.+) in total$")


def _parse_drive_log(path):
    info = {"log": path, "folders": {}, "ok": None, "finished": None, "health": "", "checked": ""}
    try:
        lines = open(path, encoding="utf-8", errors="replace").read().splitlines()
    except OSError:
        return None
    for ln in lines:
        m = re.match(r'^Backup to "(\w+)".*started (\S+)', ln)
        if m:
            info["label"] = m.group(1)
            info["started"] = datetime.strptime(m.group(2), "%Y-%m-%d_%H%M").astimezone().isoformat()
            info["dry_run"] = "DRY RUN" in ln
        elif ln.startswith("Drive health:"):
            info["health"] = ln.split(":", 1)[1].strip()
        elif ln.startswith("Checked "):
            info["checked"] = ln
        elif ln.startswith("Free on drive:"):
            info["free_line"] = ln
        elif ln.startswith("RESULT:"):
            info["ok"] = ln.split(":", 1)[1].strip() == "OK"
            info["finished"] = datetime.fromtimestamp(os.path.getmtime(path)).astimezone().isoformat()
        else:
            m = FOLDER_LINE.match(ln)
            if m:
                info["folders"][m.group(1)] = {"ok": m.group(2) == "ok", "minutes": int(m.group(3)),
                                               "copied_files": m.group(4), "copied": m.group(5),
                                               "removed": m.group(6), "total": m.group(7)}
    return info if "label" in info else None


def _drive_logs(label):
    logs = []
    for d in DRIVE_LOG_DIRS:
        logs += _glob.glob(os.path.join(d, f"*-{label}.log"))
    parsed = [p for p in (_parse_drive_log(x) for x in logs) if p and not p.get("dry_run")]
    return sorted(parsed, key=lambda p: p["started"], reverse=True)


def _running_labels():
    r = subprocess.run(["pgrep", "-af", "backup.py"], capture_output=True, text=True)
    out = set()
    for ln in r.stdout.splitlines():
        parts = ln.split()
        if any(p.endswith("backup.py") for p in parts) and "pgrep" not in ln:
            for label in drive_backup.DRIVES:
                if label in parts:
                    out.add(label)
    return out


def _setup_note(label):
    # The WD drive becomes "Home" after a full format plus a surface self-test (drive-check/wd_fullformat.sh)
    if label == "Home" and subprocess.run(["pgrep", "-f", "wd_fullformat.sh"], capture_output=True).returncode == 0:
        try:
            lines = open("/home/joseph/drive-check/wd-setup.log", errors="replace").read().replace("\r", "\n").splitlines()
        except Exception:
            lines = []
        pct = [re.findall(r"(\d+)%", l) for l in lines if "Initializing device with zeroes" in l or "%" in l and "remaining" not in l]
        if any("Starting SMART extended self-test" in l for l in lines[-20:]):
            try:
                st = open("/home/joseph/drive-check/wd-selftest.log").read().strip().splitlines()[-1]
                m = re.search(r"(\d+)% of test remaining", st)
            except Exception:
                m = None
            return "Setting up (step 2 of 2): surface test after the full format" + (f", {100 - int(m.group(1))}% done." if m else ".") + \
                " If it passes, the first Home backup starts by itself."
        nums = [int(x) for l in pct for x in l]
        done = nums[-1] if nums else 0
        return f"Setting up (step 1 of 2): full format, writing zeros over the whole drive ({done}% done). A surface test follows."
    if label == "Home" and os.path.exists("/home/joseph/drive-check/wd-setup.log"):
        last = [l for l in open("/home/joseph/drive-check/wd-setup.log").read().splitlines() if "NOT USABLE" in l or "PASSED" in l][-1:]
        if last and "NOT USABLE" in last[0]:
            return "Drive failed its check: " + last[0].split("NOT USABLE: ", 1)[1]
    return "Not set up yet: plug the drive in and format it with the label “%s”." % label


SMART_CACHE = {}          # label -> (time, result)


def _smart(label):
    """Bad-sector counts of a plugged-in drive (only drives whose USB box passes SMART through). Cached 30 min.
    Warns when any sector is unreadable, or when the count of swapped-out sectors grows past what it was first seen at."""
    now = time.time()
    if label in SMART_CACHE and now - SMART_CACHE[label][0] < 1800:
        return SMART_CACHE[label][1]
    res = None
    try:
        dev = re.sub(r"\d+$", "", os.path.realpath(f"/dev/disk/by-label/{label}"))
        out = subprocess.run(["sudo", "-n", "smartctl", "-H", "-A", "-d", "sat", dev], capture_output=True, text=True, timeout=30).stdout
        raw = lambda a: next((int(l.split()[-1]) for l in out.splitlines() if len(l.split()) > 2 and l.split()[1] == a), None)
        realloc, pending, unc = raw("Reallocated_Sector_Ct"), raw("Current_Pending_Sector"), raw("Offline_Uncorrectable")
        if realloc is not None:
            base_file = Path(os.path.expanduser("~/.config/papabackup/smart_baseline.json"))
            try:
                base = json.loads(base_file.read_text())
            except Exception:
                base = {}
            if label not in base:
                base[label] = realloc
                base_file.write_text(json.dumps(base))
            problems = []
            if pending:
                problems.append(f"{pending} unreadable sector{'s' if pending > 1 else ''}")
            if unc:
                problems.append(f"{unc} uncorrectable sector{'s' if unc > 1 else ''}")
            if realloc > base[label]:
                problems.append(f"swapped-out sectors grew from {base[label]} to {realloc}")
            if "test result: PASSED" not in out:
                problems.append("overall health is not PASSED")
            res = {"ok": not problems, "realloc": realloc, "pending": pending, "unc": unc,
                   "text": ("Watch out: " + ", ".join(problems) + ". Don't rely on this drive alone; replace it soon.") if problems
                   else f"Surface OK: no unreadable sectors, {realloc} swapped out"}
    except Exception:
        res = None
    SMART_CACHE[label] = (now, res)
    return res


@app.route("/api/drives", methods=["GET"])
def drives_status():
    try:
        state = json.loads(DRIVE_STATE_FILE.read_text())
    except Exception:
        state = {}
    running = _running_labels()
    with nas_sizes_lock:
        sizes = dict(nas_sizes)
    out = []
    for label, d in drive_backup.DRIVES.items():
        dev = f"/dev/disk/by-label/{label}"
        connected = os.path.exists(dev)
        mnt = None
        if connected:
            r = subprocess.run(["findmnt", "-n", "-o", "TARGET", os.path.realpath(dev)], capture_output=True, text=True)
            mnt = (r.stdout.split() or [None])[0]
        if mnt:
            st = os.statvfs(mnt)
            state[label] = {"total": st.f_blocks * st.f_frsize, "free": st.f_bavail * st.f_frsize,
                            "seen": datetime.now().astimezone().isoformat()}
        logs = _drive_logs(label)
        done = [x for x in logs if x["finished"]]
        last = done[0] if done else None
        current = logs[0] if logs and not logs[0]["finished"] and label in running else None
        folders = []
        for src, name in d["folders"]:
            f = {"source": src, "name": name, "bytes": sizes.get(src),
                 "also_on": [l for l, o in drive_backup.DRIVES.items() if l != label and src in dict(o["folders"])]}
            if last and name in last["folders"]:
                f["last"] = last["folders"][name]
            if current:
                f["state"] = "done" if name in current["folders"] else "pending"
            folders.append(f)
        if current:
            nxt = next((f for f in folders if f["state"] == "pending"), None)
            if nxt:
                nxt["state"] = "copying"
        total_src = sum(f["bytes"] or 0 for f in folders)
        cap = state.get(label)
        item = {"label": label, "name": d["name"], "size": d["size"], "where": d["where"], "folders": folders,
                "connected": connected, "mount": mnt, "running": label in running,
                "capacity": cap, "source_bytes": total_src,
                "last": last and {k: last[k] for k in ("started", "finished", "ok", "health", "checked")},
                "history": [{"started": x["started"], "finished": x["finished"], "ok": x["ok"]} for x in done[:10]],
                "current": current and {"started": current["started"], "log": current["log"]},
                "note": None if (last or mnt) else _setup_note(label),
                "smart": _smart(label) if mnt else None}
        if current and cap:
            item["current"]["used"] = cap["total"] - cap["free"]
        out.append(item)
    try:
        DRIVE_STATE_FILE.write_text(json.dumps(state))
    except Exception:
        pass
    system = None
    try:
        ln = open(os.path.join(drive_backup.NAS, "Backup", "precision-last-run.txt")).read().strip()
        when_, rest = ln.split(" ", 1)
        system = {"at": when_, "ok": rest.startswith("OK"), "text": rest}
    except Exception:
        pass
    return jsonify({"drives": out, "system": system, "sizes_at": sizes.get("_at"), "now": datetime.now().isoformat()})


@app.route("/api/drives/<label>/backup", methods=["POST"])
def drive_backup_start(label):
    if label not in drive_backup.DRIVES:
        return jsonify({"error": "unknown drive"}), 404
    if not os.path.exists(f"/dev/disk/by-label/{label}"):
        return jsonify({"error": f"The {label} drive is not plugged in"}), 400
    if label in _running_labels():
        return jsonify({"error": "A backup to this drive is already running"}), 409
    os.makedirs(drive_backup.LOGDIR, exist_ok=True)
    out = open(os.path.join(drive_backup.LOGDIR, f"run-{label}.out"), "w")
    subprocess.Popen([os.sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "drive_backup.py"), label],
                     stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
    return jsonify({"status": "started"})


@app.route("/api/drives/<label>/eject", methods=["POST"])
def drive_eject(label):
    """Safely remove a backup drive: refuse while a backup writes to it, flush, unmount, then power it off."""
    if label not in drive_backup.DRIVES:
        return jsonify({"error": "unknown drive"}), 404
    dev_link = f"/dev/disk/by-label/{label}"
    if not os.path.exists(dev_link):
        return jsonify({"ok": True, "message": f"The {label} drive is already unplugged."})
    if label in _running_labels():
        return jsonify({"error": "A backup to this drive is running. Wait for it to finish before unplugging."}), 409
    part = os.path.realpath(dev_link)                                   # e.g. /dev/sdb1
    disk = "/dev/" + os.path.basename(os.path.dirname(os.path.realpath(f"/sys/class/block/{os.path.basename(part)}")))
    mnts = subprocess.run(["findmnt", "-n", "-o", "TARGET", "-S", part], capture_output=True, text=True).stdout.split()
    subprocess.run(["sync"])
    for m in mnts:
        r = subprocess.run(["sudo", "-n", "umount", m], capture_output=True, text=True)
        if r.returncode:
            users = subprocess.run(["sudo", "-n", "fuser", "-vm", m], capture_output=True, text=True).stderr
            progs = sorted({l.split()[-1] for l in users.splitlines()[1:] if l.split() and "kernel" not in l})
            return jsonify({"error": f"The drive is still in use{' by: ' + ', '.join(progs) if progs else ''}. "
                                     "Close what is using it and try again. Nothing was changed."}), 409
    r = subprocess.run(["sudo", "-n", "udisksctl", "power-off", "-b", disk], capture_output=True, text=True)
    if r.returncode:
        return jsonify({"ok": True, "message": f"Unmounted - safe to unplug now (the drive could not be spun down: "
                                               f"{r.stderr.strip()[:120]})."})
    return jsonify({"ok": True, "message": f"The {label} drive is safe to unplug."})


@app.route("/api/drives/<label>/log", methods=["GET"])
def drive_log(label):
    # Same check as backup/eject: the label also goes into a glob, so "*" would match every drive's logs
    if label not in drive_backup.DRIVES:
        return jsonify({"error": "unknown drive"}), 404
    logs = _drive_logs(label)
    if not logs:
        return jsonify({"log": "No backups to this drive yet."})
    return jsonify({"log": open(logs[0]["log"], encoding="utf-8", errors="replace").read()})


# ---------------------------------------------------------------------------
# Recovery page: RECOVERY.md plus the rebuild facts the nightly system backup collects
# ---------------------------------------------------------------------------
RECOVERY_MD = Path(__file__).with_name("RECOVERY.md")
SYSTEM_INFO_DIR = Path(drive_backup.NAS) / "Backup" / "precision-shared" / "info"
SYSTEM_INFO_FILES = {   # file -> (title, what it is for)
    "apt-manual-packages.txt": ("Installed packages", "Everything installed on purpose with apt. Reinstall with the command below."),
    "apt-sources.txt": ("Package sources", "Extra apt repositories (Docker, Jellyfin, Tailscale, NodeSource, GitHub CLI, Claude)."),
    "services.txt": ("Enabled services", "Every systemd service and timer that starts on boot."),
    "docker.txt": ("Docker containers", "Containers, images, their compose folders and data mounts."),
    "crontab-joseph.txt": ("Scheduled jobs (joseph)", "Restore with: crontab crontab-joseph.txt"),
    "crontab-root.txt": ("Scheduled jobs (root)", "Restore with: sudo crontab crontab-root.txt"),
    "disks.txt": ("Disks and ZFS", "Disk layout, ZFS pool, datasets and their settings."),
    "network.txt": ("Network", "IP addresses and Tailscale devices."),
    "git-repos.txt": ("App repositories", "GitHub repos of the apps and their uncommitted changes."),
    "dpkg-selections.txt": ("All packages (full list)", "Every installed package, including dependencies."),
    "pip-user-packages.txt": ("Python packages (user)", "pip packages installed for joseph."),
    "snap-list.txt": ("Snaps", "Installed snap packages."),
}


def _nested_fences(md):
    """python-markdown only understands ``` blocks at the left margin; turn the ones inside list items into
    indented code blocks (8 spaces = list content + code) so they render as code within their step."""
    out, lines, i = [], md.split("\n"), 0
    while i < len(lines):
        m = re.match(r"^( +)```", lines[i])
        if not m:
            out.append(lines[i]); i += 1; continue
        ind = len(m.group(1)); i += 1
        block = []
        while i < len(lines) and not re.match(r"^ *```\s*$", lines[i]):
            block.append(lines[i][ind:] if lines[i][:ind].strip() == "" else lines[i].lstrip()); i += 1
        i += 1
        pad = " " * (((ind + 3) // 4) * 4 + 4)      # list content indent (multiple of 4) + 4 for code
        out += [""] + [pad + b for b in block] + [""]
    return "\n".join(out)


@app.route("/recovery")
def recovery_page():
    import markdown
    html = markdown.markdown(_nested_fences(RECOVERY_MD.read_text()), extensions=["tables", "fenced_code", "toc", "sane_lists"])
    sections = []
    for fname, (title, desc) in SYSTEM_INFO_FILES.items():
        p = SYSTEM_INFO_DIR / fname
        try:
            text = p.read_text(errors="replace")
        except OSError:
            continue
        if not text.strip():
            continue
        sections.append({"file": fname, "id": fname.rsplit(".", 1)[0], "title": title, "desc": desc, "text": text,
                         "lines": len(text.strip().splitlines()),
                         "pkgs": text.split() if fname == "apt-manual-packages.txt" else None})
    last = None
    try:
        last = (Path(drive_backup.NAS) / "Backup" / "precision-last-run.txt").read_text().strip()
    except OSError:
        pass
    return render_template("recovery.html", guide=html, sections=sections, last=last)


SERVERS_STATUS = Path("/nas/Backup/servers/status.json")
SERVERS_MD = Path(__file__).parent / "SERVERS-RECOVERY.md"


def _servers_status():
    try:
        st = json.loads(SERVERS_STATUS.read_text())
    except Exception:
        st = {}
    import servers_backup
    r = subprocess.run(["pgrep", "-af", "python3 .*servers_backup.py"], capture_output=True, text=True).stdout
    busy = set()
    for l in r.splitlines():
        if "sudo" in l.split()[1:2]:
            continue
        args = [a for a in l.split("servers_backup.py", 1)[1].split() if not a.startswith("-")]
        busy |= set(args or servers_backup.SERVERS)
    out = []
    for name, s in servers_backup.SERVERS.items():
        x = dict(st.get(name, {}))
        x.update(name=name, desc=s["desc"], paths=s["paths"],
                 running=name in busy and bool(x.get("running_since")))
        if name == "didierhp":
            x["pictures"] = _didier_pictures()
        out.append(x)
    return out


DIDIER_PICS_STATUS = Path("/nas/Didier/pictures-sync.json")


def _didier_pictures():
    """Progress of the night-only copy of Didier's pictures (didier_pictures_sync.sh, 02:00-05:00 Paris)."""
    from zoneinfo import ZoneInfo
    try:
        st = json.loads(DIDIER_PICS_STATUS.read_text())
    except Exception:
        return None
    st["running"] = subprocess.run(["systemctl", "is-active", "--quiet", "didier-pictures.service"]).returncode == 0
    paris = ZoneInfo("Europe/Paris")
    now = datetime.now(paris)
    nxt = now.replace(hour=2, minute=0, second=0, microsecond=0)
    if nxt <= now:
        from datetime import timedelta
        nxt += timedelta(days=1)
    st["next"] = nxt.isoformat()
    st["dest"] = "/nas/Didier/pictures/"
    return st


@app.route("/api/servers", methods=["GET"])
def servers_status():
    return jsonify({"servers": _servers_status()})


@app.route("/api/servers/<name>/backup", methods=["POST"])
def servers_backup_now(name):
    import servers_backup
    if name not in servers_backup.SERVERS:
        return jsonify({"error": "unknown server"}), 404
    subprocess.Popen(["sudo", "-n", "setsid", "python3", str(Path(__file__).parent / "servers_backup.py"), name],
                     stdout=open("/home/joseph/.config/papabackup/logs/servers-manual.log", "a"), stderr=subprocess.STDOUT,
                     stdin=subprocess.DEVNULL, start_new_session=True)
    return jsonify({"status": "started"})


@app.route("/recovery/servers")
def recovery_servers_page():
    import markdown
    html = markdown.markdown(_nested_fences(SERVERS_MD.read_text()), extensions=["tables", "fenced_code", "toc", "sane_lists"])
    return render_template("recovery.html", guide=html, sections=[], last=None, servers=_servers_status(),
                           page_title="Rebuilding the other servers", md_name="SERVERS-RECOVERY.md")


@app.route("/recovery/file/<name>")
def recovery_file(name):
    if name not in SYSTEM_INFO_FILES and name not in ("RECOVERY.md", "SERVERS-RECOVERY.md"):
        return "not found", 404
    p = RECOVERY_MD if name == "RECOVERY.md" else SERVERS_MD if name == "SERVERS-RECOVERY.md" else SYSTEM_INFO_DIR / name
    return app.response_class(p.read_text(errors="replace"), mimetype="text/plain; charset=utf-8",
                              headers={"Content-Disposition": f'inline; filename="{name}"'})


@app.route("/api/drives/sizes/refresh", methods=["POST"])
def drive_sizes_refresh():
    threading.Thread(target=compute_nas_sizes, kwargs={"force": True}, daemon=True).start()
    return jsonify({"status": "started"})


if __name__ == "__main__":
    if "--set-password" in sys.argv[1:]:
        pw = getpass.getpass("New PapaBackup password (at least 10 characters): ")
        if len(pw) < 10 or pw != getpass.getpass("Again: "):
            sys.exit("Not changed: too short, or the two entries differ.")
        set_password(pw)
        print("Password changed.")
        sys.exit(0)
    load_config()
    load_sizes_cache()
    threading.Thread(target=_nas_sizes_loop, daemon=True).start()
    # Compute sizes in background on startup
    threading.Thread(target=compute_all_sizes, daemon=True).start()
    app.run(host="0.0.0.0", port=9999, debug=False)
