"""Which routes answer without a workspace token is written in one place (server.PUBLIC); every other route answers
401 without one. New workspaces are rate-limited, a reader is not offered beyond this computer by accident, and no
page may be framed."""
import contextlib
import io
import json
import os
import shutil
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

from counter import __main__ as cli
from counter import server
from counter.core import loopback

DYNAMIC = (("GET", "/results/res_x"), ("POST", "/results/res_x/correct"), ("GET", "/dossiers/dos_x"), ("POST", "/dossiers/dos_x/attach"),
           ("POST", "/links/hand_x/accept"), ("POST", "/links/hand_x/decline"), ("GET", "/links/hand_x/export"), ("POST", "/links/hand_x/unlink"))
UNKNOWN = (("GET", "/no/such/route"), ("POST", "/no-such-route"), ("GET", "/"), ("POST", "/session"), ("GET", "/session/anonymous"),
           ("POST", "/health"), ("POST", "/status"), ("GET", "/route"))


class Base(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="dk-public-")
        self.kit, self.platform = server.build(self.home)

    def tearDown(self):
        self.kit.db.close()
        shutil.rmtree(self.home, ignore_errors=True)


class OnePlace(Base):
    def test_the_public_set_is_exactly_these(self):
        self.assertEqual(server.PUBLIC, {("GET", "/health"), ("GET", "/status"), ("GET", "/reader"), ("GET", "/evidence/purchase"),
                                         ("POST", "/route"), ("POST", "/session/anonymous")})
        self.assertTrue(server.PUBLIC <= set(self.platform.routes))

    def test_public_routes_answer_without_a_token(self):
        for method, path in sorted(server.PUBLIC):
            with self.subTest(route=f"{method} {path}"):
                code, _ = self.platform.respond(method, path, "", json.dumps({"text": "an order from a shop"}) if method == "POST" else b"")
                self.assertEqual(code, 200)

    def test_every_other_route_answers_401_without_a_token(self):
        routes = [(m, p, None) for m, p in self.platform.routes] + [(m, p, ep.purpose) for (m, p), (_, ep) in self.kit.routes.items()] + \
                 [(m, p, None) for m, p in DYNAMIC + UNKNOWN]
        closed = [r for r in routes if (r[0], r[1]) not in server.PUBLIC]
        self.assertGreater(len(closed), 150)
        for token in ("", "ws-not-a-token"):
            for method, path, purpose in closed:
                with self.subTest(route=f"{method} {path}", token=token):
                    code, body = self.platform.respond(method, path, token, b"{}" if method == "POST" else b"", purpose=purpose)
                    self.assertEqual((code, body["error"]), (401, "auth_error"))

    def test_with_a_token_an_unknown_route_is_404_and_a_known_one_is_not_401(self):
        token = self.kit.anonymous()["token"]
        for method, path in UNKNOWN:
            self.assertEqual(self.platform.respond(method, path, token, b"{}" if method == "POST" else b"")[0], 404, path)
        self.assertEqual(self.platform.respond("GET", "/session", token)[0], 200)

    def test_a_token_of_a_deleted_workspace_opens_nothing(self):
        token = self.kit.anonymous()["token"]
        self.assertEqual(self.platform.respond("POST", "/me/delete", token, json.dumps({"confirm": "delete everything"}))[0], 200)
        self.assertEqual(self.platform.respond("GET", "/results", token)[0], 401)


class NewWorkspacesAreRateLimited(Base):
    def test_thirty_a_minute_then_429_until_the_minute_has_passed(self):
        self.assertEqual(server.ANONYMOUS_PER_MINUTE, 30)
        t = [1000.0]
        self.platform.new_sessions = server.RateLimit(server.ANONYMOUS_PER_MINUTE, 60.0, clock=lambda: t[0])
        for i in range(30):
            code, out = self.platform.respond("POST", "/session/anonymous", "", b"{}")
            self.assertEqual(code, 200, i)
            t[0] += 1.0
        before = self.kit.db.one("SELECT COUNT(*) n FROM workspaces")["n"]
        code, out = self.platform.respond("POST", "/session/anonymous", "", b"{}")
        self.assertEqual((code, out["error"]), (429, "rate_limited"))
        self.assertNotIn("token", out)
        self.assertEqual(self.kit.db.one("SELECT COUNT(*) n FROM workspaces")["n"], before)
        t[0] = 1000.0 + 60.0          # the first of the thirty is a minute old
        self.assertEqual(self.platform.respond("POST", "/session/anonymous", "", b"{}")[0], 200)
        self.assertEqual(self.platform.respond("POST", "/session/anonymous", "", b"{}")[0], 429)

    def test_the_limit_is_one_count_for_the_whole_server_across_threads(self):
        limit, passed, lock = server.RateLimit(30), [], threading.Lock()

        def many():
            for _ in range(20):
                try:
                    limit.check("things")
                    with lock:
                        passed.append(1)
                except server.TooMany:
                    pass
        threads = [threading.Thread(target=many) for _ in range(8)]
        [th.start() for th in threads]
        [th.join() for th in threads]
        self.assertEqual(len(passed), 30)

    def test_other_routes_are_not_limited(self):
        token = self.kit.anonymous()["token"]
        for _ in range(40):
            self.assertEqual(self.platform.respond("GET", "/session", token)[0], 200)


class Reader:
    name, sent_to = "a reader", "a reader at reader.test"


class AReaderStaysOnThisComputer(unittest.TestCase):
    def test_a_remote_host_with_a_reader_is_refused_unless_allowed(self):
        for host in ("0.0.0.0", "::", "192.168.1.20", "shop.test"):
            with self.assertRaises(server.RemoteReaderRefused) as e:
                server.check_remote_reader(host, Reader())
            self.assertIn("--allow-remote-reader", str(e.exception))
            server.check_remote_reader(host, Reader(), allow=True)
            server.check_remote_reader(host, None)
        for host in ("127.0.0.1", "localhost", "::1"):
            server.check_remote_reader(host, Reader())

    def test_serve_refuses_before_it_listens_or_opens_the_data(self):
        with mock.patch.object(server, "build", side_effect=AssertionError("opened the data")), \
                mock.patch.object(server, "ThreadingHTTPServer", side_effect=AssertionError("listened")):
            with self.assertRaises(server.RemoteReaderRefused):
                server.serve("0.0.0.0", 0, model=Reader())

    def test_the_command_exits_2_and_says_why(self):
        err = io.StringIO()
        with mock.patch.dict(os.environ, {"FAL_KEY": "test-key-not-real"}), contextlib.redirect_stderr(err), \
                mock.patch.object(server, "build", side_effect=AssertionError("opened the data")):
            self.assertEqual(cli.main(["serve", "--reader", "--host", "0.0.0.0", "--port", "0"]), 2)
        self.assertIn("--allow-remote-reader", err.getvalue())

    def test_the_flag_lets_it_start(self):
        started = []
        with mock.patch.dict(os.environ, {"FAL_KEY": "test-key-not-real"}), \
                mock.patch.object(server, "serve", side_effect=lambda *a, **k: started.append(k)):
            self.assertEqual(cli.main(["serve", "--reader", "--host", "0.0.0.0", "--allow-remote-reader"]), 0)
            self.assertEqual(cli.main(["serve", "--host", "0.0.0.0"]), 0)
        self.assertEqual([k["allow_remote_reader"] for k in started], [True, False])
        self.assertIsNone(started[1]["model"])


class NoFraming(Base):
    def test_every_answer_says_it_may_not_be_framed(self):
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(self.kit, self.platform))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            base = f"http://127.0.0.1:{httpd.server_address[1]}"
            for path in ("/", "/api/health", "/api/results", "/no-such-page"):
                try:
                    with loopback.urlopen(urllib.request.Request(base + path), timeout=30) as r:
                        headers = r.headers
                except urllib.error.HTTPError as e:
                    with e:
                        headers = e.headers
                self.assertEqual(headers.get("X-Frame-Options"), "DENY", path)
        finally:
            httpd.shutdown()
            httpd.server_close()


if __name__ == "__main__":
    unittest.main()
