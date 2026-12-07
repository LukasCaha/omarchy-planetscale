#!/usr/bin/env python3
"""Print one JSON line describing a PlanetScale database for the bar plugin."""

import errno
import http.client
import json
import math
import os
import re
import secrets
import ssl
import stat
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

API = "https://api.planetscale.com/v1"
TOKEN_PATH = Path.home() / ".config" / "planetscale" / "bar-token"
SQL_LIMIT = 80
DEPLOY_LIMIT = 5
TOKEN_LIMIT = 400
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_URL_LENGTH = 2048
MAX_DISPLAY_TEXT = 120
ALLOWED_WEB_HOST = "app.planetscale.com"
REQUEST_TIMEOUT_SEC = 20.0
COLLECT_DEADLINE_SEC = 40.0
STALE_TEMP_MAX_AGE_SEC = 60.0
SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
BIDI_AND_CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")

POSTGRES_METRICS = [
    "planetscale_pods_cpu_util_percentages",
    "planetscale_pods_mem_util_percentages",
    "planetscale_volume_usage_percentage",
    "planetscale_postgres_connection_state",
    "planetscale_edge_postgres_active_connections",
    "planetscale_edge_active_connections",
    "planetscale_postgres_replica_lag_seconds",
    "planetscale_replica_lag_seconds",
    "connections",
]
VITESS_TABLET_METRICS = [
    "primary_cpu_usage",
    "primary_memory_usage",
    "replication_lag",
]
CPU_METRICS = ("planetscale_pods_cpu_util_percentages", "primary_cpu_usage")
MEMORY_METRICS = ("planetscale_pods_mem_util_percentages", "primary_memory_usage")
LAG_METRICS = (
    "planetscale_postgres_replica_lag_seconds",
    "planetscale_replica_lag_seconds",
    "replication_lag",
)
DISK_PERCENT_METRICS = ("planetscale_volume_usage_percentage",)

IN_PROGRESS = {
    "queued",
    "submitting",
    "in_progress",
    "pending_cutover",
    "in_progress_vschema",
    "in_progress_cancel",
    "in_progress_cutover",
    "in_progress_revert",
    "in_progress_revert_vschema",
    "complete_pending_revert",
}
DEPLOY_ERRORS = {"error", "complete_error", "complete_revert_error"}
WARN_STATES = {
    "sleeping",
    "awakening",
    "importing",
    "pending",
    "import_ready",
    "sleep_in_progress",
}


class ConfigError(Exception):
    pass


class ApiError(Exception):
    def __init__(self, status, body, path):
        super().__init__(f"HTTP {status} for {path}")
        self.status = status
        self.body = body
        self.path = path


def emit(payload):
    json.dump(payload, sys.stdout, ensure_ascii=False, allow_nan=False)
    sys.stdout.write("\n")


def _as_dict(value):
    return value if isinstance(value, dict) else {}


def _as_list(value):
    return value if isinstance(value, list) else []


def _finite_float(value):
    if isinstance(value, bool) or value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _non_negative_int(value):
    number = _finite_float(value)
    if number is None or number < 0:
        return 0
    return int(number)


def _positive_interval(payload):
    interval = _finite_float(_as_dict(payload).get("interval"))
    if interval is None or interval <= 0:
        return 60.0
    return interval


def _sanitize_text(text, limit=MAX_DISPLAY_TEXT):
    cleaned = BIDI_AND_CTRL_RE.sub(" ", str(text or ""))
    compact = " ".join(cleaned.split())
    if not compact:
        return ""
    if len(compact) <= limit:
        return compact
    return compact[: limit - 1] + "…"


def _is_valid_slug(value):
    text = str(value or "").strip()
    if not text or text in (".", ".."):
        return False
    return bool(SLUG_RE.fullmatch(text))


def _validate_slug(value, label):
    text = str(value or "").strip()
    if not _is_valid_slug(text):
        raise ConfigError(f"Invalid {label}.")
    return text


def safe_planetscale_url(url):
    text = str(url or "")
    if not text or len(text) > MAX_URL_LENGTH:
        return ""
    if BIDI_AND_CTRL_RE.search(text):
        return ""
    if any(ch.isspace() or ch in "'\"`;\\" for ch in text):
        return ""
    try:
        parts = urllib.parse.urlsplit(text)
        port = parts.port
    except ValueError:
        return ""
    if parts.scheme != "https":
        return ""
    if parts.username is not None or parts.password is not None:
        return ""
    if (parts.hostname or "").lower() != ALLOWED_WEB_HOST:
        return ""
    if port not in (None, 443):
        return ""
    if parts.path and not parts.path.startswith("/"):
        return ""
    return text


def _validate_token_line(line, error_message):
    if not line or len(line) > TOKEN_LIMIT:
        raise ConfigError(error_message)
    if any(ord(ch) < 0x21 or ord(ch) > 0x7E for ch in line):
        raise ConfigError(error_message)
    token_id, separator, secret = line.partition(":")
    if not separator or not token_id or not secret:
        raise ConfigError(error_message)
    return line


def error_payload(message, name, needs_token=False, error_kind="error"):
    kind = "token" if needs_token else error_kind
    tone = "token" if kind == "token" else ("offline" if kind == "network" else "bad")
    return {
        "name": name or "PlanetScale",
        "tone": tone,
        "errorKind": kind,
        "tooltip": message,
        "url": "",
        "error": message,
        "state": "",
        "flags": "",
        "schemaRecommendations": None,
        "branch": "",
        "deployLines": [],
        "metrics": [],
        "querySummary": "",
        "queryDetail": "",
        "insightRows": [],
        "numbers": [],
        "charts": [],
        "needsToken": bool(needs_token),
    }


def _legacy_temp_name(path):
    return path.name + ".tmp"


def _resolve_token_path(raw=None):
    if raw is None:
        raw = os.environ.get("PS_PLUGIN_TOKEN_FILE", "")
    text = str(raw or "").strip()
    if not text:
        return TOKEN_PATH
    expanded = os.path.expanduser(text)
    normalized = os.path.abspath(expanded)
    base = os.path.basename(normalized)
    if not base or base in (".", ".."):
        raise ConfigError(f"Invalid token file path: {text}")
    return Path(normalized)


def _open_subpath_nofollow(base_dir, parts, create=False):
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW
    try:
        cur_fd = os.open(base_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ConfigError(f"Cannot access {base_dir}: {exc.strerror or exc}") from None
    traversed = Path(base_dir)
    for index, (part, mode) in enumerate(parts):
        traversed = traversed / part
        is_last = index == len(parts) - 1
        try:
            next_fd = os.open(part, flags, dir_fd=cur_fd)
        except FileNotFoundError:
            if not create:
                os.close(cur_fd)
                return None
            try:
                os.mkdir(part, mode, dir_fd=cur_fd)
                next_fd = os.open(part, flags, dir_fd=cur_fd)
            except FileExistsError:
                try:
                    next_fd = os.open(part, flags, dir_fd=cur_fd)
                except OSError as exc:
                    os.close(cur_fd)
                    if exc.errno == errno.ELOOP:
                        raise ConfigError(f"{traversed} must not be a symlink.") from None
                    raise ConfigError(f"Cannot access {traversed}: {exc.strerror or exc}") from None
            except OSError as exc:
                os.close(cur_fd)
                raise ConfigError(f"Cannot create {traversed}: {exc.strerror or exc}") from None
        except OSError as exc:
            os.close(cur_fd)
            if exc.errno == errno.ELOOP:
                raise ConfigError(f"{traversed} must not be a symlink.") from None
            raise ConfigError(f"Cannot access {traversed}: {exc.strerror or exc}") from None
        os.close(cur_fd)
        cur_fd = next_fd
        try:
            st = os.fstat(cur_fd)
            if st.st_uid != os.getuid():
                os.close(cur_fd)
                raise ConfigError(f"{traversed} is not owned by the current user.")
            if is_last and (stat.S_IMODE(st.st_mode) & 0o077):
                os.fchmod(cur_fd, 0o700)
        except ConfigError:
            raise
        except OSError as exc:
            os.close(cur_fd)
            raise ConfigError(
                f"Cannot restrict permissions on {traversed}: {exc.strerror or exc}"
            ) from None
    return cur_fd


def _open_token_dir(path, create=False):
    raw_name = path.name
    if not raw_name or raw_name in (".", ".."):
        raise ConfigError(f"Invalid token file path: {path}")
    parent = Path(os.path.abspath(os.path.expanduser(str(path.parent))))
    default_parent = Path(os.path.abspath(os.path.expanduser(str(TOKEN_PATH.parent))))
    is_default = parent == default_parent
    home_default = Path(os.path.abspath(str(Path.home() / ".config" / "planetscale")))
    if is_default and parent == home_default:
        return _open_subpath_nofollow(
            Path(os.path.abspath(str(Path.home()))),
            [(".config", 0o755), ("planetscale", 0o700)],
            create=create,
        )
    if create:
        try:
            parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        except OSError as exc:
            raise ConfigError(f"Cannot create {parent}: {exc.strerror or exc}") from None
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW
    try:
        dir_fd = os.open(parent, flags)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ConfigError(f"{parent} must not be a symlink.") from None
        raise ConfigError(f"Cannot access {parent}: {exc.strerror or exc}") from None
    try:
        if is_default:
            dir_stat = os.fstat(dir_fd)
            if dir_stat.st_uid != os.getuid():
                raise ConfigError(f"{parent} is not owned by the current user.")
            if stat.S_IMODE(dir_stat.st_mode) & 0o077:
                os.fchmod(dir_fd, 0o700)
    except ConfigError:
        os.close(dir_fd)
        raise
    except OSError as exc:
        os.close(dir_fd)
        raise ConfigError(
            f"Cannot restrict permissions on {parent}: {exc.strerror or exc}"
        ) from None
    return dir_fd


def _cleanup_stale_temps(dir_fd, path, max_age=STALE_TEMP_MAX_AGE_SEC, now=None):
    pattern = re.compile(r"^\." + re.escape(path.name) + r"\.[0-9a-f]{16}$")
    current_time = time.time() if now is None else now
    try:
        entries = os.listdir(dir_fd)
    except OSError:
        return
    open_flags = (
        os.O_RDONLY
        | os.O_NOFOLLOW
        | os.O_NONBLOCK
        | os.O_CLOEXEC
        | getattr(os, "O_NOCTTY", 0)
    )
    uid = os.getuid()
    for entry in entries:
        if not pattern.fullmatch(entry):
            continue
        try:
            st = os.lstat(entry, dir_fd=dir_fd)
        except OSError:
            continue
        if (
            not stat.S_ISREG(st.st_mode)
            or st.st_uid != uid
            or st.st_nlink != 1
            or (current_time - st.st_mtime) < max_age
        ):
            continue
        try:
            fd = os.open(entry, open_flags, dir_fd=dir_fd)
        except OSError:
            continue
        try:
            fd_stat = os.fstat(fd)
            if (
                stat.S_ISREG(fd_stat.st_mode)
                and fd_stat.st_uid == uid
                and fd_stat.st_nlink == 1
                and (fd_stat.st_dev, fd_stat.st_ino) == (st.st_dev, st.st_ino)
            ):
                os.unlink(entry, dir_fd=dir_fd)
        except OSError:
            pass
        finally:
            os.close(fd)


def _check_legacy_temp(dir_fd, path, remove=False):
    legacy_name = _legacy_temp_name(path)
    legacy_path = path.with_name(legacy_name)
    try:
        legacy_stat = os.lstat(legacy_name, dir_fd=dir_fd)
    except FileNotFoundError:
        return False
    except OSError as exc:
        if remove:
            return False
        raise ConfigError(f"Cannot inspect {legacy_path}: {exc.strerror or exc}") from None

    if stat.S_ISLNK(legacy_stat.st_mode):
        if remove:
            return False
        raise ConfigError(
            f"Refusing to follow symlink at {legacy_path}. Remove it and verify your token permissions."
        )

    if not stat.S_ISREG(legacy_stat.st_mode):
        if remove:
            return False
        raise ConfigError(
            f"Unexpected non-regular file at {legacy_path}. Remove it and check your token directory."
        )

    restricted = False
    open_flags = (
        os.O_RDONLY
        | os.O_NOFOLLOW
        | os.O_NONBLOCK
        | os.O_CLOEXEC
        | getattr(os, "O_NOCTTY", 0)
    )
    try:
        fd = os.open(legacy_name, open_flags, dir_fd=dir_fd)
    except FileNotFoundError:
        return False
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            if remove:
                return False
            raise ConfigError(
                f"Refusing to follow symlink at {legacy_path}. Remove it and verify your token permissions."
            ) from None
        if not remove:
            raise ConfigError(
                f"Found legacy temporary token file {legacy_path} and could not restrict it ({exc.strerror or exc}). "
                f"Remove {legacy_path} and rotate any PlanetScale service token that may have been exposed."
            ) from None
        return False

    try:
        fd_stat = os.fstat(fd)
        if not stat.S_ISREG(fd_stat.st_mode):
            if remove:
                return False
            raise ConfigError(
                f"Unexpected non-regular file at {legacy_path}. Remove it and check your token directory."
            )
        if fd_stat.st_uid != os.getuid():
            if remove:
                return False
            raise ConfigError(
                f"Legacy temporary token file {legacy_path} is not owned by the current user. "
                f"Remove it and rotate any PlanetScale service token that may have been exposed."
            )
        if fd_stat.st_nlink > 1:
            if remove:
                return False
            raise ConfigError(
                f"Legacy temporary token file {legacy_path} has multiple hard links. "
                f"Remove all copies and rotate any PlanetScale service token that may have been exposed."
            )
        if stat.S_IMODE(fd_stat.st_mode) & 0o077:
            os.fchmod(fd, 0o600)
            restricted = True
        if remove:
            target_id = (fd_stat.st_dev, fd_stat.st_ino)
            try:
                current_stat = os.lstat(legacy_name, dir_fd=dir_fd)
                if (
                    stat.S_ISREG(current_stat.st_mode)
                    and (current_stat.st_dev, current_stat.st_ino) == target_id
                ):
                    os.unlink(legacy_name, dir_fd=dir_fd)
                    return True
            except OSError:
                return False
            return False
    except OSError as exc:
        if not remove:
            raise ConfigError(
                f"Found legacy temporary token file {legacy_path} and could not restrict it ({exc.strerror or exc}). "
                f"Remove {legacy_path} and rotate any PlanetScale service token that may have been exposed."
            ) from None
        return False
    finally:
        os.close(fd)

    if restricted:
        action = (
            f"Found legacy temporary token file {legacy_path} with broad permissions "
            "and restricted it to 0600."
        )
    else:
        action = f"Found legacy temporary token file {legacy_path} from an older version."
    raise ConfigError(
        f"{action} Rotate any PlanetScale service token that may have been exposed, "
        f"then paste the new token below or remove {legacy_path}."
    )


def harden_token_storage(path):
    dir_fd = _open_token_dir(path, create=False)
    if dir_fd is None:
        return
    try:
        _cleanup_stale_temps(dir_fd, path)
        _check_legacy_temp(dir_fd, path, remove=False)
    finally:
        os.close(dir_fd)


def load_token(path):
    dir_fd = _open_token_dir(path, create=False)
    if dir_fd is None:
        raise ConfigError("No service token yet.")
    try:
        _cleanup_stale_temps(dir_fd, path)
        _check_legacy_temp(dir_fd, path, remove=False)
        try:
            fd = os.open(
                path.name,
                os.O_RDONLY
                | os.O_NOFOLLOW
                | os.O_NONBLOCK
                | os.O_CLOEXEC
                | getattr(os, "O_NOCTTY", 0),
                dir_fd=dir_fd,
            )
        except FileNotFoundError:
            raise ConfigError("No service token yet.") from None
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise ConfigError(f"{path} must not be a symlink.") from None
            raise ConfigError(f"Cannot read {path}: {exc.strerror or exc}") from None
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise ConfigError("No service token yet.")
            if st.st_uid != os.getuid():
                raise ConfigError(f"{path} is not owned by the current user.")
            if st.st_nlink > 1:
                raise ConfigError(
                    f"{path} has multiple hard links. Remove extra links and rotate the token."
                )
            if stat.S_IMODE(st.st_mode) & 0o077:
                raise ConfigError(
                    f"{path} is readable by other users. Run: chmod 600 {path} and rotate the token."
                )
            with os.fdopen(fd, "rb") as handle:
                fd = -1
                raw = handle.read(TOKEN_LIMIT + 65)
        finally:
            if fd >= 0:
                os.close(fd)
    finally:
        os.close(dir_fd)
    if len(raw) > TOKEN_LIMIT + 64:
        raise ConfigError(f"{path} must be one line: TOKEN_ID:TOKEN")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ConfigError(f"{path} must be one line: TOKEN_ID:TOKEN") from None
    return _validate_token_line(text.strip(), f"{path} must be one line: TOKEN_ID:TOKEN")


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

    def http_error_302(self, req, fp, code, msg, headers):
        raise urllib.error.HTTPError(req.full_url, code, msg, headers, fp)

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


def _build_opener():
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    opener = urllib.request.OpenerDirector()
    for handler in (
        urllib.request.ProxyHandler(),
        urllib.request.HTTPSHandler(context=context),
        _NoRedirectHandler(),
        urllib.request.HTTPDefaultErrorHandler(),
        urllib.request.HTTPErrorProcessor(),
        urllib.request.UnknownHandler(),
    ):
        opener.add_handler(handler)
    return opener


_OPENER = _build_opener()


def _reject_non_finite(constant):
    raise ValueError(f"Non-finite JSON constant: {constant}")


def _read_bounded(response, deadline, path):
    chunks = []
    total = 0
    while True:
        if time.monotonic() > deadline:
            raise ApiError(0, "Request timed out", path)
        chunk = response.read(65536)
        if not chunk:
            break
        total += len(chunk)
        if total > MAX_RESPONSE_BYTES:
            raise ApiError(0, "Response too large", path)
        chunks.append(chunk)
    return b"".join(chunks)


def request(token, path, query=None, body=None, deadline=None):
    _validate_token_line(str(token or ""), "Invalid service token.")
    now = time.monotonic()
    req_deadline = now + REQUEST_TIMEOUT_SEC
    if deadline is not None:
        req_deadline = min(req_deadline, deadline)
    remaining = req_deadline - now
    if remaining <= 0:
        raise ApiError(0, "Request timed out", path)
    url = API + path
    if query:
        url += "?" + urllib.parse.urlencode(query, doseq=True)
    headers = {
        "Authorization": token,
        "Accept": "application/json",
        "User-Agent": "ps-plugin",
    }
    data = None
    if body is not None:
        data = json.dumps(body, allow_nan=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers)
    try:
        with _OPENER.open(req, timeout=remaining) as response:
            raw = _read_bounded(response, req_deadline, path)
            text = raw.decode("utf-8")
            if not text:
                return {}
            parsed = json.loads(text, parse_constant=_reject_non_finite)
            if not isinstance(parsed, dict):
                raise ApiError(0, "Unexpected response format", path)
            return parsed
    except ApiError:
        raise
    except urllib.error.HTTPError as exc:
        try:
            body_text = exc.read(65536).decode("utf-8", "replace")
        except (OSError, http.client.HTTPException):
            body_text = ""
        finally:
            try:
                exc.close()
            except Exception:
                pass
        raise ApiError(exc.code, body_text, path) from None
    except urllib.error.URLError as exc:
        raise ApiError(0, str(exc.reason), path) from None
    except (
        TimeoutError,
        OSError,
        http.client.HTTPException,
        UnicodeDecodeError,
        json.JSONDecodeError,
        ValueError,
    ):
        raise ApiError(0, "Invalid or interrupted response", path) from None


def database_error(status):
    if status in (401, 403):
        return "Unauthorized. Paste a service token that can read this database."
    if status == 404:
        return "Database not found."
    if status == 0:
        return "PlanetScale API is unreachable."
    return f"PlanetScale API returned HTTP {status}."


def _unsupported(status, body):
    if status in (404, 405, 422):
        return True
    text = (body or "").lower()
    return "not supported" in text or "not available" in text


def section(token, path, query=None, deadline=None):
    try:
        return {"ok": True, "status": 200, "data": request(token, path, query, deadline=deadline)}
    except ApiError as exc:
        return {
            "ok": False,
            "status": exc.status,
            "body": exc.body,
            "unsupported": _unsupported(exc.status, exc.body),
        }


def _branch_metrics(org, database, branch, suffix):
    return (
        f"/organizations/{urllib.parse.quote(org, safe='')}"
        f"/databases/{urllib.parse.quote(database, safe='')}"
        f"/branches/{urllib.parse.quote(branch, safe='')}/metrics/{suffix}"
    )


def _latest_sum(payload, name):
    total = None
    for series in _as_list(_as_dict(payload).get("series")):
        item = _as_dict(series)
        if item.get("metric") != name:
            continue
        points = _as_list(item.get("points"))
        if not points:
            continue
        last = points[-1]
        if not isinstance(last, (list, tuple)) or len(last) < 2:
            continue
        value = _finite_float(last[1])
        if value is None:
            continue
        total = (total or 0.0) + value
    return total


def fetch_metrics(token, org, database, branch, period, deadline=None):
    period = normalize_period(period)
    instant = section(
        token,
        _branch_metrics(org, database, branch, "instant"),
        {"metrics[]": POSTGRES_METRICS},
        deadline=deadline,
    )
    tablets_now = section(
        token,
        _branch_metrics(org, database, branch, "tablets-instant"),
        {"metrics[]": VITESS_TABLET_METRICS},
        deadline=deadline,
    )
    tablets = section(
        token,
        _branch_metrics(org, database, branch, "tablets"),
        {"metrics[]": list(TABLET_SERIES), "period": period},
        deadline=deadline,
    )
    merged = []
    ok = False
    status = None
    if tablets["ok"]:
        ok = True
        merged.extend(window_gauges(tablets["data"]))
    for part in (instant, tablets_now):
        if part["ok"]:
            ok = True
            merged.extend(_as_list(_as_dict(part.get("data")).get("metrics")))
        elif status is None and not part.get("unsupported"):
            status = part["status"]
    data = {"metrics": merged}
    if tablets["ok"]:
        ok = True
        data["disk_used_bytes"] = _latest_sum(tablets["data"], "shard_storage_usage")
        data["disk_free_bytes"] = _latest_sum(tablets["data"], "shard_storage_available")
    if not ok:
        return {"ok": False, "status": status or 0, "body": "", "data": {}}
    result = {"ok": True, "status": 200, "data": data}
    if tablets["ok"]:
        result["tablets"] = tablets["data"]
    return result


def _values(metric):
    out = []
    for item in _as_list(_as_dict(metric).get("values")):
        entry = _as_dict(item)
        if "value" not in entry:
            continue
        number = _finite_float(entry.get("value"))
        if number is None:
            continue
        out.append({"value": number, "role": entry.get("role")})
    return out


def _preferred(values):
    primary = [item["value"] for item in values if item.get("role") == "primary"]
    if primary:
        return primary
    return [item["value"] for item in values]


def _metric_map(payload):
    found = {}
    for metric in _as_list(_as_dict(payload).get("metrics")):
        item = _as_dict(metric)
        name = item.get("metric")
        if isinstance(name, str) and name and name not in found:
            found[name] = item
    return found


def _average(numbers):
    if not numbers:
        return None
    return sum(numbers) / len(numbers)


def _format_number(value, suffix):
    number = _finite_float(value)
    if number is None:
        return "unavailable"
    rounded = round(number, 1)
    if abs(rounded - round(rounded)) < 0.05:
        text = str(int(round(rounded)))
    else:
        text = f"{rounded:.1f}"
    return text + suffix


def _connection_count(found):
    for name in (
        "planetscale_edge_active_connections",
        "planetscale_edge_postgres_active_connections",
        "connections",
    ):
        metric = found.get(name)
        numbers = _preferred(_values(metric)) if metric else []
        if numbers:
            return sum(numbers)
    state = found.get("planetscale_postgres_connection_state")
    numbers = _preferred(_values(state)) if state else []
    if numbers:
        return sum(numbers)
    return None


def _format_bytes(value):
    number = _finite_float(value)
    if number is None:
        return "unavailable"
    units = ["B", "KiB", "MiB", "GiB", "TiB"]
    for unit in units:
        if abs(number) < 1024 or unit == units[-1]:
            if unit == "B" or abs(number) >= 10:
                return f"{int(round(number))} {unit}"
            return f"{number:.1f} {unit}"
        number /= 1024
    return f"{int(round(number))} B"


def _first_metric(found, names):
    for name in names:
        if name in found:
            return name, found[name]
    return None, None


def _lag_seconds(found):
    for name in LAG_METRICS:
        metric = found.get(name)
        if not metric:
            continue
        values = _values(metric)
        replicas = [
            item["value"] for item in values
            if item.get("role") not in (None, "", "primary")
        ]
        numbers = replicas or [item["value"] for item in values]
        if numbers:
            return max(numbers)
    return None


def _number(metric_id, group, label, value, pin=""):
    return {
        "id": metric_id,
        "group": group,
        "label": label,
        "value": value,
        "pin": pin,
    }


def _measured(prefix, value):
    if not value or "unavailable" in str(value):
        return ""
    return f"{prefix} {value}"


def branch_metric_rows(metrics_section):
    if not metrics_section["ok"]:
        reason = "unavailable"
        if metrics_section["status"]:
            reason = f"unavailable (HTTP {metrics_section['status']})"
        return [
            _number("connections", "branch", "Connections", reason),
            _number("cpu", "branch", "CPU", reason),
            _number("memory", "branch", "Memory", reason),
            _number("disk", "branch", "Disk", reason),
            _number("lag", "branch", "Replica lag", reason),
        ]
    payload = metrics_section["data"] or {}
    found = _metric_map(payload)
    cpu_name, cpu_metric = _first_metric(found, CPU_METRICS)
    memory_name, memory_metric = _first_metric(found, MEMORY_METRICS)
    disk_name, disk_metric = _first_metric(found, DISK_PERCENT_METRICS)
    lag_name, _lag_metric = _first_metric(found, LAG_METRICS)
    cpu = _average(_preferred(_values(cpu_metric))) if cpu_name else None
    memory = _average(_preferred(_values(memory_metric))) if memory_name else None
    disk_percent = _average(_preferred(_values(disk_metric))) if disk_name else None
    connections = _connection_count(found)
    lag = _lag_seconds(found) if lag_name else None
    used = payload.get("disk_used_bytes")
    free = payload.get("disk_free_bytes")
    disk_pin = ""
    if used is not None or free is not None:
        parts = []
        pin_parts = []
        if used is not None:
            used_text = _format_bytes(used)
            parts.append(f"{used_text} used")
            pin_parts.append(used_text)
        if free is not None:
            free_text = _format_bytes(free)
            parts.append(f"{free_text} free")
            pin_parts.append(free_text)
        disk_line = ", ".join(parts)
        disk_pin = "disk " + "/".join(pin_parts)
    elif disk_name:
        disk_line = _format_number(disk_percent, "%")
        disk_pin = _measured("disk", disk_line)
    else:
        disk_line = "unavailable"
    connection_text = _format_number(connections, "") if connections is not None else "unavailable"
    cpu_text = _format_number(cpu, "%") if cpu_name else "unavailable"
    memory_text = _format_number(memory, "%") if memory_name else "unavailable"
    lag_text = _format_number(lag, "s") if lag_name else "unavailable"
    return [
        _number("connections", "branch", "Connections", connection_text, _measured("conn", connection_text)),
        _number("cpu", "branch", "CPU", cpu_text, _measured("cpu", cpu_text)),
        _number("memory", "branch", "Memory", memory_text, _measured("mem", memory_text)),
        _number("disk", "branch", "Disk", disk_line, disk_pin),
        _number("lag", "branch", "Replica lag", lag_text, _measured("lag", lag_text)),
    ]


def _one_line(text, limit=SQL_LIMIT):
    return _sanitize_text(text, limit=limit)


def deploy_items(deploys):
    deploys = _as_dict(deploys)
    if not deploys.get("ok"):
        return []
    items = _as_list(_as_dict(deploys.get("data")).get("data"))
    out = []
    for raw_item in items[:DEPLOY_LIMIT]:
        item = _as_dict(raw_item)
        raw_number = item.get("number")
        number = raw_number if isinstance(raw_number, int) and not isinstance(raw_number, bool) else None
        branch = _sanitize_text(item.get("branch"), 80)
        state = _sanitize_text(item.get("deployment_state") or item.get("state"), 40)
        url = safe_planetscale_url(item.get("html_url"))
        tone = "bad" if state in DEPLOY_ERRORS else ("warn" if state in IN_PROGRESS else "ok")
        label = f"#{number}" if number is not None else "Deploy"
        if branch:
            label += f" {branch}"
        out.append({
            "number": number,
            "branch": branch,
            "state": state,
            "label": label,
            "url": url,
            "tone": tone,
        })
    return out


def deploy_lines(deploys):
    deploys = _as_dict(deploys)
    if not deploys.get("ok") and deploys.get("unsupported"):
        return ["Deploys", "Schema deploys are not available for this database"]
    if not deploys.get("ok"):
        status = deploys.get("status") or "error"
        return ["Deploys", f"Unavailable (HTTP {status})"]
    data = _as_dict(deploys.get("data"))
    items = _as_list(data.get("data"))
    if not items:
        return ["Deploys", "None open"]
    lines = ["Deploys"]
    shown = items[:DEPLOY_LIMIT]
    for raw_item in shown:
        item = _as_dict(raw_item)
        raw_number = item.get("number")
        number = raw_number if isinstance(raw_number, int) and not isinstance(raw_number, bool) else None
        label = f"#{number}" if number is not None else "request"
        source = _sanitize_text(item.get("branch"), 80) or "?"
        target = _sanitize_text(item.get("into_branch"), 80) or "?"
        state = _sanitize_text(item.get("deployment_state") or item.get("state") or "open", 40).replace("_", " ")
        lines.append(f"{label} {source} → {target} · {state}")
    extra = len(items) - len(shown)
    total = data.get("total_count")
    if isinstance(total, int) and not isinstance(total, bool) and total > len(items):
        extra = total - len(shown)
    if extra > 0:
        lines.append(f"and {extra} more")
    return lines


def format_latency(value):
    ms = _finite_float(value)
    if ms is None:
        return ""
    if ms >= 1000:
        seconds = ms / 1000
        if seconds >= 10:
            return f"{int(round(seconds))}s"
        return f"{seconds:.1f}s"
    if ms >= 100:
        return f"{int(round(ms))}ms"
    if ms >= 1:
        text = f"{ms:.1f}".rstrip("0").rstrip(".")
        return text + "ms"
    if ms <= 0:
        return "0ms"
    return f"{ms:.2f}ms"


def format_count(value):
    number = _finite_float(value)
    if number is None:
        return "0"
    if abs(number - round(number)) < 0.05:
        return str(int(round(number)))
    return f"{number:.1f}"


COLLECTIVE_LATENCY = (
    ("p50", "latency_p50", "p50"),
    ("p95", "latency_p95", "p95"),
    ("p99", "latency_p99", "p99"),
    ("p999", "latency_p999", "p99.9"),
    ("max", "latency_max", "max"),
)
QUERY_METRIC_NAMES = [name for _key, name, _label in COLLECTIVE_LATENCY] + ["queries"]
PERIODS = ("15m", "1h", "6h", "1d", "7d")
DEFAULT_PERIOD = "1h"
TABLET_SERIES = (
    "primary_cpu_usage",
    "primary_memory_usage",
    "replication_lag",
    "shard_storage_usage",
    "shard_storage_available",
)


def normalize_period(value):
    text = str(value or "").strip()
    if text in PERIODS:
        return text
    return DEFAULT_PERIOD


def _finished_points(points, interval, now=None):
    usable = []
    for point in _as_list(points):
        if not isinstance(point, (list, tuple)) or len(point) < 2:
            continue
        stamp = _finite_float(point[0])
        val = _finite_float(point[1])
        if stamp is None or val is None:
            continue
        usable.append((stamp, val))
    if not usable:
        return []
    current = time.time() if now is None else now
    step = interval if (isinstance(interval, (int, float)) and math.isfinite(interval) and interval > 0) else 60.0
    if len(usable) >= 2 and usable[-1][0] + step > current + 1:
        return usable[:-1]
    return usable


def _combined_metric(payload, name, interval, aggregate, now=None):
    step = interval if (isinstance(interval, (int, float)) and math.isfinite(interval) and interval > 0) else 60.0
    series_list = _as_list(_as_dict(payload).get("series"))
    if aggregate == "rate":
        buckets = {}
        for raw_series in series_list:
            series = _as_dict(raw_series)
            if series.get("metric") != name:
                continue
            for stamp, value in _finished_points(series.get("points"), step, now):
                buckets[stamp] = buckets.get(stamp, 0.0) + value
        if not buckets:
            return None
        return sum(buckets.values()) / (len(buckets) * step)
    means = []
    for raw_series in series_list:
        series = _as_dict(raw_series)
        if series.get("metric") != name:
            continue
        points = _finished_points(series.get("points"), step, now)
        if points:
            means.append(sum(value for _stamp, value in points) / len(points))
    if not means:
        return None
    return max(means)


def window_gauges(payload, now=None):
    interval = _positive_interval(payload)
    gauges = []
    for name, role in (
        ("primary_cpu_usage", "primary"),
        ("primary_memory_usage", "primary"),
        ("replication_lag", "replica"),
    ):
        value = _combined_metric(payload, name, interval, "mean", now)
        if value is None:
            continue
        gauges.append({"metric": name, "values": [{"value": value, "role": role}]})
    return gauges


def _rate_text(value):
    number = _finite_float(value)
    if number is None:
        return "0"
    if number >= 10:
        return str(int(round(number)))
    if number >= 1:
        return f"{number:.1f}".rstrip("0").rstrip(".")
    return f"{number:.2f}".rstrip("0").rstrip(".")


def collective_rows(section):
    section = _as_dict(section)
    if not section:
        return []
    if not section.get("ok"):
        status = section.get("status") or "error"
        return [_number("p99", "insights", "p99", f"unavailable (HTTP {status})")]
    payload = _as_dict(section.get("data"))
    interval = _positive_interval(payload)
    rows = []
    for key, name, label in COLLECTIVE_LATENCY:
        value = _combined_metric(payload, name, interval, "mean")
        text = format_latency(value) if value is not None else "unavailable"
        rows.append({
            "id": key,
            "group": "insights",
            "label": label,
            "value": text,
            "pin": f"{label} {text}" if value is not None else "",
        })
    per_second = _combined_metric(payload, "queries", interval, "rate")
    if per_second is None:
        rows.append(_number("qps", "insights", "QPS", "unavailable"))
        rows.append(_number("qpm", "insights", "QPM", "unavailable"))
        return rows
    per_minute = per_second * 60
    qps = _rate_text(per_second)
    qpm = format_count(per_minute)
    rows.append(_number("qps", "insights", "QPS", f"{qps}/s", f"qps {qps}/s"))
    rows.append(_number("qpm", "insights", "QPM", f"{qpm}/min", f"qpm {qpm}/min"))
    return rows


def query_report(insights):
    insights = _as_dict(insights)
    if not insights.get("ok"):
        status = insights.get("status") or "error"
        summary = f"unavailable (HTTP {status})"
        return {"summary": summary, "detail": "", "row": _number("errors", "queries", "Errors", summary)}
    rows = []
    for raw_row in _as_list(_as_dict(insights.get("data")).get("data")):
        row = _as_dict(raw_row)
        count = _non_negative_int(row.get("error_count"))
        if count > 0:
            rows.append((count, row))
    if not rows:
        return {
            "summary": "none",
            "detail": "",
            "row": _number("errors", "queries", "Errors", "none", "errors 0"),
        }
    worst_count, worst = max(rows, key=lambda pair: pair[0])
    noun = "fingerprint" if len(rows) == 1 else "fingerprints"
    sql = _one_line(worst.get("normalized_sql") or worst.get("fingerprint") or "")
    summary = f"{len(rows)} {noun}"
    detail = ""
    if sql:
        detail = f"{worst_count} errors · {sql}"
    return {
        "summary": summary,
        "detail": detail,
        "errorCount": worst_count,
        "errorSql": _one_line(worst.get("normalized_sql") or worst.get("fingerprint") or "", 400),
        "fingerprints": len(rows),
        "row": _number("errors", "queries", "Errors", summary, f"errors {len(rows)}"),
    }


def state_lines(database):
    database = _as_dict(database)
    state = _sanitize_text(database.get("state"), 40) or "unknown"
    lines = [f"State: {state}"]
    flags = []
    if database.get("resizing"):
        flags.append("Resizing")
    if database.get("resize_queued"):
        flags.append("Resize queued")
    if database.get("config_changing"):
        flags.append("Config change in progress")
    if database.get("config_change_queued"):
        flags.append("Config change queued")
    lines.append(", ".join(flags) if flags else "No resize or config change")
    if "open_schema_recommendations_count" in database:
        lines.append(
            f"Schema recommendations: {_non_negative_int(database.get('open_schema_recommendations_count'))}"
        )
    return lines


def tone_for(database, deploys):
    database = _as_dict(database)
    deploys = _as_dict(deploys)
    state = _sanitize_text(database.get("state"), 40)
    busy = state in WARN_STATES or any(
        database.get(key)
        for key in ("resizing", "resize_queued", "config_changing", "config_change_queued")
    )
    deploy_error = False
    deploy_busy = False
    if deploys.get("ok"):
        for raw_item in _as_list(_as_dict(deploys.get("data")).get("data")):
            item = _as_dict(raw_item)
            deployment = _sanitize_text(item.get("deployment_state"), 40)
            if deployment in DEPLOY_ERRORS:
                deploy_error = True
            if deployment in IN_PROGRESS:
                deploy_busy = True
    ready = database.get("ready")
    if deploy_error or (ready is False and state not in WARN_STATES):
        return "bad"
    if busy or deploy_busy:
        return "warn"
    if state == "ready" or ready is True:
        return "ok"
    return "warn" if state in WARN_STATES else "bad"


CHART_POINTS = 48


def _series_points(payload, name, interval, combine, now=None):
    buckets = {}
    for raw_series in _as_list(_as_dict(payload).get("series")):
        series = _as_dict(raw_series)
        if series.get("metric") != name:
            continue
        for stamp, value in _finished_points(series.get("points"), interval, now):
            if stamp not in buckets:
                buckets[stamp] = value
            elif combine == "sum":
                buckets[stamp] += value
            else:
                buckets[stamp] = max(buckets[stamp], value)
    return [(stamp, buckets[stamp]) for stamp in sorted(buckets)]


def _chart_number(value):
    number = _finite_float(value)
    if number is None:
        return None
    if abs(number) >= 100:
        return int(round(number))
    if abs(number) >= 10:
        return round(number, 1)
    return round(number, 2)


def _downsample(values, limit):
    count = len(values)
    if count <= limit:
        return values
    reduced = []
    for index in range(limit):
        start = int(index * count / limit)
        end = int((index + 1) * count / limit)
        chunk = [value for value in values[start:end] if value is not None]
        if not chunk:
            reduced.append(None)
        else:
            reduced.append(sum(chunk) / len(chunk))
    return reduced


def _downsample_stamps(stamps, limit):
    count = len(stamps)
    if count <= limit:
        return [int(s) for s in stamps]
    reduced = []
    for index in range(limit):
        start = int(index * count / limit)
        end = max(start + 1, int((index + 1) * count / limit))
        reduced.append(int(stamps[end - 1]))
    return reduced


def _chart(chart_id, label, unit, scale, payload, specs, transform=None, now=None):
    payload = _as_dict(payload)
    if not payload:
        return None
    interval = _positive_interval(payload)
    raw = []
    for series_id, metric, series_label, combine in specs:
        points = _series_points(payload, metric, interval, combine, now)
        if transform == "rate":
            points = [(stamp, value / interval) for stamp, value in points]
        if points:
            raw.append((series_id, series_label, points))
    if not raw:
        return None
    stamps = sorted({stamp for _series_id, _label, points in raw for stamp, _value in points})
    timestamps = _downsample_stamps(stamps, CHART_POINTS)
    series = []
    for series_id, series_label, points in raw:
        lookup = dict(points)
        values = _downsample([lookup.get(stamp) for stamp in stamps], CHART_POINTS)
        numbers = []
        kept = False
        for value in values:
            rounded = _chart_number(value)
            if rounded is None:
                numbers.append(None)
            else:
                numbers.append(rounded)
                kept = True
        if kept:
            series.append({"id": series_id, "label": series_label, "points": numbers})
    if not series:
        return None
    return {
        "id": chart_id,
        "label": label,
        "unit": unit,
        "scale": scale,
        "timestamps": timestamps,
        "series": series,
    }


def build_charts(query_payload, tablets_payload, now=None):
    charts = []
    latency = _chart(
        "latency",
        "Latency",
        "ms",
        "auto",
        query_payload,
        (
            ("p50", "latency_p50", "p50", "max"),
            ("p95", "latency_p95", "p95", "max"),
            ("p99", "latency_p99", "p99", "max"),
        ),
        now=now,
    )
    queries = _chart(
        "queries",
        "Queries",
        "/s",
        "auto",
        query_payload,
        (("qps", "queries", "QPS", "sum"),),
        transform="rate",
        now=now,
    )
    host = _chart(
        "host",
        "Host",
        "%",
        "percent",
        tablets_payload,
        (
            ("memory", "primary_memory_usage", "Memory", "max"),
            ("cpu", "primary_cpu_usage", "CPU", "max"),
        ),
        now=now,
    )
    for chart in (latency, queries, host):
        if chart:
            charts.append(chart)
    return charts


def dashboard_url(database, org, name):
    html = safe_planetscale_url(_as_dict(database).get("html_url"))
    if html:
        return html
    if not _is_valid_slug(org) or not _is_valid_slug(name):
        return ""
    return (
        f"https://{ALLOWED_WEB_HOST}/"
        f"{urllib.parse.quote(org, safe='')}/"
        f"{urllib.parse.quote(name, safe='')}"
    )


def branch_names(branches_section, current_branch):
    names = []
    branches_section = _as_dict(branches_section)
    if branches_section.get("ok"):
        for raw_item in _as_list(_as_dict(branches_section.get("data")).get("data")):
            name = str(_as_dict(raw_item).get("name") or "").strip()
            if _is_valid_slug(name) and name not in names:
                names.append(name)
    if _is_valid_slug(current_branch) and current_branch not in names:
        names.insert(0, current_branch)
    return names[:16]


def compose(database, deploys, metrics, insights, org, branch, query_metrics=None, period=DEFAULT_PERIOD, branches=None):
    database = _as_dict(database)
    metrics = _as_dict(metrics)
    name = _sanitize_text(database.get("name"), 80)
    clean_branch = _sanitize_text(branch, 80)
    state = state_lines(database)
    deploy = deploy_lines(deploys)
    structured_deploys = deploy_items(deploys)
    branch_rows = branch_metric_rows(metrics)
    metric = [f"Branch {clean_branch}"] + [f"{row['label']}: {row['value']}" for row in branch_rows]
    query = query_report(insights)
    collective = collective_rows(query_metrics)
    qm = _as_dict(query_metrics)
    query_payload = qm.get("data") if qm.get("ok") else None
    tablets_payload = metrics.get("tablets") if isinstance(metrics, dict) else None
    charts = build_charts(query_payload, tablets_payload)
    schema = None
    for line in state:
        if line.startswith("Schema recommendations: "):
            schema = line.split(": ", 1)[1]
    numbers = []
    if schema is not None:
        numbers.append(_number("schema", "state", "Schema", schema, f"schema {schema}"))
    numbers.extend(collective)
    numbers.extend(branch_rows)
    numbers.append(query["row"])
    insight_lines_out = []
    if collective:
        insight_lines_out = ["Insights"] + [
            f"{row['label']}: {row['value']}" for row in collective
        ]
    query_lines = [f"Query errors: {query['summary']}"]
    if query["detail"]:
        query_lines.append(query["detail"])
    blocks = [state, deploy, metric, query_lines]
    if insight_lines_out:
        blocks.append(insight_lines_out)
    return {
        "name": name,
        "tone": tone_for(database, deploys),
        "tooltip": "\n\n".join("\n".join(block) for block in blocks),
        "url": dashboard_url(database, org, name),
        "error": None,
        "state": state[0].split(": ", 1)[1] if state else "",
        "flags": state[1] if len(state) > 1 else "",
        "schemaRecommendations": schema,
        "branch": clean_branch,
        "branches": branch_names(branches, clean_branch),
        "deployLines": deploy[1:],
        "deployItems": structured_deploys,
        "metrics": [{"label": row["label"], "value": row["value"]} for row in branch_rows],
        "querySummary": query["summary"],
        "queryDetail": query["detail"],
        "queryErrorCount": query.get("errorCount", 0),
        "queryErrorSql": query.get("errorSql", ""),
        "queryErrorFingerprints": query.get("fingerprints", 0),
        "insightRows": collective,
        "numbers": numbers,
        "charts": charts,
        "needsToken": False,
        "period": normalize_period(period),
    }


def collect(token, org, database, branch, period=DEFAULT_PERIOD):
    try:
        org = _validate_slug(org, "organization")
        database = _validate_slug(database, "database")
        branch = _validate_slug(branch, "branch")
    except ConfigError as exc:
        return error_payload(str(exc), _sanitize_text(database, 80) or "PlanetScale")
    period = normalize_period(period)
    deadline = time.monotonic() + COLLECT_DEADLINE_SEC
    path = (
        f"/organizations/{urllib.parse.quote(org, safe='')}"
        f"/databases/{urllib.parse.quote(database, safe='')}"
    )
    try:
        payload = request(token, path, deadline=deadline)
    except ApiError as exc:
        is_token = exc.status in (401, 403)
        kind = "token" if is_token else ("network" if exc.status == 0 else "error")
        return error_payload(
            database_error(exc.status),
            database,
            needs_token=is_token,
            error_kind=kind,
        )
    branch_path = path + f"/branches/{urllib.parse.quote(branch, safe='')}"
    branches = section(token, path + "/branches", {"per_page": 25}, deadline=deadline)
    deploys = section(token, path + "/deploy-requests", {"state": "open", "per_page": 25}, deadline=deadline)
    metrics = fetch_metrics(token, org, database, branch, period, deadline=deadline)
    insights = section(
        token,
        branch_path + "/insights",
        {"sort": "errorCount", "dir": "desc", "per_page": 25, "period": period},
        deadline=deadline,
    )
    query_metrics = section(
        token,
        branch_path + "/metrics",
        {"metrics[]": QUERY_METRIC_NAMES, "period": period},
        deadline=deadline,
    )
    return compose(payload, deploys, metrics, insights, org, branch, query_metrics, period, branches)


def save_token(path, raw):
    line = str(raw or "").strip()
    if not line:
        raise ConfigError("Paste a service token first.")
    _validate_token_line(line, "Paste one line, TOKEN_ID:TOKEN, with no spaces.")
    dir_fd = _open_token_dir(path, create=True)
    try:
        temp_name = None
        fd = -1
        for _ in range(16):
            candidate = f".{path.name}.{secrets.token_hex(8)}"
            try:
                fd = os.open(
                    candidate,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                    0o600,
                    dir_fd=dir_fd,
                )
                temp_name = candidate
                break
            except FileExistsError:
                continue
            except OSError as exc:
                raise ConfigError(
                    f"Cannot create temporary token file: {exc.strerror or exc}"
                ) from None
        if temp_name is None or fd < 0:
            raise ConfigError("Cannot create temporary token file.")
        try:
            # 0600 on the open fd before replace; avoids umask leaks and symlink races.
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                fd = -1
                handle.write(line + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_name, path.name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        except Exception as exc:
            if fd >= 0:
                os.close(fd)
            try:
                os.unlink(temp_name, dir_fd=dir_fd)
            except OSError:
                pass
            if isinstance(exc, ConfigError):
                raise
            if isinstance(exc, OSError):
                raise ConfigError(
                    f"Cannot write {path}: {exc.strerror or exc}"
                ) from None
            raise
        _cleanup_stale_temps(dir_fd, path)
        return _check_legacy_temp(dir_fd, path, remove=True)
    finally:
        os.close(dir_fd)


def _read_token_input():
    if sys.stdin is None or sys.stdin.isatty():
        return ""
    raw = sys.stdin.readline(TOKEN_LIMIT + 65)
    if len(raw) > TOKEN_LIMIT + 64:
        raise ConfigError("Paste one line, TOKEN_ID:TOKEN, with no spaces.")
    return raw


def _main(argv):
    saving = len(argv) == 2 and argv[1] == "--save-token"
    try:
        token_path = _resolve_token_path()
    except ConfigError as exc:
        if saving:
            emit({"ok": False, "message": str(exc)})
        else:
            emit(error_payload(str(exc), "PlanetScale", needs_token=True))
        return 0
    if saving:
        try:
            raw = _read_token_input()
            removed_legacy = save_token(token_path, raw)
        except ConfigError as exc:
            emit({"ok": False, "message": str(exc)})
            return 0
        message = (
            "Saved the service token and removed the legacy temporary file."
            if removed_legacy
            else "Saved the service token."
        )
        emit({"ok": True, "message": message})
        return 0
    if len(argv) not in (4, 5):
        emit(error_payload("Usage: fetch.py ORG DATABASE BRANCH [PERIOD]", "PlanetScale"))
        return 0
    org, database, branch = argv[1], argv[2], argv[3]
    period = normalize_period(argv[4] if len(argv) == 5 else DEFAULT_PERIOD)
    label = _sanitize_text(database, 80) or "PlanetScale"
    if not org or not database:
        try:
            harden_token_storage(token_path)
        except ConfigError as exc:
            emit(error_payload(str(exc), label, needs_token=True))
            return 0
        message = "Set organization and database on the plugin entry in ~/.config/omarchy/shell.json."
        emit(error_payload(message, label))
        return 0
    if not branch:
        branch = "main"
    try:
        org = _validate_slug(org, "organization")
        database = _validate_slug(database, "database")
        branch = _validate_slug(branch, "branch")
    except ConfigError as exc:
        emit(error_payload(str(exc), label))
        return 0
    try:
        token = load_token(token_path)
    except ConfigError as exc:
        emit(error_payload(str(exc), label, needs_token=True))
        return 0
    emit(collect(token, org, database, branch, period))
    return 0


def main(argv):
    saving = len(argv) == 2 and argv[1] == "--save-token"
    try:
        return _main(argv)
    except Exception:
        if saving:
            emit({"ok": False, "message": "Could not save the service token."})
        else:
            emit(error_payload("Unexpected error while checking PlanetScale.", "PlanetScale"))
        return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
