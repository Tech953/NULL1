import email.message
import importlib.util
import json
import sys
import tempfile
import types
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


SERVER_PATH = (
    Path(__file__).parents[1]
    / "app"
    / "src"
    / "main"
    / "python"
    / "trackport_server.py"
)
spec = importlib.util.spec_from_file_location("trackport_server", SERVER_PATH)
server = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = server
spec.loader.exec_module(server)


class TrackportServerTests(unittest.TestCase):
    def setUp(self):
        server._reset_contingency_memory()

    def test_catalog_allowlist_is_exact(self):
        self.assertTrue(
            server.valid_catalog_url(
                "https://itunes.apple.com/lookup?id=123&country=us"
            )
        )
        self.assertTrue(
            server.valid_catalog_url(
                "https://open.spotify.com/oembed?url=https%3A%2F%2Fopen.spotify.com%2Ftrack%2Fabc"
            )
        )
        self.assertFalse(
            server.valid_catalog_url(
                "https://itunes.apple.com.example/lookup?id=123"
            )
        )
        self.assertFalse(server.valid_catalog_url("https://music.apple.com/song/123"))

    def test_direct_audio_urls_keep_drm_pages_blocked(self):
        self.assertTrue(server.valid_audio_url("https://artist.example/audio.mp3"))
        for url in (
            "https://open.spotify.com/track/abc",
            "https://music.apple.com/us/song/title/123",
            "https://itunes.apple.com/lookup?id=123",
            "http://artist.example/audio.mp3",
            "https://user:password@artist.example/audio.mp3",
        ):
            with self.subTest(url=url):
                self.assertFalse(server.valid_audio_url(url))

    def test_youtube_watch_url_requires_one_video_id(self):
        video_id = "AbCdEfGhI_1"
        self.assertEqual(
            server.youtube_video_id(
                f"https://www.youtube.com/watch?v={video_id}"
            ),
            video_id,
        )
        self.assertIsNone(
            server.youtube_video_id(
                f"https://www.youtube.com/watch?v={video_id}&list=playlist"
            )
        )
        self.assertIsNone(
            server.youtube_video_id("https://youtube.com/watch?v=AbCdEfGhI_1")
        )

    def test_proxy_authentication_is_encoded_for_both_clients(self):
        headers = email.message.Message()
        headers.add_header("X-Proxy-Enabled", "1")
        headers.add_header("X-Proxy-Url", "socks5h://proxy.example:1080/")
        headers.add_header("X-Proxy-User", "user@example")
        headers.add_header("X-Proxy-Pass", "p@ss:word")
        proxy = server.parse_proxy(headers)
        self.assertEqual(proxy["url"], "socks5h://proxy.example:1080/")
        self.assertEqual(
            proxy["request_url"],
            "socks5h://user%40example:p%40ss%3Aword@proxy.example:1080",
        )

    def test_bad_or_ambiguous_proxy_settings_fail_closed(self):
        missing = email.message.Message()
        self.assertIsNone(server.parse_proxy(missing))

        bad = email.message.Message()
        bad.add_header("X-Proxy-Enabled", "1")
        bad.add_header("X-Proxy-Url", "socks5://user@proxy.example:1080")
        with self.assertRaises(server.RequestProblem):
            server.parse_proxy(bad)

        duplicate = email.message.Message()
        duplicate.add_header("X-Proxy-Enabled", "1")
        duplicate.add_header("X-Proxy-Enabled", "0")
        with self.assertRaises(server.RequestProblem):
            server.parse_proxy(duplicate)

    def test_local_filter_settings_default_open_and_validate_categories_domains(self):
        self.assertEqual(
            server.parse_local_filters(email.message.Message()),
            {
                "categories": {"catalog", "youtube", "audio"},
                "blocked_domains": set(),
            },
        )

        headers = email.message.Message()
        headers.add_header("X-Trackport-Local-Filters", "1")
        headers.add_header("X-Trackport-Allow-Categories", "catalog,audio")
        headers.add_header("X-Trackport-Block-Domains", "Example.com,media.example.org")
        self.assertEqual(
            server.parse_local_filters(headers),
            {
                "categories": {"catalog", "audio"},
                "blocked_domains": {"example.com", "media.example.org"},
            },
        )

    def test_malformed_local_filter_settings_fail_closed(self):
        for categories, domains in (
            ("catalog,unknown", ""),
            ("catalog,catalog", ""),
            ("catalog", "https://example.com"),
            ("catalog", "*.example.com"),
        ):
            headers = email.message.Message()
            headers.add_header("X-Trackport-Local-Filters", "1")
            headers.add_header("X-Trackport-Allow-Categories", categories)
            headers.add_header("X-Trackport-Block-Domains", domains)
            with self.subTest(categories=categories, domains=domains):
                with self.assertRaises(server.RequestProblem):
                    server.parse_local_filters(headers)

        incomplete = email.message.Message()
        incomplete.add_header("X-Trackport-Allow-Categories", "catalog")
        with self.assertRaises(server.RequestProblem):
            server.parse_local_filters(incomplete)

        empty_categories = email.message.Message()
        empty_categories.add_header("X-Trackport-Local-Filters", "1")
        empty_categories.add_header("X-Trackport-Allow-Categories", "catalog,unknown")
        with self.assertRaises(server.RequestProblem):
            server.parse_local_filters(empty_categories)

    def test_local_filter_domain_header_may_be_omitted(self):
        headers = email.message.Message()
        headers.add_header("X-Trackport-Local-Filters", "1")
        headers.add_header("X-Trackport-Allow-Categories", "catalog,audio")
        self.assertEqual(
            server.parse_local_filters(headers),
            {"categories": {"catalog", "audio"}, "blocked_domains": set()},
        )
        without_marker = email.message.Message()
        without_marker.add_header("X-Trackport-Block-Domains", "example.com")
        with self.assertRaises(server.RequestProblem):
            server.parse_local_filters(without_marker)

    def test_domain_filter_blocks_exact_host_and_subdomains_only(self):
        filters = {
            "categories": {"catalog", "youtube", "audio"},
            "blocked_domains": {"example.com"},
        }
        for url in (
            "https://example.com/audio.mp3",
            "https://cdn.example.com/audio.mp3",
        ):
            with self.subTest(url=url):
                with self.assertRaises(server.RequestProblem):
                    server._require_domain_allowed(url, filters)
        server._require_domain_allowed("https://notexample.com/audio.mp3", filters)

    def test_blocked_redirect_is_stopped_before_following_it(self):
        class Response:
            status_code = 302
            headers = {"Location": "https://blocked.example/audio.mp3"}

            def close(self):
                pass

        class FakeSession:
            calls = 0
            headers = {}
            proxies = {}
            trust_env = True

            def get(self, *_args, **_kwargs):
                self.calls += 1
                return Response()

            def close(self):
                pass

        session = FakeSession()
        fake_requests = types.ModuleType("requests")
        fake_requests.Session = lambda: session
        fake_requests.RequestException = OSError
        filters = {
            "categories": {"catalog", "youtube", "audio"},
            "blocked_domains": {"blocked.example"},
        }
        with tempfile.TemporaryDirectory() as cache:
            with patch.dict(sys.modules, {"requests": fake_requests}):
                with self.assertRaises(server.RequestProblem) as error:
                    server._fetch_to_file(
                        "https://start.example/audio.mp3",
                        None,
                        Path(cache),
                        server.AUDIO_LIMIT,
                        18,
                        local_filters=filters,
                    )
        self.assertEqual(session.calls, 1)
        self.assertIn("blocked by an on-device rule", error.exception.message)

    def test_youtube_filters_block_before_extractor_network(self):
        category_filters = {
            "categories": {"catalog", "audio"},
            "blocked_domains": set(),
        }
        with self.assertRaises(server.RequestProblem) as category_error:
            server.search_youtube("track title", None, category_filters)
        self.assertIn("disabled in on-device filters", category_error.exception.message)

        domain_filters = {
            "categories": {"catalog", "youtube", "audio"},
            "blocked_domains": {"googlevideo.com"},
        }
        with self.assertRaises(server.RequestProblem) as domain_error:
            server.search_youtube("track title", None, domain_filters)
        self.assertIn("googlevideo.com", domain_error.exception.message)

    def test_python_requests_session_does_not_use_environment_fallback(self):
        class FakeSession:
            def __init__(self):
                self.trust_env = True
                self.headers = {}
                self.proxies = {}

        fake_requests = SimpleNamespace(Session=FakeSession)
        proxy = {
            "url": "http://proxy.example:8080",
            "request_url": "http://user:pass@proxy.example:8080",
        }
        with patch.dict(sys.modules, {"requests": fake_requests}):
            session = server._session(proxy)
        self.assertFalse(session.trust_env)
        self.assertEqual(
            session.proxies,
            {
                "http": "http://user:pass@proxy.example:8080",
                "https": "http://user:pass@proxy.example:8080",
            },
        )

    def test_failed_proxy_fetch_never_retries_without_the_proxy(self):
        class ProxyFailure(Exception):
            pass

        class FailedSession:
            calls = 0

            def __init__(self):
                self.trust_env = True
                self.headers = {}
                self.proxies = {}

            def get(self, *_args, **_kwargs):
                self.calls += 1
                raise ProxyFailure("proxy unavailable")

            def close(self):
                pass

        session = FailedSession()
        fake_requests = types.ModuleType("requests")
        fake_requests.Session = lambda: session
        fake_requests.RequestException = ProxyFailure
        proxy = {
            "url": "http://proxy.example:8080",
            "request_url": "http://proxy.example:8080",
        }
        with tempfile.TemporaryDirectory() as cache:
            with patch.dict(sys.modules, {"requests": fake_requests}):
                with self.assertRaises(server.RequestProblem) as error:
                    server._run_with_backup(
                        proxy,
                        False,
                        lambda p: server._fetch_to_file(
                            "https://artist.example/audio.mp3",
                            p,
                            Path(cache),
                            server.AUDIO_LIMIT,
                            18,
                        ),
                    )
        self.assertEqual(session.calls, 1)
        self.assertIn("configured proxy", error.exception.message)
        self.assertIn("did not connect directly", error.exception.message)

    def test_ytdlp_receives_the_same_proxy_configuration(self):
        options = server._yt_dlp_options(
            {
                "url": "socks5h://proxy.example:1080",
                "request_url": "socks5h://user:pass@proxy.example:1080",
            }
        )
        self.assertEqual(
            options["proxy"], "socks5h://user:pass@proxy.example:1080"
        )
        self.assertEqual(
            options["extractor_args"]["youtube"]["player_client"], ["android"]
        )
        self.assertEqual(
            server._yt_dlp_options(None, "ios")["extractor_args"]["youtube"][
                "player_client"
            ],
            ["ios"],
        )
        self.assertTrue(options["ignoreconfig"])
        self.assertTrue(options["noplaylist"])

    def test_youtube_resolution_tries_other_clients_after_client_error(self):
        seen_clients = []

        class ClientYtDlp:
            def __init__(self, options):
                self.client = options["extractor_args"]["youtube"][
                    "player_client"
                ][0]
                seen_clients.append(self.client)

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def extract_info(self, *_args, **_kwargs):
                if self.client == "android":
                    raise RuntimeError(
                        "ERROR: [youtube] abcdefghijk: Sign in to confirm you are not a bot."
                    )
                return {
                    "url": "https://stream.example/audio",
                    "http_headers": {"User-Agent": "x"},
                }

        fake_ytdlp = types.ModuleType("yt_dlp")
        fake_ytdlp.YoutubeDL = ClientYtDlp
        with patch.dict(sys.modules, {"yt_dlp": fake_ytdlp}):
            stream, headers = server.resolve_youtube(
                "https://www.youtube.com/watch?v=abcdefghijk", None
            )
        self.assertEqual(stream, "https://stream.example/audio")
        self.assertEqual(headers, {"User-Agent": "x"})
        self.assertEqual(seen_clients, ["android", "ios"])

    def test_youtube_resolution_stops_client_fallback_on_proxy_error(self):
        seen_clients = []

        class ProxyFailYtDlp:
            def __init__(self, options):
                seen_clients.append(
                    options["extractor_args"]["youtube"]["player_client"][0]
                )

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def extract_info(self, *_args, **_kwargs):
                raise RuntimeError(
                    "ERROR: Unable to connect to proxy: Connection refused"
                )

        fake_ytdlp = types.ModuleType("yt_dlp")
        fake_ytdlp.YoutubeDL = ProxyFailYtDlp
        proxy = {
            "url": "http://proxy.example:8080",
            "request_url": "http://proxy.example:8080",
        }
        with patch.dict(sys.modules, {"yt_dlp": fake_ytdlp}):
            with self.assertRaises(server.RequestProblem) as error:
                server._run_with_backup(
                    proxy,
                    False,
                    lambda p: server.resolve_youtube(
                        "https://www.youtube.com/watch?v=abcdefghijk", p
                    ),
                )
        self.assertEqual(seen_clients, ["android"])
        self.assertIn("did not connect directly", error.exception.message)

    def test_youtube_resolution_starts_with_last_working_client(self):
        seen_clients = []

        class LastClientYtDlp:
            def __init__(self, options):
                self.client = options["extractor_args"]["youtube"][
                    "player_client"
                ][0]
                seen_clients.append(self.client)

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def extract_info(self, *_args, **_kwargs):
                if self.client != "ios":
                    raise RuntimeError(
                        "ERROR: [youtube] abcdefghijk: Sign in to confirm you are not a bot."
                    )
                return {
                    "url": "https://stream.example/audio",
                    "http_headers": {},
                }

        fake_ytdlp = types.ModuleType("yt_dlp")
        fake_ytdlp.YoutubeDL = LastClientYtDlp
        with patch.dict(sys.modules, {"yt_dlp": fake_ytdlp}):
            server.resolve_youtube(
                "https://www.youtube.com/watch?v=abcdefghijk", None
            )
            self.assertEqual(seen_clients, ["android", "ios"])
            seen_clients.clear()
            server.resolve_youtube(
                "https://www.youtube.com/watch?v=abcdefghijk", None
            )
        self.assertEqual(seen_clients, ["ios"])

    def test_youtube_search_failure_with_proxy_does_not_fall_back(self):
        seen_options = []

        class FailingYtDlp:
            def __init__(self, options):
                seen_options.append(options)

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def extract_info(self, *_args, **_kwargs):
                raise RuntimeError("network failure")

        fake_ytdlp = types.ModuleType("yt_dlp")
        fake_ytdlp.YoutubeDL = FailingYtDlp
        proxy = {
            "url": "socks5h://proxy.example:1080",
            "request_url": "socks5h://proxy.example:1080",
        }
        with patch.dict(sys.modules, {"yt_dlp": fake_ytdlp}):
            with self.assertRaises(server.RequestProblem) as error:
                server._run_with_backup(
                    proxy,
                    False,
                    lambda p: server.search_youtube("track title artist", p),
                )
        self.assertEqual(len(seen_options), 1)
        self.assertEqual(seen_options[0]["proxy"], proxy["request_url"])
        self.assertIn("configured proxy", error.exception.message)
        self.assertIn("did not connect directly", error.exception.message)

    def test_youtube_resolution_error_explains_orbot_exit_failure(self):
        class FailingYtDlp:
            def __init__(self, _options):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def extract_info(self, *_args, **_kwargs):
                raise RuntimeError("unavailable")

        fake_ytdlp = types.ModuleType("yt_dlp")
        fake_ytdlp.YoutubeDL = FailingYtDlp
        proxy = {
            "url": "socks5h://127.0.0.1:9050",
            "request_url": "socks5h://127.0.0.1:9050",
        }
        with patch.dict(sys.modules, {"yt_dlp": fake_ytdlp}):
            with self.assertRaises(server.RequestProblem) as error:
                server._run_with_backup(
                    proxy,
                    False,
                    lambda p: server.resolve_youtube(
                        "https://www.youtube.com/watch?v=abcdefghijk", p
                    ),
                )
        self.assertIn("Orbot/Tor", error.exception.message)
        self.assertIn("new Tor circuit", error.exception.message)
        self.assertIn("did not connect directly", error.exception.message)

    def test_youtube_bot_check_error_is_explained(self):
        class BotCheckYtDlp:
            def __init__(self, _options):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def extract_info(self, *_args, **_kwargs):
                raise RuntimeError(
                    "ERROR: [youtube] abcdefghijk: Sign in to confirm you are not a bot."
                )

        fake_ytdlp = types.ModuleType("yt_dlp")
        fake_ytdlp.YoutubeDL = BotCheckYtDlp
        proxies = (
            None,
            {
                "url": "socks5h://127.0.0.1:9050",
                "request_url": "socks5h://127.0.0.1:9050",
            },
            {
                "url": "http://proxy.example:8080",
                "request_url": "http://proxy.example:8080",
            },
        )
        with patch.dict(sys.modules, {"yt_dlp": fake_ytdlp}):
            for proxy in proxies:
                with self.subTest(proxy=proxy):
                    with self.assertRaises(server.RequestProblem) as error:
                        server._run_with_backup(
                            proxy,
                            False,
                            lambda p: server.resolve_youtube(
                                "https://www.youtube.com/watch?v=abcdefghijk", p
                            ),
                        )
                    self.assertIn("sign-in or bot check", error.exception.message)
                    if proxy:
                        self.assertIn(
                            "did not connect directly", error.exception.message
                        )

    def test_non_orbot_proxy_keeps_generic_resolution_error(self):
        class FailingYtDlp:
            def __init__(self, _options):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def extract_info(self, *_args, **_kwargs):
                raise RuntimeError("unavailable")

        fake_ytdlp = types.ModuleType("yt_dlp")
        fake_ytdlp.YoutubeDL = FailingYtDlp
        proxy = {
            "url": "socks5h://proxy.example:1080",
            "request_url": "socks5h://proxy.example:1080",
        }
        with patch.dict(sys.modules, {"yt_dlp": fake_ytdlp}):
            with self.assertRaises(server.RequestProblem) as error:
                server._run_with_backup(
                    proxy,
                    False,
                    lambda p: server.resolve_youtube(
                        "https://www.youtube.com/watch?v=abcdefghijk", p
                    ),
                )
        self.assertIn("configured proxy", error.exception.message)
        self.assertIn("did not connect directly", error.exception.message)
        self.assertNotIn("Orbot/Tor", error.exception.message)

    def test_backup_route_header_is_validated(self):
        self.assertFalse(server.parse_backup_route(email.message.Message()))
        headers = email.message.Message()
        headers.add_header("X-Trackport-Backup-Route", "direct")
        self.assertTrue(server.parse_backup_route(headers))
        bad = email.message.Message()
        bad.add_header("X-Trackport-Backup-Route", "yes")
        with self.assertRaises(server.RequestProblem) as error:
            server.parse_backup_route(bad)
        self.assertEqual(error.exception.status, 400)

    def test_backup_route_retries_once_direct_and_reports_it(self):
        calls = []
        proxy = {
            "url": "socks5h://127.0.0.1:9050",
            "request_url": "socks5h://127.0.0.1:9050",
        }

        def action(p):
            calls.append(p)
            if p:
                raise server.RequestProblem(502, "Blocked", "Blocked through the proxy.")
            return "ok"

        result, direct = server._run_with_backup(proxy, True, action)
        self.assertEqual(result, "ok")
        self.assertTrue(direct)
        self.assertEqual(len(calls), 2)
        self.assertIsNone(calls[1])

    def test_backup_route_keeps_client_errors_and_explains_double_failure(self):
        proxy = {
            "url": "http://proxy.example:8080",
            "request_url": "http://proxy.example:8080",
        }
        calls = []

        def bad_request(p):
            calls.append(p)
            raise server.RequestProblem(400, "Bad Request", "Bad input.")

        with self.assertRaises(server.RequestProblem) as error:
            server._run_with_backup(proxy, True, bad_request)
        self.assertEqual(len(calls), 1)
        self.assertEqual(error.exception.status, 400)

        def always_blocked(p):
            if p:
                raise server.RequestProblem(502, "Blocked", "Blocked through the proxy.")
            raise server.RequestProblem(502, "Blocked", "Blocked directly.")

        with self.assertRaises(server.RequestProblem) as error:
            server._run_with_backup(proxy, True, always_blocked)
        self.assertIn("Blocked through the proxy.", error.exception.message)
        self.assertIn(
            "direct backup route also failed: Blocked directly.",
            error.exception.message,
        )

    def test_backup_route_remembers_direct_success_for_a_few_requests(self):
        proxy = {
            "url": "socks5h://127.0.0.1:9050",
            "request_url": "socks5h://127.0.0.1:9050",
        }
        calls = []

        def proxy_blocked(p):
            calls.append(p is not None)
            if p:
                raise server.RequestProblem(
                    502, "Blocked", "Blocked through the proxy."
                )
            return "ok"

        result, direct = server._run_with_backup(proxy, True, proxy_blocked)
        self.assertEqual(result, "ok")
        self.assertTrue(direct)
        self.assertEqual(calls, [True, False])

        for _ in range(server.ROUTE_SKIP_LIMIT):
            calls.clear()
            result, direct = server._run_with_backup(proxy, True, proxy_blocked)
            self.assertTrue(direct)
            self.assertEqual(calls, [False])
        calls.clear()
        result, direct = server._run_with_backup(proxy, True, proxy_blocked)
        self.assertTrue(direct)
        self.assertEqual(calls, [True, False])

    def test_route_memory_is_ignored_without_backup_and_clears_when_proxy_works(
        self,
    ):
        proxy = {
            "url": "socks5h://127.0.0.1:9050",
            "request_url": "socks5h://127.0.0.1:9050",
        }
        calls = []

        def direct_only_ok(p):
            calls.append(p is not None)
            if p:
                raise server.RequestProblem(
                    502, "Blocked", "Blocked through the proxy."
                )
            return "ok"

        server._run_with_backup(proxy, True, direct_only_ok)

        calls.clear()

        def proxy_only_fails(p):
            calls.append(p is not None)
            raise server.RequestProblem(502, "Blocked", "Blocked through the proxy.")

        with self.assertRaises(server.RequestProblem) as error:
            server._run_with_backup(proxy, False, proxy_only_fails)
        self.assertEqual(calls, [True])
        self.assertIn("did not connect directly", error.exception.message)

        calls.clear()

        def direct_fails_proxy_ok(p):
            calls.append(p is not None)
            if p is None:
                raise server.RequestProblem(502, "Blocked", "Blocked directly.")
            return "ok"

        result, direct = server._run_with_backup(proxy, True, direct_fails_proxy_ok)
        self.assertEqual(result, "ok")
        self.assertFalse(direct)
        self.assertEqual(calls, [False, True])

        calls.clear()
        result, direct = server._run_with_backup(proxy, True, direct_only_ok)
        self.assertTrue(direct)
        self.assertEqual(calls, [True, False])

    def test_changed_proxy_settings_forget_the_direct_route(self):
        proxy_a = {
            "url": "socks5h://127.0.0.1:9050",
            "request_url": "socks5h://127.0.0.1:9050",
        }
        proxy_b = {
            "url": "socks5h://127.0.0.1:9150",
            "request_url": "socks5h://127.0.0.1:9150",
        }
        proxy_auth = {
            "url": proxy_a["url"],
            "request_url": "socks5h://user:secret@127.0.0.1:9050",
        }
        calls = []

        def proxy_blocked(p):
            calls.append(p is not None)
            if p:
                raise server.RequestProblem(
                    502, "Blocked", "Blocked through the proxy."
                )
            return "ok"

        def try_route(proxy):
            calls.clear()
            result, direct = server._run_with_backup(proxy, True, proxy_blocked)
            self.assertEqual(result, "ok")
            self.assertTrue(direct)
            return list(calls)

        server._note_proxy_settings(proxy_a)
        self.assertEqual(try_route(proxy_a), [True, False])

        # Same settings keep the remembered direct route.
        server._note_proxy_settings(proxy_a)
        self.assertEqual(try_route(proxy_a), [False])

        # A new proxy URL must be tried first.
        server._note_proxy_settings(proxy_b)
        self.assertEqual(try_route(proxy_b), [True, False])

        # New credentials for the same URL must be tried first.
        server._note_proxy_settings(proxy_auth)
        self.assertEqual(try_route(proxy_auth), [True, False])

        # Turning the proxy off clears the memory, so turning it on again
        # tries the proxy first.
        server._note_proxy_settings(None)
        self.assertEqual(server._route_direct_skip, 0)
        server._note_proxy_settings(proxy_auth)
        self.assertEqual(try_route(proxy_auth), [True, False])

    SECOND_PROXY = {
        "url": "http://second.example:8080",
        "request_url": "http://second.example:8080",
    }

    def test_second_proxy_header_is_validated(self):
        self.assertIsNone(server.parse_second_proxy(email.message.Message()))
        headers = email.message.Message()
        headers.add_header("X-Proxy-Second-Enabled", "1")
        headers.add_header("X-Proxy-Second-Url", "http://second.example:8080")
        headers.add_header("X-Proxy-Second-User", "user@example")
        headers.add_header("X-Proxy-Second-Pass", "p@ss:word")
        self.assertEqual(
            server.parse_second_proxy(headers),
            {
                "url": "http://second.example:8080",
                "request_url": "http://user%40example:p%40ss%3Aword@second.example:8080",
            },
        )
        for header, value in (
            ("X-Proxy-Second-Enabled", "yes"),
            ("X-Proxy-Second-Url", "http://user@second.example:8080"),
            ("X-Proxy-Second-Url", "http://second.example:8080/path"),
        ):
            bad = email.message.Message()
            bad.add_header("X-Proxy-Second-Enabled", "1")
            bad.add_header("X-Proxy-Second-Url", "http://second.example:8080")
            if bad.get(header):
                bad.replace_header(header, value)
            else:
                bad.add_header(header, value)
            with self.subTest(header=header, value=value):
                with self.assertRaises(server.RequestProblem) as error:
                    server.parse_second_proxy(bad)
                self.assertEqual(error.exception.status, 400)

    def test_second_proxy_is_tried_after_the_first_proxy_and_before_direct(self):
        proxy = {
            "url": "http://first.example:8080",
            "request_url": "http://first.example:8080",
        }
        second = self.SECOND_PROXY
        calls = []

        def first_broken(p):
            calls.append(None if p is None else p["url"])
            if p is not None and p["url"] == proxy["url"]:
                raise server.RequestProblem(
                    502, "Blocked", "Blocked through the first proxy."
                )
            return "ok"

        result, route = server._run_with_backup(proxy, False, first_broken, second)
        self.assertEqual(result, "ok")
        self.assertEqual(route, "second")
        self.assertEqual(calls, [proxy["url"], second["url"]])

        # Direct is not used when the second proxy works, even with backup on.
        calls.clear()
        result, route = server._run_with_backup(proxy, True, first_broken, second)
        self.assertEqual(route, "second")
        self.assertEqual(calls, [proxy["url"], second["url"]])

        def both_broken(p):
            calls.append(None if p is None else p["url"])
            if p is not None:
                raise server.RequestProblem(502, "Blocked", "Blocked through a proxy.")
            return "ok"

        # Both proxies fail, backup on: direct is the last try.
        calls.clear()
        result, route = server._run_with_backup(proxy, True, both_broken, second)
        self.assertEqual(result, "ok")
        self.assertEqual(route, "direct")
        self.assertEqual(calls, [proxy["url"], second["url"], None])

        # Both proxies fail, backup off: error and no direct try.
        calls.clear()
        with self.assertRaises(server.RequestProblem) as error:
            server._run_with_backup(proxy, False, both_broken, second)
        self.assertEqual(calls, [proxy["url"], second["url"]])
        self.assertIn("second proxy also failed", error.exception.message)
        self.assertIn("did not connect directly", error.exception.message)

        # A client error on the first proxy is not retried through the second.
        calls.clear()

        def bad_input(p):
            calls.append(p)
            raise server.RequestProblem(400, "Bad Request", "Bad input.")

        with self.assertRaises(server.RequestProblem):
            server._run_with_backup(proxy, True, bad_input, second)
        self.assertEqual(len(calls), 1)

        # An identical second proxy is not tried twice.
        calls.clear()
        with self.assertRaises(server.RequestProblem):
            server._run_with_backup(proxy, False, both_broken, dict(proxy))
        self.assertEqual(calls, [proxy["url"]])

    def test_route_memory_and_changed_second_proxy(self):
        proxy = {
            "url": "http://first.example:8080",
            "request_url": "http://first.example:8080",
        }
        second = self.SECOND_PROXY
        second_b = {
            "url": "http://other.example:8080",
            "request_url": "http://other.example:8080",
        }
        calls = []
        phase = {"second_ok": False, "direct_ok": True}

        def action(p):
            calls.append(None if p is None else p["url"])
            if p is not None and p["url"] == proxy["url"]:
                raise server.RequestProblem(
                    502, "Blocked", "Blocked through the first proxy."
                )
            if p is not None and not phase["second_ok"]:
                raise server.RequestProblem(
                    502, "Blocked", "Blocked through the second proxy."
                )
            if p is None and not phase["direct_ok"]:
                raise server.RequestProblem(502, "Blocked", "Blocked directly.")
            return "ok"

        # First request: both proxies fail and the direct route works.
        result, route = server._run_with_backup(proxy, True, action, second)
        self.assertEqual(route, "direct")
        self.assertEqual(calls, [proxy["url"], second["url"], None])
        self.assertEqual(server._route_direct_skip, server.ROUTE_SKIP_LIMIT)

        # Next request: direct first fails, then the first proxy fails and
        # the second proxy works. That clears the direct-first memory.
        calls.clear()
        phase["second_ok"] = True
        phase["direct_ok"] = False
        result, route = server._run_with_backup(proxy, True, action, second)
        self.assertEqual(route, "second")
        self.assertEqual(calls, [None, proxy["url"], second["url"]])
        self.assertEqual(server._route_direct_skip, 0)

        # The proxy is tried first again, and the second proxy is not needed.
        calls.clear()

        def second_only_ok(p):
            calls.append(None if p is None else p["url"])
            if p is not None and p["url"] == proxy["url"]:
                raise server.RequestProblem(
                    502, "Blocked", "Blocked through the first proxy."
                )
            return "ok"

        result, route = server._run_with_backup(proxy, True, second_only_ok, second)
        self.assertEqual(route, "second")
        self.assertEqual(calls, [proxy["url"], second["url"]])

        # A change to the second proxy clears a remembered direct route.
        calls.clear()

        def direct_ok(p):
            calls.append(p is not None)
            if p:
                raise server.RequestProblem(
                    502, "Blocked", "Blocked through the first proxy."
                )
            return "ok"

        server._note_proxy_settings(proxy, second)
        calls.clear()
        server._run_with_backup(proxy, True, direct_ok, second)
        self.assertEqual(server._route_direct_skip, server.ROUTE_SKIP_LIMIT)
        server._note_proxy_settings(proxy, second)
        self.assertEqual(server._route_direct_skip, server.ROUTE_SKIP_LIMIT)
        server._note_proxy_settings(proxy, second_b)
        self.assertEqual(server._route_direct_skip, 0)

    def test_loopback_routes_youtube_search_through_second_proxy(self):
        seen = []

        class FakeYDL:
            def __init__(self, options):
                self.options = options

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def extract_info(self, *_args, **_kwargs):
                seen.append(self.options.get("proxy"))
                if self.options.get("proxy") == "http://first.example:8080":
                    raise RuntimeError("blocked")
                return {"entries": [{"id": "abcdefghijk", "title": "Song"}]}

        fake_ytdlp = types.ModuleType("yt_dlp")
        fake_ytdlp.YoutubeDL = FakeYDL
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as cache:
            web_root = Path(root)
            (web_root / "index.html").write_text("<!doctype html><title>Trackport</title>")
            port = server.start_server(str(web_root), cache)
            try:
                with patch.dict(sys.modules, {"yt_dlp": fake_ytdlp}):
                    request = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/youtube-search",
                        data=b"song",
                        method="POST",
                        headers={
                            "Origin": f"http://127.0.0.1:{port}",
                            "X-Trackport": "1",
                            "Content-Type": "text/plain",
                            "X-Proxy-Enabled": "1",
                            "X-Proxy-Url": "http://first.example:8080",
                            "X-Proxy-Second-Enabled": "1",
                            "X-Proxy-Second-Url": "http://second.example:8080",
                        },
                    )
                    with urllib.request.urlopen(request, timeout=5) as response:
                        self.assertEqual(response.status, 200)
                        self.assertEqual(response.headers["X-Trackport-Route"], "second")
                        self.assertIn(b"abcdefghijk", response.read())
                self.assertEqual(
                    seen, ["http://first.example:8080", "http://second.example:8080"]
                )
            finally:
                server.stop_server()

    def test_youtube_search_uses_backup_route_when_enabled(self):
        seen = []

        class BackupYtDlp:
            def __init__(self, options):
                seen.append(options)
                self.proxy = options.get("proxy")

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def extract_info(self, *_args, **_kwargs):
                if self.proxy:
                    raise RuntimeError("Sign in to confirm you are not a bot")
                return {
                    "entries": [
                        {
                            "id": "abcdefghijk",
                            "title": "Song",
                            "channel": "Artist",
                        }
                    ]
                }

        fake_ytdlp = types.ModuleType("yt_dlp")
        fake_ytdlp.YoutubeDL = BackupYtDlp
        proxy = {
            "url": "socks5h://127.0.0.1:9050",
            "request_url": "socks5h://127.0.0.1:9050",
        }
        with patch.dict(sys.modules, {"yt_dlp": fake_ytdlp}):
            result, direct = server._run_with_backup(
                proxy,
                True,
                lambda p: server.search_youtube("song artist", p),
            )
        self.assertTrue(direct)
        self.assertEqual(len(seen), 2)
        self.assertEqual(seen[0].get("proxy"), proxy["request_url"])
        self.assertNotIn("proxy", seen[1])
        rows = [json.loads(line) for line in result.decode().splitlines()]
        self.assertEqual(rows[0]["id"], "abcdefghijk")

    COOKIES_TEXT = (
        "# Netscape HTTP Cookie File\n"
        ".youtube.com\tTRUE\t/\tTRUE\t2000000000\tSID\tabc123\n"
    )

    def test_cookies_header_and_format_are_validated(self):
        self.assertFalse(server.parse_cookies(email.message.Message()))
        headers = email.message.Message()
        headers.add_header("X-Trackport-Cookies", "on")
        self.assertTrue(server.parse_cookies(headers))
        bad = email.message.Message()
        bad.add_header("X-Trackport-Cookies", "yes")
        with self.assertRaises(server.RequestProblem) as error:
            server.parse_cookies(bad)
        self.assertEqual(error.exception.status, 400)

        self.assertTrue(server._cookies_format_ok(self.COOKIES_TEXT.encode()))
        self.assertTrue(
            server._cookies_format_ok(
                b"#HttpOnly_.youtube.com\tTRUE\t/\tTRUE\t2000000000\tSID\tabc\n"
            )
        )
        for value in (
            b"",
            b'{"cookies": []}',
            b"# only a comment\n",
            b"example.com\tTRUE\t/\tTRUE\t2000000000\tSID\n",
            b"example.com\tTRUE\t/\tTRUE\t2000000000\tSID\tabc\x00\n",
        ):
            with self.subTest(value=value):
                self.assertFalse(server._cookies_format_ok(value))

    def test_cookies_file_upload_use_clear_and_reject_bad_files(self):
        seen = []

        class FakeYDL:
            def __init__(self, options):
                self.options = options

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def extract_info(self, *_args, **_kwargs):
                path = self.options.get("cookiefile")
                content = (
                    Path(path).read_text(encoding="utf-8")
                    if path and Path(path).is_file()
                    else None
                )
                seen.append((path, content))
                return {"entries": [{"id": "abcdefghijk", "title": "Song"}]}

        fake_ytdlp = types.ModuleType("yt_dlp")
        fake_ytdlp.YoutubeDL = FakeYDL
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as cache:
            web_root = Path(root)
            (web_root / "index.html").write_text("<!doctype html><title>Trackport</title>")
            port = server.start_server(str(web_root), cache)

            def post(path, body, cookies_on=False):
                headers = {
                    "Origin": f"http://127.0.0.1:{port}",
                    "X-Trackport": "1",
                    "Content-Type": "text/plain",
                }
                if cookies_on:
                    headers["X-Trackport-Cookies"] = "on"
                request = urllib.request.Request(
                    f"http://127.0.0.1:{port}{path}",
                    data=body,
                    method="POST",
                    headers=headers,
                )
                try:
                    with urllib.request.urlopen(request, timeout=5) as response:
                        return response.status, response.read()
                except urllib.error.HTTPError as error:
                    return error.code, error.read()

            try:
                with patch.dict(sys.modules, {"yt_dlp": fake_ytdlp}):
                    status, text = post("/api/cookies", self.COOKIES_TEXT.encode())
                    self.assertEqual(status, 200)
                    self.assertIn(b"Cookies file loaded", text)
                    files = list(Path(cache).glob("cookies-*.txt"))
                    self.assertEqual(len(files), 1)
                    stored = files[0]
                    self.assertEqual(stored.stat().st_mode & 0o777, 0o600)
                    self.assertEqual(
                        stored.read_text(encoding="utf-8"), self.COOKIES_TEXT
                    )

                    # Cookies are used only when the request opts in.
                    status, _ = post("/api/youtube-search", b"song", cookies_on=True)
                    self.assertEqual(status, 200)
                    self.assertEqual(seen[-1], (str(stored), self.COOKIES_TEXT))
                    status, _ = post("/api/youtube-search", b"song")
                    self.assertEqual(status, 200)
                    self.assertEqual(seen[-1], (None, None))

                    # A wrong file is rejected and does not replace the cookies.
                    status, body = post("/api/cookies", b'{"cookies": []}')
                    self.assertEqual(status, 400)
                    self.assertIn(b"Netscape cookies.txt", body)
                    status, _ = post("/api/youtube-search", b"song", cookies_on=True)
                    self.assertEqual(status, 200)
                    self.assertEqual(seen[-1], (str(stored), self.COOKIES_TEXT))

                    # An oversized file is rejected.
                    status, body = post(
                        "/api/cookies", b"a" * (server.COOKIES_LIMIT + 1)
                    )
                    self.assertEqual(status, 413)
                    self.assertIn(b"256 KiB", body)

                    # Remove cookies: the file is deleted and opt-in fails closed.
                    status, body = post("/api/cookies", b"")
                    self.assertEqual(status, 200)
                    self.assertIn(b"Cookies removed", body)
                    self.assertFalse(stored.exists())
                    status, body = post(
                        "/api/youtube-search", b"song", cookies_on=True
                    )
                    self.assertEqual(status, 400)
                    self.assertIn(b"not loaded", body)

                    # End session removes a stored cookies file too.
                    status, _ = post("/api/cookies", self.COOKIES_TEXT.encode())
                    self.assertEqual(status, 200)
                    stored = next(Path(cache).glob("cookies-*.txt"))
                    status, _ = post("/api/quit", b"")
                    self.assertEqual(status, 200)
                    self.assertFalse(stored.exists())
            finally:
                server.stop_server()

    def test_loopback_server_sets_csp_and_rejects_wrong_host(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as cache:
            web_root = Path(root)
            (web_root / "index.html").write_text("<!doctype html><title>Trackport</title>")
            port = server.start_server(str(web_root), cache)
            try:
                response = urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/", timeout=3
                )
                self.assertEqual(response.status, 200)
                self.assertIn(
                    "connect-src 'self'",
                    response.headers["Content-Security-Policy"],
                )
                self.assertIn("Trackport", response.read().decode("utf-8"))

                wrong_host = urllib.request.Request(
                    f"http://127.0.0.1:{port}/",
                    headers={"Host": f"localhost:{port}"},
                )
                with self.assertRaises(urllib.error.HTTPError) as error:
                    urllib.request.urlopen(wrong_host, timeout=3)
                self.assertEqual(error.exception.code, 403)
            finally:
                server.stop_server()

    def test_tor_check_requires_socks5h_proxy_and_confirms_tor(self):
        cache = Path(tempfile.gettempdir())
        with self.assertRaises(server.RequestProblem):
            server.check_tor(None, cache)
        with self.assertRaises(server.RequestProblem):
            server.check_tor({"url": "socks5://127.0.0.1:9050"}, cache)
        tor = {"url": "socks5h://127.0.0.1:9050"}
        with patch.object(
            server, "_read_small_response", return_value=b'{"IsTor":true,"IP":"203.0.113.9"}'
        ) as fetch:
            self.assertEqual(
                server.check_tor(tor, cache), "Tor confirmed · exit address 203.0.113.9"
            )
            self.assertEqual(fetch.call_args.args[0], server.TOR_CHECK_URL)
            self.assertIs(fetch.call_args.args[1], tor)
        with patch.object(
            server, "_read_small_response", return_value=b'{"IsTor":false,"IP":"198.51.100.4"}'
        ):
            with self.assertRaises(server.RequestProblem) as caught:
                server.check_tor(tor, cache)
            self.assertEqual(caught.exception.status, 502)

    def test_playlist_links_accept_only_public_playlist_forms(self):
        self.assertEqual(
            server.playlist_link("https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M?si=x"),
            ("spotify", "37i9dQZF1DXcBWIGoYBM5M"),
        )
        self.assertEqual(
            server.playlist_link(
                "https://music.apple.com/us/playlist/todays-hits/pl.f4d106fed2bd41149aaacabb233eb5eb"
            ),
            ("apple", "us/playlist/pl.f4d106fed2bd41149aaacabb233eb5eb"),
        )
        self.assertEqual(
            server.playlist_link("https://www.youtube.com/watch?v=abcdefghijk&list=PLabcdefghij12"),
            ("youtube", "PLabcdefghij12"),
        )
        for bad in [
            "http://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M",
            "https://open.spotify.com/track/37i9dQZF1DXcBWIGoYBM5M",
            "https://music.apple.com/us/album/x/123",
            "https://evil.example/playlist?list=PLabcdefghij12",
            "https://www.youtube.com/playlist?list=PL1&list=PL2xxxxxxxx",
        ]:
            with self.assertRaises(server.RequestProblem):
                server.playlist_link(bad)

    def test_playlist_pages_are_parsed_into_track_details(self):
        spotify = (
            b'<script id="__NEXT_DATA__" type="application/json">'
            b'{"props":{"pageProps":{"state":{"data":{"entity":{"name":"Mix","trackList":'
            b'[{"title":"Song","subtitle":"Artist","duration":224877}]}}}}}}</script>'
        )
        self.assertEqual(
            server._spotify_playlist(spotify),
            {"name": "Mix", "tracks": [{"title": "Song", "artist": "Artist", "album": "", "duration": 225}]},
        )
        apple = (
            b'<script type="application/json" id="serialized-server-data">'
            b'{"data":[{"data":{"sections":['
            b'{"itemKind":"containerDetailHeaderLockup","items":[{"title":"Hits","trackCount":120}]},'
            b'{"itemKind":"trackLockup","items":[{"title":"Song","duration":224877,'
            b'"subtitleLinks":[{"title":"A"},{"title":"B"}],"tertiaryLinks":[{"title":"Single"}]}]}'
            b']}}]}</script>'
        )
        parsed = server._apple_playlist(apple)
        self.assertEqual(parsed["name"], "Hits")
        self.assertEqual(parsed["total"], 120)
        self.assertEqual(
            parsed["tracks"], [{"title": "Song", "artist": "A, B", "album": "Single", "duration": 225}]
        )

    def test_playlist_link_respects_category_filter_and_proxy(self):
        filters = {"categories": {"youtube", "audio"}, "blocked_domains": set()}
        with self.assertRaises(server.RequestProblem) as caught:
            server.read_playlist_link(
                "https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M", None, Path("."), filters
            )
        self.assertEqual(caught.exception.status, 403)
        proxy = {"url": "socks5h://127.0.0.1:9050"}
        page = Path(tempfile.mkdtemp()) / "page"
        page.write_bytes(
            b'<script id="__NEXT_DATA__" type="application/json">'
            b'{"props":{"pageProps":{"state":{"data":{"entity":{"name":"Mix","trackList":'
            b'[{"title":"Song","subtitle":"Artist","duration":1000}]}}}}}}</script>'
        )
        with patch.object(server, "_fetch_to_file", return_value=(page, 1)) as fetch:
            body = server.read_playlist_link(
                "https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M", proxy, Path(".")
            )
        self.assertEqual(fetch.call_args.args[0], "https://open.spotify.com/embed/playlist/37i9dQZF1DXcBWIGoYBM5M")
        self.assertIs(fetch.call_args.args[1], proxy)
        self.assertIn(b'"Spotify playlist link"', body)

    def test_youtube_playlist_tracks_keep_valid_video_ids_only(self):
        class FakeYDL:
            def __init__(self, options):
                self.options = options
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def extract_info(self, url, download=False):
                return {"title": "List", "entries": [
                    {"id": "abcdefghijk", "title": "One", "channel": "Ch", "duration": 200},
                    {"id": "bad id", "title": "Two"},
                    {"id": "bcdefghijkl", "title": "[Private video]"},
                ]}
        fake = types.ModuleType("yt_dlp")
        fake.YoutubeDL = FakeYDL
        filters = {"categories": set(server.LOCAL_FILTER_CATEGORIES), "blocked_domains": set()}
        with patch.dict(sys.modules, {"yt_dlp": fake}):
            result = server._youtube_playlist("PLabcdefghij12", None, filters)
        self.assertEqual(
            result["tracks"],
            [{"videoId": "abcdefghijk", "title": "One", "artist": "Ch", "album": "", "duration": 200}],
        )


if __name__ == "__main__":
    unittest.main()
