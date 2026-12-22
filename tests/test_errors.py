"""Errors: an error nobody planned for is one line on stderr and one fixed sentence to the caller; only the error
classes written on purpose carry their own words."""
import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from datetime import date, datetime, timezone
from unittest import mock

from counter import chat, server
from counter.core import log, outbound, outbox, reader
from counter.core.kit import InputError
from counter.core.workspaces import AuthError
from counter.fineprint import store as fineprint_store
from counter.returnby import dates, engine as returnby_engine, parse as returnby_parse
from counter.shopdesk import engine as shopdesk_engine

SECRET = "card 4111 1111 1111 1111 for Ann Example"


class Base(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="dk-errors-")
        self.kit, self.platform = server.build(self.home)
        self.token = self.kit.anonymous()["token"]
        self.err = io.StringIO()

    def tearDown(self):
        self.kit.db.close()
        shutil.rmtree(self.home, ignore_errors=True)

    def post(self, path, body):
        with contextlib.redirect_stderr(self.err):
            return self.platform.respond("POST", path, self.token, json.dumps(body))

    def breaking(self, exc):
        """POST /search with a handler that raises `exc`; the body carries a secret."""
        self.platform.routes[("POST", "/search")] = lambda t, b, q: (_ for _ in ()).throw(exc)
        return self.post("/search", {"text": SECRET})


class UnexpectedErrors(Base):
    def test_one_line_on_stderr_without_the_debug_switch_and_nothing_of_the_request(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("COUNTER_DEBUG", None)
            code, body = self.breaking(RuntimeError(SECRET))
        self.assertEqual((code, body), (500, {"error": "internal", "message": server.SAFE_MESSAGE}))
        lines = self.err.getvalue().splitlines()
        self.assertEqual(lines, ["counter error class=RuntimeError route=POST /search reason=unexpected_error"])
        self.assertNotIn("4111", self.err.getvalue())

    def test_the_debug_switch_adds_the_traceback_after_the_line(self):
        with mock.patch.dict(os.environ, {"COUNTER_DEBUG": "1"}):
            self.breaking(RuntimeError("boom"))
        text = self.err.getvalue()
        self.assertTrue(text.startswith("counter error class=RuntimeError route=POST /search reason=unexpected_error\n"))
        self.assertIn("Traceback", text)

    def test_any_other_class_gets_the_one_safe_sentence(self):
        for exc in (ValueError(SECRET), KeyError(SECRET), IndexError(SECRET), TypeError(SECRET), ZeroDivisionError(SECRET),
                    PermissionError(13, "Permission denied", "/home/ann/" + SECRET), json.JSONDecodeError(SECRET, "x", 0)):
            with self.subTest(cls=type(exc).__name__):
                code, body = self.breaking(exc)
                self.assertEqual((code, body), (500, {"error": "internal", "message": server.SAFE_MESSAGE}))
        self.assertNotIn("4111", self.err.getvalue())
        self.assertEqual(len(self.err.getvalue().splitlines()), 7)

    def test_a_path_that_matches_no_route_is_not_repeated_in_the_line(self):
        self.assertEqual(self.platform.route_name("GET", "/results/res_" + "x" * 30), "GET /results/...")
        self.assertEqual(self.platform.route_name("GET", "/" + SECRET.replace(" ", "/")), "GET (no route)")
        self.assertEqual(self.platform.route_name("POST", "/quotes/evaluate"), "POST /quotes/evaluate")
        with contextlib.redirect_stderr(self.err):
            line = log.error(RuntimeError("x"), "a\nb <script>", "not a reason")
        self.assertEqual(line, "counter error class=RuntimeError route=a?b ?script? reason=unexpected_error")

    def test_a_number_that_is_no_number_in_content_length_is_a_plain_400(self):
        self.assertEqual(server.error_body(InputError("Content-Length must be a number"))[0], 400)


class DeliberateErrors(Base):
    def test_they_keep_their_own_words_and_write_no_line(self):
        cases = ((InputError("enter a title"), 400, "input_error"), (outbound.BadAnswer("yes must be true or false"), 400, "input_error"),
                 (AuthError("unknown workspace token"), 401, "auth_error"), (PermissionError("no such result in this workspace"), 403, "forbidden"),
                 (LookupError("no such request"), 404, "not_found"), (server.TooMany("too many"), 429, "rate_limited"))
        for exc, code, kind in cases:
            with self.subTest(cls=type(exc).__name__):
                self.assertEqual(self.breaking(exc), (code, {"error": kind, "message": str(exc)}))
        self.assertEqual(self.err.getvalue(), "")

    def test_the_outbound_answers_are_input_errors_of_their_own_class(self):
        self.assertEqual(self.post("/outbound/ask-first", {"on": "yes"})[0], 400)
        code, body = self.post("/outbound/decide", {"outbound_id": "out_none", "yes": True})
        self.assertEqual((code, body["message"]), (404, "no such request"))
        ws = self.kit.session(self.token)["workspace_id"]
        with self.assertRaises(outbound.BadAnswer):
            outbound.set_ask_first(self.kit.db, ws, "yes")
        with self.assertRaises(outbound.BadAnswer):
            outbound.decide(self.kit.db, ws, "out_none", None)

    def test_a_chat_call_that_is_not_a_method_and_a_path_is_an_input_error(self):
        out = chat.handle(self.kit, self.token, {"type": "request", "id": "1", "call": "nonsense"})
        self.assertEqual((out["status"], out["error"]), (400, "input_error"))
        with contextlib.redirect_stderr(self.err):
            with mock.patch.object(self.kit, "todos", side_effect=RuntimeError(SECRET)):
                out = chat.handle(self.kit, self.token, {"type": "todos", "id": "2"})
        self.assertEqual((out["status"], out["message"]), (500, server.SAFE_MESSAGE))
        self.assertEqual(self.err.getvalue().splitlines(), ["counter error class=RuntimeError route=chat todos reason=unexpected_error"])


class BackgroundJobs(Base):
    def test_a_failing_round_is_logged_and_the_worker_goes_on(self):
        ran = []
        with contextlib.redirect_stderr(self.err), mock.patch.object(self.kit, "run_queue", side_effect=RuntimeError(SECRET)), \
                mock.patch("counter.core.reminders.deliver_due", side_effect=lambda *a, **k: ran.append("reminders")):
            server.background_round(self.kit, {})
        self.assertEqual(self.err.getvalue().splitlines(), ["counter error class=RuntimeError route=worker queue reason=job_failed"])
        self.assertEqual(ran, ["reminders"])

    def test_a_failing_event_handler_is_logged_with_its_event_type_only(self):
        with self.kit.db.tx() as c:
            outbox.emit(c, None, "thing.happened", {"note": SECRET})

        def handler(db, ev):
            raise OSError(SECRET)
        with contextlib.redirect_stderr(self.err):
            stats = outbox.run_pending(self.kit.db, {"thing.happened": [("h", handler)]})
        self.assertEqual(stats["retried"], 1)
        self.assertEqual(self.err.getvalue().splitlines(), ["counter error class=OSError route=event thing.happened reason=job_failed"])


class NarrowCatches(unittest.TestCase):
    """Each of these used to catch everything; a programming error now comes through."""

    def test_a_reader_that_is_late_or_unusable_is_no_proposal_and_a_bug_is_a_bug(self):
        self.assertEqual(shopdesk_engine.PROPOSAL_FAILED, (TimeoutError, ValueError))

        def bug(question, rules):
            raise RuntimeError("a bug in the hook")
        cleaned, text = shopdesk_engine.clean_rules([{"id": "P1", "keywords": ["pickup"], "answer": "Pickup is on Saturday.",
                                                      "effective_from": "2026-01-01"}], "2026-12-01")
        rules = shopdesk_engine.scoped({"store_key": "s", "channel": "counter", "rules": cleaned, "text": text})
        with self.assertRaises(RuntimeError):
            shopdesk_engine.decide("Can I collect in person", rules, "s", "counter", "2026-12-01", propose=bug)
        with self.assertRaises(RuntimeError):
            shopdesk_engine.decide("Do you do pickup", rules, "s", "counter", "2026-12-01", propose=bug)

    def test_two_readings_compared_by_a_function_with_a_bug(self):
        def bug(value):
            raise RuntimeError("a bug in the comparison")
        with self.assertRaises(RuntimeError):
            reader.compare({"a": 1}, {"a": 1}, {"a": bug})
        self.assertEqual(reader.compare({"a": "x"}, {"a": 3}, {"a": lambda v: v.strip()}), ({}, {"a": ["x", 3]}))
        self.assertEqual(reader.compare({"a": 1}, {"a": 1}, {"a": (lambda r: r["missing"], reader.as_printed)}), ({}, {"a": [None, None]}))

    def test_a_holiday_window_that_is_not_dates_does_not_apply(self):
        for value in ({}, {"purchase_from": 7, "purchase_to": "12-24", "fixed_deadline": "01-31"},
                      {"purchase_from": "11/01", "purchase_to": "12-24", "fixed_deadline": "01-31"},
                      {"purchase_from": "11-01", "purchase_to": "12-24", "fixed_deadline": None}):
            self.assertEqual(returnby_engine._holiday_window(value, date(2026, 12, 1)), (False, None), value)

    def test_an_email_date_that_cannot_be_read_is_left_out(self):
        for header in ("not a date", "", "32 Foo 2026 99:99:99 +0000", "Mon, 99 Dec 2026 10:00:00 +0000"):
            got = returnby_parse.parse_order(f"From: shop@shop.test\nDate: {header}\nSubject: Your order\n\nOrder #A-1\n", {})
            self.assertIsNone((got.get("order") or got).get("email_date"), header)

    def test_file_data_that_is_not_base64_is_an_input_error(self):
        for bad in ("***", 7, ["a"], {"a": 1}):
            with self.assertRaises(InputError):
                fineprint_store._page_inputs({"file_base64": bad})

    def test_a_zone_the_system_does_not_know_falls_back_to_the_fixed_rules_or_is_refused(self):
        noon = datetime(2026, 7, 1, 12, 0, tzinfo=timezone.utc)
        self.assertEqual(dates.to_local(noon, "America/New_York").hour, 8)
        for zone in ("Nowhere/At_All", "America", "../etc/passwd", ""):
            with self.assertRaises(ValueError):
                dates.to_local(noon, zone)


if __name__ == "__main__":
    unittest.main()
