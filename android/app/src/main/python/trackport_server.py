"""Loopback-only Android service for Trackport's bundled WebView UI."""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urljoin, urlsplit

AUDIO_LIMIT = 256 * 1024 * 1024
CATALOG_LIMIT = 1024 * 1024
EXPORT_LIMIT = 0xFFFFFFFF
URL_LIMIT = 12_288
COOKIES_LIMIT = 256 * 1024
YOUTUBE_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
LOCAL_FILTER_CATEGORIES = frozenset({"catalog", "youtube", "audio"})
DOMAIN_NAME = re.compile(
    r"^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$"
)
YOUTUBE_NETWORK_DOMAINS = (
    "youtube.com",
    "youtubei.googleapis.com",
    "youtube.googleapis.com",
    "youtube-nocookie.com",
    "youtu.be",
    "googlevideo.com",
    "ytimg.com",
)
STATIC_TYPES = {
    ".css": "text/css; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".txt": "text/plain; charset=utf-8",
}
SECURITY_HEADERS = (
    ("Cache-Control", "no-store"),
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "no-referrer"),
    ("X-Frame-Options", "DENY"),
    (
        "Content-Security-Policy",
        "default-src 'self'; script-src 'self'; style-src 'self'; "
        "connect-src 'self'; worker-src 'self'; media-src 'self' blob:; "
        "img-src 'self' data:; object-src 'none'; frame-ancestors 'none'; "
        "base-uri 'none'; form-action 'none'",
    ),
)

_server: ThreadingHTTPServer | None = None
_server_lock = threading.Lock()


class RequestProblem(Exception):
    def __init__(self, status: int, reason: str, message: str):
        super().__init__(message)
        self.status = status
        self.reason = reason
        self.message = message


def _header_values(headers, name: str) -> list[str]:
    values = headers.get_all(name)
    return [] if values is None else values


def _single_header(headers, name: str) -> str | None:
    values = _header_values(headers, name)
    if len(values) > 1:
        raise RequestProblem(400, "Bad Request", "Invalid request.")
    return values[0] if values else None


def _clean_https_url(value: str) -> bool:
    if not isinstance(value, str) or not value.startswith("https://"):
        return False
    try:
        parts = urlsplit(value)
        host = parts.netloc
        if not host or "@" in host or len(host) > 300:
            return False
        if parts.username or parts.password:
            return False
    except ValueError:
        return False
    return not any(
        ord(char) < 33
        or ord(char) >= 127
        or char in '"\\<>'
        for char in value
    )


def valid_catalog_url(value: str) -> bool:
    return _clean_https_url(value) and (
        value.startswith("https://itunes.apple.com/lookup?")
        or value.startswith("https://open.spotify.com/oembed?")
    )


def valid_audio_url(value: str) -> bool:
    if not _clean_https_url(value):
        return False
    host = (urlsplit(value).hostname or "").lower()
    blocked = {
        "open.spotify.com",
        "music.apple.com",
        "itunes.apple.com",
        "spotify.link",
        "spotify.app.link",
        "apple.co",
    }
    return host not in blocked


def youtube_video_id(value: str) -> str | None:
    prefix = "https://www.youtube.com/watch?v="
    if not value.startswith(prefix):
        return None
    video_id = value[len(prefix) :]
    return video_id if YOUTUBE_ID.fullmatch(video_id) else None


def _valid_proxy_url(value: str) -> bool:
    try:
        parts = urlsplit(value)
        return (
            parts.scheme in {"http", "https", "socks5", "socks5h"}
            and bool(parts.hostname)
            and not parts.username
            and not parts.password
            and not parts.query
            and not parts.fragment
            and parts.path in {"", "/"}
            and not any(
                ord(char) < 33
                or ord(char) >= 127
                or char in '"\\?#'
                for char in value
            )
        )
    except ValueError:
        return False


def _valid_proxy_credential(value: str, is_user: bool = False) -> bool:
    return not any(
        ord(char) < 33
        or ord(char) >= 127
        or char in '"\\'
        or (is_user and char == ":")
        for char in value
    )


def _parse_proxy_headers(headers, prefix: str, message: str) -> dict[str, str] | None:
    enabled = _single_header(headers, f"X-Proxy-{prefix}Enabled")
    if enabled is None:
        return None
    url = _single_header(headers, f"X-Proxy-{prefix}Url")
    user = _single_header(headers, f"X-Proxy-{prefix}User") or ""
    password = _single_header(headers, f"X-Proxy-{prefix}Pass") or ""
    if (
        enabled != "1"
        or not url
        or not _valid_proxy_url(url)
        or not _valid_proxy_credential(user, is_user=True)
        or not _valid_proxy_credential(password)
    ):
        raise RequestProblem(400, "Bad Request", message)

    parts = urlsplit(url)
    authority = parts.netloc.rstrip("/")
    if user:
        auth = quote(user, safe="") + ":" + quote(password, safe="") + "@"
        authority = auth + authority
    return {"url": url, "request_url": f"{parts.scheme}://{authority}"}


def parse_proxy(headers) -> dict[str, str] | None:
    return _parse_proxy_headers(headers, "", "Invalid proxy setting.")


def parse_second_proxy(headers) -> dict[str, str] | None:
    """The optional second proxy is off unless the page sends the opt-in value."""
    return _parse_proxy_headers(
        headers, "Second-", "Invalid second proxy setting."
    )


def parse_local_filters(headers) -> dict[str, set[str]]:
    marker = _single_header(headers, "X-Trackport-Local-Filters")
    category_header = _single_header(headers, "X-Trackport-Allow-Categories")
    domain_value = _single_header(headers, "X-Trackport-Block-Domains")
    if marker is None and category_header is None and domain_value is None:
        return {"categories": set(LOCAL_FILTER_CATEGORIES), "blocked_domains": set()}
    if marker != "1" or category_header is None:
        raise RequestProblem(
            400, "Bad Request", "Invalid on-device filter settings."
        )
    # A missing blocked-domain header means no domain rules. WebView versions
    # can omit empty-valued headers, and no rules is the safe default there.
    domain_header = "" if domain_value is None else domain_value

    categories = [] if category_header == "" else category_header.split(",")
    if (
        len(categories) != len(set(categories))
        or any(category not in LOCAL_FILTER_CATEGORIES for category in categories)
    ):
        raise RequestProblem(
            400, "Bad Request", "Invalid on-device category settings."
        )

    if len(domain_header) > 2048:
        raise RequestProblem(
            400, "Bad Request", "On-device domain rules are too long."
        )
    blocked_domains = [] if domain_header == "" else domain_header.split(",")
    normalized_domains = [domain.lower().rstrip(".") for domain in blocked_domains]
    if (
        len(normalized_domains) > 50
        or len(normalized_domains) != len(set(normalized_domains))
        or any(not DOMAIN_NAME.fullmatch(domain) for domain in normalized_domains)
    ):
        raise RequestProblem(
            400, "Bad Request", "Invalid on-device blocked-domain settings."
        )
    return {
        "categories": set(categories),
        "blocked_domains": set(normalized_domains),
    }


def parse_backup_route(headers) -> bool:
    """The backup route is off unless the app sends the exact opt-in value."""
    value = _single_header(headers, "X-Trackport-Backup-Route")
    if value is None:
        return False
    if value != "direct":
        raise RequestProblem(400, "Bad Request", "Invalid backup route setting.")
    return True


def parse_cookies(headers) -> bool:
    """YouTube cookies are off unless the page sends the exact opt-in value."""
    value = _single_header(headers, "X-Trackport-Cookies")
    if value is None:
        return False
    if value != "on":
        raise RequestProblem(400, "Bad Request", "Invalid cookies setting.")
    return True


def _cookies_format_ok(data: bytes) -> bool:
    """Netscape cookies.txt: every cookie line has seven tab-separated fields."""
    if not data or b"\0" in data:
        return False
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    cookies = 0
    for line in text.splitlines():
        if not line or (line.startswith("#") and not line.startswith("#HttpOnly_")):
            continue
        if len(line.split("\t")) != 7:
            return False
        cookies += 1
    return cookies > 0


# The cookies file is sign-in data. It lives only for this server session, in
# the app-private cache directory, with owner-only permissions.
_cookies_lock = threading.Lock()
_cookies_path: Path | None = None


def _store_cookies(data: bytes, cache_dir: Path) -> None:
    global _cookies_path
    fd, path_string = tempfile.mkstemp(prefix="cookies-", suffix=".txt", dir=cache_dir)
    path = Path(path_string)
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(data)
        os.chmod(path, 0o600)
    except Exception:
        path.unlink(missing_ok=True)
        raise
    with _cookies_lock:
        old = _cookies_path
        _cookies_path = path
    if old is not None:
        old.unlink(missing_ok=True)


def _clear_cookies() -> None:
    global _cookies_path
    with _cookies_lock:
        old = _cookies_path
        _cookies_path = None
    if old is not None:
        old.unlink(missing_ok=True)


def _cookies_file(cookies_on: bool) -> Path | None:
    """Returns the stored cookies file only when the page opted in."""
    if not cookies_on:
        return None
    with _cookies_lock:
        path = _cookies_path
    if path is None or not path.is_file():
        raise RequestProblem(
            400,
            "Cookies Not Loaded",
            "The cookies file is not loaded. Choose the cookies file again.",
        )
    return path


# After the backup route works directly, the next few requests try the direct
# route first before they check the proxy again. This memory lasts for the
# current server session and is never used when the backup route is off.
ROUTE_SKIP_LIMIT = 4
_route_lock = threading.Lock()
_route_direct_skip = 0
_route_proxy_key = None
_route_proxy_known = False


def _take_direct_first() -> bool:
    global _route_direct_skip
    with _route_lock:
        if _route_direct_skip <= 0:
            return False
        _route_direct_skip -= 1
        return True


def _remember_route(direct_first: bool, direct: bool) -> None:
    global _route_direct_skip
    with _route_lock:
        if direct_first:
            if not direct:
                _route_direct_skip = 0
        elif direct:
            _route_direct_skip = ROUTE_SKIP_LIMIT


def _note_proxy_settings(proxy, second=None) -> None:
    """Forget the remembered direct route when the proxy settings change.

    Settings arrive on every request as headers. A new URL, new credentials,
    proxy off, proxy on again, or a new second proxy must all try the proxy
    first.
    """
    global _route_direct_skip, _route_proxy_key, _route_proxy_known
    key = (
        None
        if not proxy
        else (
            proxy.get("url"),
            proxy.get("request_url"),
            None if not second else (second.get("url"), second.get("request_url")),
        )
    )
    with _route_lock:
        if not _route_proxy_known or key != _route_proxy_key:
            _route_proxy_known = True
            _route_proxy_key = key
            _route_direct_skip = 0


def _reset_contingency_memory() -> None:
    """Forget the remembered client, route and proxy settings. Used by tests."""
    global _route_direct_skip, _youtube_client_hint
    global _route_proxy_key, _route_proxy_known
    with _route_lock:
        _route_direct_skip = 0
        _route_proxy_key = None
        _route_proxy_known = False
    with _youtube_client_lock:
        _youtube_client_hint = None
    _clear_cookies()


def _run_with_backup(proxy, backup, action, second=None):
    """Runs action(proxy) and returns (result, route).

    route is None when the first proxy worked (or no proxy is on), "second"
    when the optional second proxy worked, and "direct" when the direct
    backup route worked. When the first proxy fails, the request is tried
    through the second proxy if one is set, and then directly when the
    backup route is on. Local filters still apply to every try. After the
    direct retry works, the next few requests try the direct backup route
    first, then check the proxy again.
    """
    if not proxy:
        return action(None), None
    use_second = second if second and second != proxy else None
    direct_first = backup and _take_direct_first()
    direct_problem = None
    if direct_first:
        try:
            result = action(None)
        except RequestProblem as problem:
            if problem.status < 500:
                raise
            direct_problem = problem
        else:
            return result, "direct"
    try:
        result = action(proxy)
    except RequestProblem as problem:
        if problem.status < 500:
            raise
        second_problem = None
        if use_second is not None:
            try:
                result = action(use_second)
            except RequestProblem as second_failure:
                if second_failure.status < 500:
                    raise
                second_problem = second_failure
            else:
                _remember_route(direct_first, False)
                return result, "second"
        second_note = (
            ""
            if second_problem is None
            else " The second proxy also failed: " + second_problem.message
        )
        if not backup:
            raise RequestProblem(
                problem.status,
                problem.reason,
                problem.message
                + second_note
                + " Trackport did not connect directly.",
            ) from problem
        if direct_problem is not None:
            raise RequestProblem(
                problem.status,
                problem.reason,
                problem.message
                + second_note
                + " The direct backup route also failed: "
                + direct_problem.message,
            ) from direct_problem
        try:
            result = action(None)
        except RequestProblem as direct_failure:
            raise RequestProblem(
                problem.status,
                problem.reason,
                problem.message
                + second_note
                + " The direct backup route also failed: "
                + direct_failure.message,
            ) from direct_failure
        _remember_route(False, True)
        return result, "direct"
    _remember_route(direct_first, False)
    return result, None


def _require_category(filters: dict[str, set[str]], category: str) -> None:
    if category not in filters["categories"]:
        labels = {
            "catalog": "Catalog metadata",
            "youtube": "YouTube search and resolution",
            "audio": "Audio downloads",
        }
        raise RequestProblem(
            403,
            "Blocked by On-device Filter",
            f"{labels.get(category, 'This request')} is disabled in on-device filters.",
        )


def _is_domain_blocked(host: str, filters: dict[str, set[str]]) -> bool:
    normalized = host.lower().rstrip(".")
    return any(
        normalized == domain or normalized.endswith("." + domain)
        for domain in filters["blocked_domains"]
    )


def _require_host_allowed(host: str, filters: dict[str, set[str]]) -> None:
    if _is_domain_blocked(host, filters):
        safe_host = host[:253]
        raise RequestProblem(
            403,
            "Blocked by On-device Filter",
            f"The domain {safe_host} is blocked by an on-device rule.",
        )


def _require_domain_allowed(value: str, filters: dict[str, set[str]]) -> None:
    host = urlsplit(value).hostname
    if not host:
        raise RequestProblem(400, "Bad Request", "The destination has no valid domain.")
    _require_host_allowed(host, filters)


def _require_youtube_domains_allowed(filters: dict[str, set[str]]) -> None:
    for host in YOUTUBE_NETWORK_DOMAINS:
        _require_host_allowed(host, filters)


def _session(proxy: dict[str, str] | None) -> requests.Session:
    import requests

    session = requests.Session()
    session.trust_env = False
    session.headers.update({"User-Agent": "Trackport/Android"})
    if proxy:
        request_url = proxy["request_url"]
        session.proxies = {"http": request_url, "https": request_url}
    return session


def _fetch_to_file(
    value: str,
    proxy: dict[str, str] | None,
    cache_dir: Path,
    limit: int,
    timeout: int,
    headers: dict[str, str] | None = None,
    local_filters: dict[str, set[str]] | None = None,
) -> tuple[Path, int]:
    try:
        import requests
    except ImportError as error:
        raise RequestProblem(
            503,
            "Network Client Missing",
            "Trackport's on-device network client is unavailable. Reinstall the test app.",
        ) from error

    if not _clean_https_url(value):
        raise RequestProblem(
            400,
            "Bad Request",
            "Enter a valid direct HTTPS download URL, or use the Track link tab.",
        )

    filters = local_filters or {
        "categories": set(LOCAL_FILTER_CATEGORIES),
        "blocked_domains": set(),
    }
    session = _session(proxy)
    current = value
    response = None
    try:
        for redirects in range(7):
            _require_domain_allowed(current, filters)
            response = session.get(
                current,
                headers=headers or {},
                stream=True,
                allow_redirects=False,
                timeout=(12, timeout),
            )
            if response.status_code not in {301, 302, 303, 307, 308}:
                break
            location = response.headers.get("Location")
            response.close()
            response = None
            if not location or redirects == 6:
                raise RequestProblem(
                    502, "Incomplete Transfer", "The source did not return a complete download."
                )
            current = urljoin(current, location)
            if not _clean_https_url(current):
                raise RequestProblem(
                    502, "Incomplete Transfer", "The source did not return a complete download."
                )

        assert response is not None
        status = response.status_code
        if status in {401, 403}:
            raise RequestProblem(
                502, "Access Denied", "The source denied the download. Check the link and proxy."
            )
        if status in {404, 410}:
            raise RequestProblem(502, "Source Missing", "The download link is missing or expired.")
        if status == 206:
            raise RequestProblem(
                502, "Partial Source", "The source only returned a partial recording."
            )
        if status != 200:
            raise RequestProblem(
                502,
                "Incomplete Transfer",
                "The source did not return a complete download. Check the link and connection.",
            )

        length = response.headers.get("Content-Length")
        if length and int(length) > limit:
            raise RequestProblem(
                413,
                "Too Large",
                "This file exceeds the 256 MiB import limit."
                if limit == AUDIO_LIMIT
                else "The response is too large.",
            )

        cache_dir.mkdir(parents=True, exist_ok=True)
        fd, path_string = tempfile.mkstemp(prefix="trackport-", dir=cache_dir)
        path = Path(path_string)
        total = 0
        try:
            with os.fdopen(fd, "wb") as output:
                for chunk in response.iter_content(chunk_size=64 * 1024):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > limit:
                        raise RequestProblem(
                            413,
                            "Too Large",
                            "This file exceeds the 256 MiB import limit."
                            if limit == AUDIO_LIMIT
                            else "The response is too large.",
                        )
                    output.write(chunk)
            return path, status
        except Exception:
            path.unlink(missing_ok=True)
            raise
    except requests.RequestException:
        if proxy:
            raise RequestProblem(
                502,
                "Proxy Request Failed",
                "The request could not be completed through the configured proxy.",
            )
        raise RequestProblem(
            502,
            "Incomplete Transfer",
            "The source did not return a complete download. Check the link and connection.",
        )
    finally:
        if response is not None:
            response.close()
        session.close()


TOR_CHECK_URL = "https://check.torproject.org/api/ip"


def check_tor(
    proxy: dict[str, str] | None,
    cache_dir: Path,
    local_filters: dict[str, set[str]] | None = None,
) -> str:
    """Confirms that traffic sent through the configured proxy leaves
    through the Tor network. It never runs without a proxy, so a missing or
    broken Orbot connection fails instead of revealing the direct address."""
    if not proxy:
        raise RequestProblem(400, "Bad Request", "Turn on the Tor proxy first.")
    if urlsplit(proxy["url"]).scheme != "socks5h":
        raise RequestProblem(
            400,
            "Bad Request",
            "Use a socks5h:// proxy for Tor so site lookups also go through Tor.",
        )
    body = _read_small_response(
        TOR_CHECK_URL, proxy, cache_dir, 4096, local_filters=local_filters
    )
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise RequestProblem(502, "Bad Gateway", "The Tor check returned an unreadable reply.")
    if not isinstance(data, dict) or data.get("IsTor") is not True:
        raise RequestProblem(
            502,
            "Bad Gateway",
            "The proxy works, but traffic is not leaving through Tor.",
        )
    address = data.get("IP")
    if isinstance(address, str) and len(address) <= 64:
        return f"Tor confirmed · exit address {address}"
    return "Tor confirmed"


def _read_small_response(
    value: str,
    proxy: dict[str, str] | None,
    cache_dir: Path,
    limit: int = CATALOG_LIMIT,
    local_filters: dict[str, set[str]] | None = None,
) -> bytes:
    path, _ = _fetch_to_file(
        value, proxy, cache_dir, limit, 18, local_filters=local_filters
    )
    try:
        return path.read_bytes()
    finally:
        path.unlink(missing_ok=True)


# YouTube can refuse one player client with a sign-in or bot check while
# another client still works. Resolution tries these clients in order and
# stops at once on a proxy or network failure, where another client cannot
# help.
YOUTUBE_CLIENTS = ("android", "ios", "tv", "web_safari")
# Remember the client that last resolved a stream, so later tracks in the
# same server session start with it instead of repeating failed clients.
_youtube_client_lock = threading.Lock()
_youtube_client_hint: str | None = None


def _youtube_client_order() -> tuple[str, ...]:
    with _youtube_client_lock:
        hint = _youtube_client_hint
    if hint in YOUTUBE_CLIENTS:
        return (hint,) + tuple(client for client in YOUTUBE_CLIENTS if client != hint)
    return YOUTUBE_CLIENTS


def _remember_youtube_client(client: str) -> None:
    global _youtube_client_hint
    with _youtube_client_lock:
        _youtube_client_hint = client


YOUTUBE_NETWORK_ERRORS = (
    "timed out",
    "timeout",
    "connection refused",
    "connection reset",
    "unable to connect",
    "unable to download webpage",
    "tunnel connection failed",
    "proxyerror",
    "proxy error",
    "temporary failure in name resolution",
    "name or service not known",
    "getaddrinfo",
    "network",
    "remote end closed",
    "eof occurred",
    "ssl",
    "no route to host",
)


def _network_failure(detail: str) -> bool:
    """True when the yt-dlp error looks like a connection or proxy problem."""
    return any(phrase in detail for phrase in YOUTUBE_NETWORK_ERRORS)


def _yt_dlp_options(
    proxy: dict[str, str] | None,
    client: str = "android",
    cookies: Path | None = None,
) -> dict:
    options = {
        "quiet": True,
        "no_warnings": True,
        "ignoreconfig": True,
        "noplaylist": True,
        "socket_timeout": 15,
        "retries": 1,
        "extractor_retries": 1,
        "extractor_args": {"youtube": {"player_client": [client]}},
    }
    if proxy:
        options["proxy"] = proxy["request_url"]
    if cookies is not None:
        options["cookiefile"] = str(cookies)
    return options


def _uses_orbot_default_proxy(proxy: dict[str, str] | None) -> bool:
    if not proxy:
        return False
    try:
        parts = urlsplit(proxy.get("url", ""))
        return (
            parts.scheme == "socks5h"
            and (parts.hostname or "").lower() in {"127.0.0.1", "localhost", "::1"}
            and parts.port == 9050
        )
    except ValueError:
        return False


def search_youtube(
    query: str,
    proxy: dict[str, str] | None,
    local_filters: dict[str, set[str]] | None = None,
    cookies: Path | None = None,
) -> bytes:
    if not query or len(query) > 700 or any(ord(char) < 32 or ord(char) == 127 for char in query):
        raise RequestProblem(
            400, "Bad Request", "Enter a track title to search YouTube."
        )
    filters = local_filters or {
        "categories": set(LOCAL_FILTER_CATEGORIES),
        "blocked_domains": set(),
    }
    _require_category(filters, "youtube")
    _require_youtube_domains_allowed(filters)
    if proxy:
        _require_domain_allowed(proxy["url"], filters)
    try:
        from yt_dlp import YoutubeDL

        options = _yt_dlp_options(proxy, cookies=cookies)
        options.update({"extract_flat": True, "playlistend": 5})
        with YoutubeDL(options) as ytdlp:
            result = ytdlp.extract_info("ytsearch5:" + query, download=False)
        rows = []
        for entry in (result or {}).get("entries") or []:
            video_id = entry.get("id")
            title = entry.get("title")
            if not isinstance(video_id, str) or not YOUTUBE_ID.fullmatch(video_id):
                continue
            if not isinstance(title, str) or not title.strip():
                continue
            channel = entry.get("channel") or entry.get("uploader") or "Unknown channel"
            duration = entry.get("duration")
            rows.append(
                {
                    "id": video_id,
                    "title": title,
                    "channel": channel if isinstance(channel, str) else "Unknown channel",
                    "duration": duration if isinstance(duration, (int, float)) else None,
                }
            )
            if len(rows) == 5:
                break
        return "\n".join(json.dumps(row, ensure_ascii=False) for row in rows).encode("utf-8")
    except RequestProblem:
        raise
    except ImportError as error:
        raise RequestProblem(
            503,
            "yt-dlp Required",
            "yt-dlp is not available in this app. Rebuild or reinstall Trackport.",
        ) from error
    except Exception:
        message = (
            "YouTube search failed through the configured proxy."
            if proxy
            else "YouTube search failed. Check yt-dlp and the network connection."
        )
        raise RequestProblem(502, "YouTube Search Failed", message)


PLAYLIST_PAGE_LIMIT = 6 * 1024 * 1024
PLAYLIST_MAX_TRACKS = 5000
SPOTIFY_PLAYLIST = re.compile(
    r"^https://open\.spotify\.com/(?:intl-[a-z]{2}(?:-[A-Za-z]{2})?/)?playlist/"
    r"([A-Za-z0-9]{22})/?(?:\?[^#]*)?$"
)
APPLE_PLAYLIST = re.compile(
    r"^https://music\.apple\.com/([a-z]{2})/playlist/(?:[^/?#]{1,200}/)?"
    r"(pl\.(?:u-)?[A-Za-z0-9]{8,64})/?(?:\?[^#]*)?$"
)
YOUTUBE_PLAYLIST_HOSTS = {"www.youtube.com", "youtube.com", "m.youtube.com", "music.youtube.com"}
YOUTUBE_PLAYLIST_ID = re.compile(r"^[A-Za-z0-9_-]{10,64}$")
BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Mobile Safari/537.36",
    "Accept-Language": "en-US,en;q=0.8",
}


def playlist_link(value: str) -> tuple[str, str]:
    """Maps a public playlist link to (provider, id). Only exact shared
    playlist link forms are accepted; anything else is rejected."""
    if not _clean_https_url(value) or len(value) > 2048:
        raise RequestProblem(400, "Bad Request", "Paste a public playlist link.")
    match = SPOTIFY_PLAYLIST.fullmatch(value)
    if match:
        return "spotify", match.group(1)
    match = APPLE_PLAYLIST.fullmatch(value)
    if match:
        return "apple", f"{match.group(1)}/playlist/{match.group(2)}"
    parts = urlsplit(value)
    if (parts.hostname or "").lower() in YOUTUBE_PLAYLIST_HOSTS and parts.path in {
        "/playlist",
        "/watch",
    }:
        ids = parse_qs(parts.query).get("list") or []
        if len(ids) == 1 and YOUTUBE_PLAYLIST_ID.fullmatch(ids[0]):
            return "youtube", ids[0]
    raise RequestProblem(
        400,
        "Bad Request",
        "Paste a public Spotify, Apple Music or YouTube playlist link.",
    )


def _text(value) -> str:
    return value.strip()[:300] if isinstance(value, str) else ""


def _seconds(milliseconds) -> int:
    if isinstance(milliseconds, (int, float)) and 0 < milliseconds < 86_400_000:
        return round(milliseconds / 1000)
    return 0


def _embedded_json(page: bytes, pattern: str):
    match = re.search(pattern.encode(), page, re.S)
    if not match:
        raise ValueError("missing data")
    return json.loads(match.group(1).decode("utf-8"))


def _spotify_playlist(page: bytes) -> dict:
    data = _embedded_json(
        page, r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>'
    )
    entity = data["props"]["pageProps"]["state"]["data"]["entity"]
    tracks = []
    for item in entity.get("trackList") or []:
        title = _text(item.get("title"))
        if title:
            tracks.append(
                {
                    "title": title,
                    "artist": _text(item.get("subtitle")),
                    "album": "",
                    "duration": _seconds(item.get("duration")),
                }
            )
    return {"name": _text(entity.get("name")) or "Spotify playlist", "tracks": tracks}


def _apple_playlist(page: bytes) -> dict:
    data = _embedded_json(page, r'id="serialized-server-data"[^>]*>(.*?)</script>')
    sections = data["data"][0]["data"]["sections"]
    name, total, tracks = "", 0, []
    for section in sections:
        items = section.get("items") or []
        if section.get("itemKind") == "containerDetailHeaderLockup" and items:
            name = _text(items[0].get("title"))
            total = items[0].get("trackCount") if isinstance(items[0].get("trackCount"), int) else 0
        if section.get("itemKind") != "trackLockup":
            continue
        for item in items:
            title = _text(item.get("title"))
            if not title:
                continue
            artists = [_text(link.get("title")) for link in item.get("subtitleLinks") or []]
            albums = [_text(link.get("title")) for link in item.get("tertiaryLinks") or []]
            tracks.append(
                {
                    "title": title,
                    "artist": ", ".join(artist for artist in artists if artist),
                    "album": albums[0] if albums else "",
                    "duration": _seconds(item.get("duration")),
                }
            )
    return {"name": name or "Apple Music playlist", "tracks": tracks, "total": total}


def _youtube_playlist(playlist_id: str, proxy, filters, cookies=None) -> dict:
    _require_youtube_domains_allowed(filters)
    try:
        from yt_dlp import YoutubeDL

        options = _yt_dlp_options(proxy, cookies=cookies)
        options.update(
            {"extract_flat": True, "noplaylist": False, "playlistend": PLAYLIST_MAX_TRACKS}
        )
        with YoutubeDL(options) as ytdlp:
            result = ytdlp.extract_info(
                "https://www.youtube.com/playlist?list=" + playlist_id, download=False
            )
    except ImportError as error:
        raise RequestProblem(
            503,
            "yt-dlp Required",
            "yt-dlp is not available in this app. Rebuild or reinstall Trackport.",
        ) from error
    except Exception:
        raise RequestProblem(
            502,
            "Playlist Unavailable",
            "Could not read this YouTube playlist through the configured proxy."
            if proxy
            else "Could not read this YouTube playlist. Check that it is public.",
        )
    tracks = []
    for entry in (result or {}).get("entries") or []:
        title = _text(entry.get("title"))
        if not title or title in {"[Private video]", "[Deleted video]"}:
            continue
        video_id = entry.get("id")
        if not isinstance(video_id, str) or not YOUTUBE_ID.fullmatch(video_id):
            continue
        channel = _text(entry.get("channel") or entry.get("uploader"))
        duration = entry.get("duration")
        tracks.append(
            {
                "videoId": video_id,
                "title": title,
                "artist": channel,
                "album": "",
                "duration": round(duration) if isinstance(duration, (int, float)) and duration > 0 else 0,
            }
        )
    return {"name": _text((result or {}).get("title")) or "YouTube playlist", "tracks": tracks}


def read_playlist_link(
    value: str,
    proxy: dict[str, str] | None,
    cache_dir: Path,
    local_filters: dict[str, set[str]] | None = None,
    cookies_on: bool = False,
) -> bytes:
    """Reads track details (never audio) from a public playlist link. The
    request runs here, through the configured proxy, never in the page."""
    filters = local_filters or {
        "categories": set(LOCAL_FILTER_CATEGORIES),
        "blocked_domains": set(),
    }
    provider, ident = playlist_link(value)
    if proxy:
        _require_domain_allowed(proxy["url"], filters)
    if provider == "youtube":
        _require_category(filters, "youtube")
        result = _youtube_playlist(ident, proxy, filters, _cookies_file(cookies_on))
        label = "YouTube playlist link"
    else:
        _require_category(filters, "catalog")
        if provider == "spotify":
            page_url = "https://open.spotify.com/embed/playlist/" + ident
            label, parser = "Spotify playlist link", _spotify_playlist
        else:
            page_url = "https://music.apple.com/" + ident
            label, parser = "Apple Music playlist link", _apple_playlist
        path, _ = _fetch_to_file(
            page_url,
            proxy,
            cache_dir,
            PLAYLIST_PAGE_LIMIT,
            25,
            headers=BROWSER_HEADERS,
            local_filters=filters,
        )
        try:
            page = path.read_bytes()
        finally:
            path.unlink(missing_ok=True)
        try:
            result = parser(page)
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            raise RequestProblem(
                502,
                "Playlist Unreadable",
                "This playlist page could not be read. Check that the playlist is public; "
                "the provider may also have changed its page.",
            )
    tracks = result["tracks"][:PLAYLIST_MAX_TRACKS]
    if not tracks:
        raise RequestProblem(
            404, "Playlist Empty", "No tracks were found. Check that the playlist is public."
        )
    total = max(result.get("total") or 0, len(tracks))
    note = ""
    if total > len(tracks):
        note = f"The shared page lists {len(tracks)} of {total} tracks."
    elif provider != "youtube" and len(tracks) >= 100:
        note = "Shared pages list at most 100 tracks."
    if note:
        note += " Import a playlist file for the full list."
    payload = {
        "provider": label,
        "playlists": [{"name": result["name"], "tracks": tracks}],
        "total": total,
        "note": note,
    }
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def resolve_youtube(
    value: str,
    proxy: dict[str, str] | None,
    local_filters: dict[str, set[str]] | None = None,
    cookies: Path | None = None,
) -> tuple[str, dict[str, str]]:
    if not youtube_video_id(value):
        raise RequestProblem(400, "Bad Request", "Choose a valid YouTube match.")
    filters = local_filters or {
        "categories": set(LOCAL_FILTER_CATEGORIES),
        "blocked_domains": set(),
    }
    _require_category(filters, "youtube")
    _require_youtube_domains_allowed(filters)
    if proxy:
        _require_domain_allowed(proxy["url"], filters)
    try:
        from yt_dlp import YoutubeDL
    except ImportError as error:
        raise RequestProblem(
            503,
            "yt-dlp Required",
            "yt-dlp is not available in this app. Rebuild or reinstall Trackport.",
        ) from error
    info = None
    failed = True
    detail = ""
    for client in _youtube_client_order():
        try:
            with YoutubeDL(_yt_dlp_options(proxy, client, cookies)) as ytdlp:
                info = ytdlp.extract_info(value, download=False)
            _remember_youtube_client(client)
            failed = False
            break
        except Exception as error:
            detail = str(error).lower()
            if _network_failure(detail):
                break
    if failed:
        bot_check = any(
            phrase in detail
            for phrase in ("not a bot", "sign in", "please sign in", "login required")
        )
        cookie_hint = ""
        if bot_check:
            cookie_hint = (
                " The cookies file may be expired. Export a new cookies.txt file and retry."
                if cookies
                else " You can also load a cookies file from your browser in Output settings."
            )
        if _uses_orbot_default_proxy(proxy):
            if bot_check:
                message = (
                    "YouTube refused this request through Orbot/Tor with a sign-in or bot "
                    "check. Request a new Tor circuit in Orbot, or turn the proxy off and "
                    "retry." + cookie_hint
                )
            else:
                message = (
                    "YouTube could not resolve this audio stream through Orbot/Tor. "
                    "YouTube may refuse the current Tor exit. Try requesting a new Tor circuit "
                    "in Orbot, then retry."
                )
        elif proxy:
            if bot_check:
                message = (
                    "YouTube refused this request through the configured proxy with a "
                    "sign-in or bot check. Check the proxy or turn it off, then retry."
                    + cookie_hint
                )
            else:
                message = (
                    "YouTube stream resolution failed through the configured proxy."
                )
        elif bot_check:
            message = (
                "YouTube refused this request with a sign-in or bot check. "
                "Retry later or choose another result." + cookie_hint
            )
        else:
            message = "yt-dlp could not resolve this YouTube match. Choose another result or retry."
        raise RequestProblem(502, "YouTube Resolution Failed", message)
    stream_url = info.get("url") if info else None
    if not isinstance(stream_url, str) or not _clean_https_url(stream_url):
        raise RequestProblem(
            502, "Invalid Stream URL", "yt-dlp did not return a valid HTTPS audio stream."
        )
    _require_domain_allowed(stream_url, filters)
    stream_headers = info.get("http_headers") or {}
    return stream_url, {
        str(key): str(val)
        for key, val in stream_headers.items()
        if isinstance(key, str) and isinstance(val, str)
    }


def _make_handler(web_root: Path, cache_dir: Path):
    class TrackportHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, _format: str, *_args) -> None:
            return

        @property
        def expected_authority(self) -> str:
            return f"127.0.0.1:{self.server.server_port}"

        def _respond(
            self,
            status: int,
            reason: str,
            content_type: str,
            length: int,
            body=None,
            head: bool = False,
            route: str | None = None,
        ) -> None:
            self.send_response(status, reason)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(length))
            self.send_header("Connection", "close")
            if route:
                self.send_header("X-Trackport-Route", route)
            for name, value in SECURITY_HEADERS:
                self.send_header(name, value)
            self.end_headers()
            if head or body is None:
                return
            if isinstance(body, (bytes, bytearray)):
                self.wfile.write(body)
                return
            try:
                with body.open("rb") as source:
                    while chunk := source.read(64 * 1024):
                        self.wfile.write(chunk)
            finally:
                body.unlink(missing_ok=True)

        def _message(self, status: int, reason: str, text: str) -> None:
            body = text.encode("utf-8")
            self._respond(
                status, reason, "text/plain; charset=utf-8", len(body), body=body
            )

        def _check_host(self) -> None:
            host = _single_header(self.headers, "Host")
            if host != self.expected_authority:
                raise RequestProblem(
                    403, "Forbidden", "Use the address printed by Trackport."
                )

        def _static(self, head: bool = False) -> None:
            self._check_host()
            if "?" in self.path or "#" in self.path:
                raise RequestProblem(404, "Not Found", "This page could not be found.")
            path_part = self.path
            if path_part == "/":
                path_part = "/index.html"
            candidate = (web_root / path_part.lstrip("/")).resolve()
            if candidate != web_root and web_root not in candidate.parents:
                raise RequestProblem(403, "Forbidden", "Forbidden")
            if not candidate.is_file():
                raise RequestProblem(
                    404, "Not Found", "This page could not be found."
                )
            self._respond(
                200,
                "OK",
                STATIC_TYPES.get(candidate.suffix.lower(), "application/octet-stream"),
                candidate.stat().st_size,
                body=candidate,
                head=head,
            )

        def do_GET(self) -> None:
            try:
                self._static()
            except RequestProblem as problem:
                self._message(problem.status, problem.reason, problem.message)

        def do_HEAD(self) -> None:
            try:
                self._static(head=True)
            except RequestProblem as problem:
                self._message(problem.status, problem.reason, problem.message)

        def _read_body(
            self, maximum: int, too_large: str = "The request exceeds its size limit."
        ) -> bytes:
            if _single_header(self.headers, "Transfer-Encoding") is not None:
                raise RequestProblem(
                    400, "Bad Request", "A fixed request length is required."
                )
            length_text = _single_header(self.headers, "Content-Length")
            if not length_text or not length_text.isdigit():
                raise RequestProblem(
                    400, "Bad Request", "A fixed request length is required."
                )
            if len(length_text) > 10:
                raise RequestProblem(413, "Too Large", "The request is too large.")
            length = int(length_text)
            if length > maximum:
                raise RequestProblem(413, "Too Large", too_large)
            body = self.rfile.read(length)
            if len(body) != length:
                raise RequestProblem(
                    400, "Bad Request", "The request body was incomplete."
                )
            return body

        def _check_action(self) -> None:
            origin = _single_header(self.headers, "Origin")
            action = _single_header(self.headers, "X-Trackport")
            if (
                origin != f"http://{self.expected_authority}"
                or action != "1"
            ):
                raise RequestProblem(
                    403,
                    "Forbidden",
                    "Open the app in its original local tab.",
                )

        def _cookies(self) -> None:
            body = self._read_body(
                COOKIES_LIMIT,
                "The cookies file is too large. Use a file up to 256 KiB.",
            )
            if not body:
                _clear_cookies()
                self._message(200, "OK", "Cookies removed.")
                return
            if not _cookies_format_ok(body):
                raise RequestProblem(
                    400,
                    "Bad Request",
                    "The cookies file is not in Netscape cookies.txt format. "
                    "Export cookies from your browser as a cookies.txt file.",
                )
            _store_cookies(body, cache_dir)
            self._message(
                200,
                "OK",
                "Cookies file loaded. Trackport uses it for YouTube requests in this session.",
            )

        def do_POST(self) -> None:
            try:
                self._check_host()
                self._check_action()
                if self.path == "/api/export":
                    self._export()
                    return
                if self.path == "/api/cookies":
                    self._cookies()
                    return
                body = self._read_body(URL_LIMIT)
                if b"\0" in body:
                    raise RequestProblem(400, "Bad Request", "Invalid URL.")
                value = body.decode("utf-8", errors="strict")
                if self.path == "/api/quit":
                    _clear_cookies()
                    self._message(200, "OK", "Session ended.")
                    threading.Thread(target=self.server.shutdown, daemon=True).start()
                    return
                if self.path not in {
                    "/api/catalog",
                    "/api/proxy-test",
                    "/api/tor-check",
                    "/api/playlist-link",
                    "/api/youtube-search",
                    "/api/audio",
                }:
                    raise RequestProblem(404, "Not Found", "Unknown action.")
                proxy = parse_proxy(self.headers)
                second = parse_second_proxy(self.headers)
                backup = parse_backup_route(self.headers)
                local_filters = parse_local_filters(self.headers)
                cookies_on = parse_cookies(self.headers)
                _note_proxy_settings(proxy, second)
                if proxy:
                    _require_domain_allowed(proxy["url"], local_filters)
                if second:
                    _require_domain_allowed(second["url"], local_filters)

                if self.path == "/api/youtube-search":
                    cookies = _cookies_file(cookies_on)
                    result, route = _run_with_backup(
                        proxy,
                        backup,
                        lambda p: search_youtube(value, p, local_filters, cookies),
                        second,
                    )
                    self._respond(
                        200,
                        "OK",
                        "application/x-ndjson; charset=utf-8",
                        len(result),
                        body=result,
                        route=route,
                    )
                    return

                if self.path == "/api/proxy-test":
                    if not proxy:
                        raise RequestProblem(
                            400, "Bad Request", "Enable the proxy first."
                        )
                    if not valid_audio_url(value):
                        raise RequestProblem(
                            400, "Bad Request", "Enter a valid HTTPS test URL."
                        )
                    started = time.monotonic()
                    path, _ = _fetch_to_file(
                        value,
                        proxy,
                        cache_dir,
                        CATALOG_LIMIT,
                        18,
                        local_filters=local_filters,
                    )
                    path.unlink(missing_ok=True)
                    self._message(
                        200,
                        "OK",
                        f"Proxy OK · {round((time.monotonic() - started) * 1000)} ms",
                    )
                    return

                if self.path == "/api/playlist-link":
                    result, route = _run_with_backup(
                        proxy,
                        backup,
                        lambda p: read_playlist_link(
                            value, p, cache_dir, local_filters, cookies_on
                        ),
                        second,
                    )
                    self._respond(
                        200,
                        "OK",
                        "application/json; charset=utf-8",
                        len(result),
                        body=result,
                        route=route,
                    )
                    return

                if self.path == "/api/tor-check":
                    result = check_tor(proxy, cache_dir, local_filters)
                    self._message(200, "OK", result)
                    return

                if self.path == "/api/catalog":
                    _require_category(local_filters, "catalog")
                    if not valid_catalog_url(value):
                        raise RequestProblem(
                            400,
                            "Bad Request",
                            "Enter a valid catalog URL.",
                        )
                    result, route = _run_with_backup(
                        proxy,
                        backup,
                        lambda p: _read_small_response(
                            value,
                            p,
                            cache_dir,
                            local_filters=local_filters,
                        ),
                        second,
                    )
                    self._respond(
                        200,
                        "OK",
                        "application/json; charset=utf-8",
                        len(result),
                        body=result,
                        route=route,
                    )
                    return

                _require_category(local_filters, "audio")
                if youtube_video_id(value):
                    cookies = _cookies_file(cookies_on)

                    def fetch_audio(p):
                        stream_url, stream_headers = resolve_youtube(
                            value, p, local_filters, cookies
                        )
                        path, _ = _fetch_to_file(
                            stream_url,
                            p,
                            cache_dir,
                            AUDIO_LIMIT,
                            300,
                            stream_headers,
                            local_filters,
                        )
                        return path

                else:
                    if not valid_audio_url(value):
                        raise RequestProblem(
                            400,
                            "Bad Request",
                            "Enter a valid direct HTTPS download URL, or use the Track link tab.",
                        )

                    def fetch_audio(p):
                        path, _ = _fetch_to_file(
                            value,
                            p,
                            cache_dir,
                            AUDIO_LIMIT,
                            300,
                            None,
                            local_filters,
                        )
                        return path

                path, route = _run_with_backup(proxy, backup, fetch_audio, second)
                self._respond(
                    200,
                    "OK",
                    "application/octet-stream",
                    path.stat().st_size,
                    body=path,
                    route=route,
                )
            except RequestProblem as problem:
                self._message(problem.status, problem.reason, problem.message)
            except UnicodeDecodeError:
                self._message(400, "Bad Request", "Invalid URL.")
            except Exception:
                self._message(
                    502,
                    "Request Failed",
                    "The request could not be completed. Check the link and connection.",
                )

        def _export(self) -> None:
            if _single_header(self.headers, "Transfer-Encoding") is not None:
                raise RequestProblem(
                    400, "Bad Request", "A fixed request length is required."
                )
            length_text = _single_header(self.headers, "Content-Length")
            if not length_text or not length_text.isdigit() or len(length_text) > 10:
                raise RequestProblem(
                    400, "Bad Request", "A fixed request length is required."
                )
            length = int(length_text)
            if length > EXPORT_LIMIT:
                raise RequestProblem(
                    413, "Too Large", "This export exceeds the ZIP size limit."
                )
            export_dir = cache_dir / "exports"
            export_dir.mkdir(parents=True, exist_ok=True)
            fd, path_string = tempfile.mkstemp(prefix="export-", dir=export_dir)
            path = Path(path_string)
            remaining = length
            try:
                with os.fdopen(fd, "wb") as output:
                    while remaining:
                        chunk = self.rfile.read(min(64 * 1024, remaining))
                        if not chunk:
                            raise RequestProblem(
                                400, "Bad Request", "The export upload was incomplete."
                            )
                        output.write(chunk)
                        remaining -= len(chunk)
                export_id = path.name.removeprefix("export-")
                payload = export_id.encode("ascii")
                self._respond(
                    200,
                    "OK",
                    "text/plain; charset=utf-8",
                    len(payload),
                    body=payload,
                )
            except Exception:
                path.unlink(missing_ok=True)
                raise

        def handle_expect_100(self) -> bool:
            return True

    return TrackportHandler


def start_server(web_root: str, cache_dir: str) -> int:
    global _server
    with _server_lock:
        if _server is not None:
            return _server.server_port
        root = Path(web_root).resolve()
        cache = Path(cache_dir).resolve()
        if not (root / "index.html").is_file():
            raise RuntimeError("Trackport's packaged web files are missing.")
        cache.mkdir(parents=True, exist_ok=True)
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0), _make_handler(root, cache)
        )
        server.daemon_threads = True
        server.request_queue_size = 16
        thread = threading.Thread(
            target=server.serve_forever, name="TrackportLoopback", daemon=True
        )
        thread.start()
        _server = server
        return server.server_port


def stop_server() -> None:
    global _server
    with _server_lock:
        server = _server
        _server = None
    if server is not None:
        server.shutdown()
        server.server_close()
    _clear_cookies()
