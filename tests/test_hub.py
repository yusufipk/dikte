"""What GitHub and Hugging Face are asked, and what is believed of the answer."""

import errno
import http.client
import json
import socket
from unittest import mock

from dikte import hub
from dikte import paths
from tests.support import DikteTest, fake_urlopen, http_error, url_error

RELEASE = {
    "tag_name": "v1.9.1",
    "assets": [
        {"name": "whisper-bin-ubuntu-x64.tar.gz",
         "browser_download_url": "https://example.invalid/ubuntu-x64.tar.gz",
         "size": 9379235, "digest": "sha256:" + "a" * 64},
        {"name": "whisper-bin-x64.zip",
         "browser_download_url": "https://example.invalid/win.zip",
         "size": 100, "digest": "sha256:" + "b" * 64},
        {"name": "no-url-here.zip", "size": 1},
    ],
}

TREE = [
    {"type": "file", "path": ".gitattributes", "size": 1477},
    {"type": "file", "path": "ggml-base.bin", "size": 147951465,
     "lfs": {"oid": "c" * 64, "size": 147951465}},
    {"type": "directory", "path": "extra"},
    {"type": "file", "path": "extra/ggml-tiny.bin", "size": 77691713,
     "lfs": {"oid": "d" * 64, "size": 77691713}},
]

MODELS = [
    {"id": "ggml-org/gemma-3-4b-it-GGUF", "downloads": 44606,
     "lastModified": "2026-07-01T00:00:00.000Z"},
    {"id": "ggml-org/gpt-oss-20b-GGUF", "downloads": 47975},
    {"noid": True},
]


class Releases(DikteTest):
    def setUp(self):
        super().setUp()
        self.patch_attr(hub, "CACHE_DIR", self.path("cache"))

    def test_the_tag_and_the_assets_come_back(self):
        with fake_urlopen(RELEASE) as calls:
            tag, assets = hub.release("ggml-org/whisper.cpp")
        self.assertEqual(tag, "v1.9.1")
        self.assertEqual([a.name for a in assets],
                         ["whisper-bin-ubuntu-x64.tar.gz", "whisper-bin-x64.zip"])
        self.assertEqual(calls[0].full_url,
                         "https://api.github.com/repos/ggml-org/whisper.cpp/"
                         "releases/latest")

    def test_the_sha256_prefix_is_dropped(self):
        with fake_urlopen(RELEASE):
            _, assets = hub.release("ggml-org/whisper.cpp")
        self.assertEqual(assets[0].sha256, "a" * 64)

    def test_a_tag_asks_for_that_tag(self):
        with fake_urlopen(RELEASE) as calls:
            hub.release("ggml-org/whisper.cpp", "v1.9.1")
        self.assertTrue(calls[0].full_url.endswith("/releases/tags/v1.9.1"))

    def test_a_release_with_no_assets_is_an_error(self):
        with fake_urlopen({"tag_name": "v1", "assets": []}):
            with self.assertRaises(hub.HubError):
                hub.release("ggml-org/whisper.cpp")

    def test_the_second_call_asks_nobody(self):
        with fake_urlopen(RELEASE) as calls:
            hub.release("ggml-org/whisper.cpp")
            hub.release("ggml-org/whisper.cpp")
        self.assertEqual(len(calls), 1)

    def test_a_refresh_asks_again(self):
        with fake_urlopen(RELEASE) as calls:
            hub.release("ggml-org/whisper.cpp")
            hub.release("ggml-org/whisper.cpp", refresh=True)
        self.assertEqual(len(calls), 2)

    def test_an_old_cache_beats_no_answer(self):
        with fake_urlopen(RELEASE):
            hub.release("ggml-org/whisper.cpp")
        # Old enough that it would normally be fetched again, and no network
        # to fetch it with.
        for path in self.path("cache").iterdir():
            os_utime(path)
        with fake_urlopen(url_error()):
            tag, assets = hub.release("ggml-org/whisper.cpp")
        self.assertEqual(tag, "v1.9.1")
        self.assertEqual(len(assets), 2)

    def test_no_cache_and_no_network_says_so(self):
        with fake_urlopen(url_error("no route to host")):
            with self.assertRaises(hub.HubError) as caught:
                hub.release("ggml-org/whisper.cpp")
        self.assertIn("api.github.com", str(caught.exception))

    def test_an_http_error_names_the_host_and_the_code(self):
        with fake_urlopen(http_error(404, "nope")):
            with self.assertRaises(hub.HubError) as caught:
                hub.release("ggml-org/nothing")
        self.assertIn("404", str(caught.exception))


class Files(DikteTest):
    def setUp(self):
        super().setUp()
        self.patch_attr(hub, "CACHE_DIR", self.path("cache"))

    def test_directories_are_left_out(self):
        with fake_urlopen(TREE):
            files = hub.files("ggerganov/whisper.cpp")
        self.assertEqual([f.name for f in files],
                         [".gitattributes", "ggml-base.bin", "extra/ggml-tiny.bin"])

    def test_the_url_is_the_one_that_serves_the_bytes(self):
        with fake_urlopen(TREE):
            files = hub.files("ggerganov/whisper.cpp")
        self.assertEqual(
            files[1].url,
            "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-base.bin")

    def test_the_lfs_object_id_is_the_checksum(self):
        with fake_urlopen(TREE):
            files = hub.files("ggerganov/whisper.cpp")
        self.assertEqual(files[1].sha256, "c" * 64)
        self.assertEqual(files[1].size, 147951465)

    def test_a_file_outside_lfs_has_no_checksum(self):
        with fake_urlopen(TREE):
            files = hub.files("ggerganov/whisper.cpp")
        self.assertEqual(files[0].sha256, "")

    def test_an_answer_that_is_not_a_list_is_an_error(self):
        with fake_urlopen({"error": "Invalid username or password."}):
            with self.assertRaises(hub.HubError):
                hub.files("ggml-org/whisper.cpp")


class Repos(DikteTest):
    def setUp(self):
        super().setUp()
        self.patch_attr(hub, "CACHE_DIR", self.path("cache"))

    def test_it_asks_for_one_author_and_for_gguf(self):
        with fake_urlopen(MODELS) as calls:
            found = hub.repos(author="ggml-org")
        self.assertIn("author=ggml-org", calls[0].full_url)
        self.assertIn("filter=gguf", calls[0].full_url)
        self.assertEqual([r.id for r in found],
                         ["ggml-org/gemma-3-4b-it-GGUF", "ggml-org/gpt-oss-20b-GGUF"])

    def test_a_missing_download_count_is_zero(self):
        with fake_urlopen(MODELS):
            found = hub.repos(author="ggml-org")
        self.assertEqual(found[0].downloads, 44606)
        self.assertEqual(found[1].updated, "")


def os_utime(path):
    """Backdate a cache file past its time to live."""
    import os
    import time
    old = time.time() - hub.CACHE_TTL - 60
    os.utime(path, (old, old))


class CacheLocation(DikteTest):
    """Resolved at import, like every other path constant."""

    def test_the_cache_lives_in_the_system_cache_directory(self):
        # One answer for both, the same way ggml and config share DATA_DIR:
        # hub asked paths once, at import, and kept what it was told.
        self.assertEqual(hub.CACHE_DIR, paths.cache_dir())


class CacheOnDisk(DikteTest):
    def setUp(self):
        super().setUp()
        self.patch_attr(hub, "CACHE_DIR", self.path("cache"))

    def test_what_is_stored_is_what_came_back(self):
        with fake_urlopen(RELEASE):
            hub.release("ggml-org/whisper.cpp")
        stored = [json.loads(p.read_text()) for p in self.path("cache").iterdir()]
        self.assertEqual(stored[0]["tag_name"], "v1.9.1")

    def test_a_cache_that_cannot_be_written_is_not_a_failure(self):
        self.patch_attr(hub, "CACHE_DIR", self.path("nope", "deeper"))
        self.path("nope").write_text("a file where a directory would go")
        with fake_urlopen(RELEASE):
            tag, _ = hub.release("ggml-org/whisper.cpp")
        self.assertEqual(tag, "v1.9.1")


def _addrinfo(family, host, port=443):
    sa = (host, port, 0, 0) if family == socket.AF_INET6 else (host, port)
    return (family, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", sa)


class _FakeSocket:
    """Deterministic socket double recording connect calls, timeouts and close."""

    def __init__(self, family, behavior):
        self.family = family
        self._behavior = behavior
        self.timeouts = []
        self.bound = None
        self.connected = None
        self.closed = False

    def settimeout(self, value):
        self.timeouts.append(value)

    def bind(self, address):
        self.bound = address

    def connect(self, address):
        outcome = self._behavior(self.family, address, self)
        if isinstance(outcome, BaseException):
            raise outcome
        self.connected = address

    def close(self):
        self.closed = True


class IPv4Fallback(DikteTest):
    def _connect(self, infos, behavior, **kwargs):
        created = []

        def make_socket(family, socktype, proto):
            outcome = behavior(family, None, None)
            if isinstance(outcome, BaseException):
                raise outcome
            sock = _FakeSocket(family, behavior)
            created.append(sock)
            return sock

        with mock.patch("socket.getaddrinfo", return_value=infos), \
                mock.patch("socket.socket", side_effect=make_socket):
            sock = hub._create_connection(("huggingface.co", 443), **kwargs)
        return sock, created

    def test_normal_ipv6_connection_succeeds_without_touching_ipv4(self):
        infos = [
            _addrinfo(socket.AF_INET6, "2600:9000::1"),
            _addrinfo(socket.AF_INET6, "2600:9000::2"),
            _addrinfo(socket.AF_INET, "18.238.0.1"),
        ]
        tried = []

        def behavior(family, address, sock):
            if address is not None:
                tried.append((family, address[0]))
            return None

        state = {}
        sock, created = self._connect(
            infos, behavior, timeout=60.0, connect_timeout=5.0, state=state
        )
        self.assertEqual(tried, [(socket.AF_INET6, "2600:9000::1")])
        self.assertEqual(len(created), 1)
        self.assertFalse(sock.closed)
        self.assertEqual(sock.timeouts[-1], 60.0)
        self.assertLessEqual(sock.timeouts[0], 5.0)
        self.assertFalse(state.get("prefer_ipv4"))

    def test_single_address_connection_keeps_full_timeout(self):
        infos = [_addrinfo(socket.AF_INET, "18.238.0.1")]
        sock, created = self._connect(
            infos, lambda *_: None, timeout=60.0, connect_timeout=5.0
        )
        self.assertEqual(len(created), 1)
        self.assertGreater(sock.timeouts[0], 5.0)
        self.assertEqual(sock.timeouts[-1], 60.0)

    def test_the_last_address_gets_all_the_time_that_is_left(self):
        """A slow link that needs more than the short attempt still connects."""
        infos = [
            _addrinfo(socket.AF_INET6, "2600:9000::1"),
            _addrinfo(socket.AF_INET, "18.238.0.1"),
        ]

        def behavior(family, address, sock):
            if address is not None and family == socket.AF_INET6:
                return TimeoutError("timed out")
            return None

        for timeout, last in ((60.0, 50.0), (None, None)):
            with self.subTest(timeout=timeout):
                _, created = self._connect(
                    infos, behavior, timeout=timeout, connect_timeout=5.0)
                self.assertLessEqual(created[0].timeouts[0], 5.0)
                if last is None:
                    self.assertEqual(created[1].timeouts, [None])
                else:
                    self.assertGreater(created[1].timeouts[0], last)

    def test_ipv6_that_failed_leaves_its_time_to_ipv4(self):
        """The redirect after a fallback, and a host with IPv6 to spare."""
        v6 = _addrinfo(socket.AF_INET6, "2600:9000::1")
        v4 = _addrinfo(socket.AF_INET, "18.238.0.1")

        def behavior(family, address, sock):
            if address is not None and family == socket.AF_INET6:
                return TimeoutError("timed out")
            return None

        for infos, state in (([v6, v4], {"prefer_ipv4": True}), ([v6, v6, v4], {})):
            with self.subTest(state=state):
                sock, _ = self._connect(
                    infos, behavior, timeout=60.0, connect_timeout=5.0, state=state)
                self.assertEqual(sock.family, socket.AF_INET)
                self.assertGreater(sock.timeouts[0], 50.0)

    def test_ipv4_is_cut_short_while_ipv6_may_still_work(self):
        infos = [
            _addrinfo(socket.AF_INET, "18.238.0.1"),
            _addrinfo(socket.AF_INET6, "2600:9000::1"),
        ]
        sock, _ = self._connect(
            infos, lambda *_: None, timeout=60.0, connect_timeout=5.0)
        self.assertEqual(sock.family, socket.AF_INET)
        self.assertLessEqual(sock.timeouts[0], 5.0)

    def test_ipv6_timeout_falls_back_to_ipv4_before_other_ipv6_records(self):
        infos = [
            _addrinfo(socket.AF_INET6, "2600:9000::1"),
            _addrinfo(socket.AF_INET6, "2600:9000::2"),
            _addrinfo(socket.AF_INET6, "2600:9000::3"),
            _addrinfo(socket.AF_INET, "18.238.0.1"),
            _addrinfo(socket.AF_INET, "18.238.0.2"),
        ]
        tried = []

        def behavior(family, address, sock):
            if address is None:
                return None
            tried.append((family, address[0]))
            if family == socket.AF_INET6:
                return TimeoutError("timed out")
            return None

        state = {}
        sock, created = self._connect(
            infos, behavior, timeout=60.0, connect_timeout=5.0, state=state
        )
        self.assertEqual(
            tried,
            [(socket.AF_INET6, "2600:9000::1"), (socket.AF_INET, "18.238.0.1")],
        )
        self.assertTrue(created[0].closed)
        self.assertFalse(sock.closed)
        self.assertLessEqual(created[0].timeouts[0], 5.0)
        self.assertEqual(sock.timeouts[-1], 60.0)
        self.assertTrue(state.get("prefer_ipv4"))

    def test_ipv6_network_error_falls_back_to_ipv4(self):
        infos = [
            _addrinfo(socket.AF_INET6, "2600:9000::1"),
            _addrinfo(socket.AF_INET, "18.238.0.1"),
        ]

        def behavior(family, address, sock):
            if address is not None and family == socket.AF_INET6:
                return OSError(errno.ENETUNREACH, "Network is unreachable")
            return None

        sock, created = self._connect(infos, behavior, timeout=60.0)
        self.assertEqual(sock.family, socket.AF_INET)
        self.assertTrue(created[0].closed)
        self.assertFalse(sock.closed)

    def test_unsupported_ipv6_socket_family_falls_back_to_ipv4(self):
        infos = [
            _addrinfo(socket.AF_INET6, "2600:9000::1"),
            _addrinfo(socket.AF_INET, "18.238.0.1"),
        ]

        def behavior(family, address, sock):
            if address is None and family == socket.AF_INET6:
                return OSError(errno.EAFNOSUPPORT, "Address family not supported")
            return None

        sock, created = self._connect(infos, behavior, timeout=60.0)
        self.assertEqual(sock.family, socket.AF_INET)
        self.assertEqual(len(created), 1)

    def test_subsequent_hop_prefers_ipv4_while_ipv6_only_still_works(self):
        state = {"prefer_ipv4": True}
        dual = [
            _addrinfo(socket.AF_INET6, "2600:9000::1"),
            _addrinfo(socket.AF_INET, "18.238.0.1"),
        ]
        tried = []

        def record(family, address, sock):
            if address is not None:
                tried.append((family, address[0]))
            return None

        sock, _ = self._connect(dual, record, timeout=60.0, state=state)
        self.assertEqual(tried, [(socket.AF_INET, "18.238.0.1")])
        self.assertEqual(sock.family, socket.AF_INET)

        ipv6_only = [_addrinfo(socket.AF_INET6, "2600:9000::1")]
        tried.clear()
        sock, _ = self._connect(ipv6_only, record, timeout=60.0, state=state)
        self.assertEqual(tried, [(socket.AF_INET6, "2600:9000::1")])
        self.assertEqual(sock.family, socket.AF_INET6)

    def test_both_ipv6_and_ipv4_failing_propagates_error_and_closes_sockets(self):
        infos = [
            _addrinfo(socket.AF_INET6, "2600:9000::1"),
            _addrinfo(socket.AF_INET, "18.238.0.1"),
        ]
        created = []

        def make_socket(family, socktype, proto):
            def fail(fam, address, _sock):
                if fam == socket.AF_INET6:
                    return TimeoutError("timed out")
                return ConnectionRefusedError("connection refused")
            sock = _FakeSocket(family, fail)
            created.append(sock)
            return sock

        with mock.patch("socket.getaddrinfo", return_value=infos), \
                mock.patch("socket.socket", side_effect=make_socket):
            with self.assertRaises(ConnectionRefusedError):
                hub._create_connection(("huggingface.co", 443), timeout=60.0)
        self.assertEqual(len(created), 2)
        self.assertTrue(all(sock.closed for sock in created))

    def test_empty_getaddrinfo_raises_oserror(self):
        with mock.patch("socket.getaddrinfo", return_value=[]):
            with self.assertRaises(OSError):
                hub._create_connection(("huggingface.co", 443), timeout=60.0)

    def test_should_stop_aborts_before_trying_the_next_address(self):
        infos = [
            _addrinfo(socket.AF_INET6, "2600:9000::1"),
            _addrinfo(socket.AF_INET, "18.238.0.1"),
        ]
        stopped = False
        tried = []

        def behavior(family, address, sock):
            nonlocal stopped
            if address is None:
                return None
            tried.append(family)
            stopped = True
            return TimeoutError("timed out")

        with self.assertRaises(hub.Stopped):
            self._connect(
                infos, behavior, timeout=60.0, should_stop=lambda: stopped
            )
        self.assertEqual(tried, [socket.AF_INET6])

    def test_https_handler_wires_custom_create_connection(self):
        marker = object()
        handler = hub._FallbackHTTPS(marker)
        conn = handler._open_connection("huggingface.co", timeout=60.0)
        self.assertIsInstance(conn, http.client.HTTPSConnection)
        self.assertIs(conn._create_connection, marker)
