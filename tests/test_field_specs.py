"""Input checks at the gateway: every endpoint may declare the type and upper bound of each field; a payload is
checked once, before the handler, and a violation is an input error that names the field."""
import json
import shutil
import tempfile
import unittest
from unittest import mock

from counter import server
from counter.core import kit as core_kit
from counter.core.kit import Field, InputError, boolean, check_fields, check_general, items, number, obj, text, whole

SPECCED = ("deal", "quotedesk", "shopdesk", "slots")


class Fields(unittest.TestCase):
    def test_each_kind_takes_its_type_up_to_its_bound(self):
        cases = ((text(3), ["", "abc"], ["abcd", 3, None, ["a"]]), (whole(1, 5), [1, 5], [0, 6, True, 2.0, "3"]),
                 (number(0, 100), [0, 8.25, 100], [-1, 100.5, True, "8", float("nan"), float("inf")]),
                 (boolean(), [True, False], [0, 1, "true", None]), (items(2), [[], [1, 2]], [[1, 2, 3], "ab", {"a": 1}]),
                 (obj(), [{}, {"a": 1}], [[], "x", 3]))
        for field, good, bad in cases:
            for v in good:
                self.assertIsNone(field.problem(v), (field, v))
            for v in bad:
                self.assertIsInstance(field.problem(v), str, (field, v))

    def test_a_violation_names_the_field_and_says_what_it_must_be(self):
        spec = {"title": text(5), "count": whole(1, 9), "either": (text(2), items(2))}
        check_fields(spec, {"title": "short", "count": 9, "either": ["a"], "other": object()})
        check_fields(spec, {"title": None})                 # left out or null: `required` decides, not the spec
        check_fields(None, {"anything": 1})
        for payload, words in (({"title": "too long"}, "title must be text of at most 5 characters"),
                               ({"count": "3"}, "count must be a whole number from 1 to 9"),
                               ({"either": 7}, "either must be text of at most 2 characters, or a list of at most 2 items")):
            with self.assertRaises(InputError) as e:
                check_fields(spec, payload)
            self.assertEqual(str(e.exception), words)

    def test_the_general_caps_hold_for_any_payload(self):
        deep = {}
        cur = deep
        for _ in range(core_kit.MAX_DEPTH + 2):
            cur["a"] = {}
            cur = cur["a"]
        with self.assertRaises(InputError) as e:
            check_general({"quote": deep})
        self.assertIn("quote: nested more than", str(e.exception))
        lists = []
        for _ in range(core_kit.MAX_DEPTH + 2):
            lists = [lists]
        with self.assertRaises(InputError):
            check_general({"rows": lists})
        with mock.patch.object(core_kit, "MAX_STRING", 10):
            check_general({"note": "0123456789"})
            with self.assertRaises(InputError) as e:
                check_general({"note": ["ok", {"inner": "0123456789x"}]})
            self.assertIn("note: text is longer than 10 characters", str(e.exception))
        with self.assertRaises(InputError):
            check_general({"x" * (core_kit.MAX_NAME + 1): 1})
        check_general({"a": [1, 2.5, None, True, "text", {"b": []}]})


class Declared(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = tempfile.mkdtemp(prefix="dk-fields-")
        cls.kit, cls.platform = server.build(cls.home)

    @classmethod
    def tearDownClass(cls):
        cls.kit.db.close()
        shutil.rmtree(cls.home, ignore_errors=True)

    def test_every_endpoint_of_the_counter_and_the_shop_tools_declares_its_fields(self):
        seen = 0
        for name in SPECCED:
            for ep in self.kit.products[name].endpoints:
                with self.subTest(endpoint=f"{ep.method} {ep.path}"):
                    self.assertIsInstance(ep.fields, dict)
                    self.assertEqual([k for k in ep.required if k not in ep.fields], [], "a required input has no type and bound")
                    if ep.required:
                        self.assertTrue(ep.fields)
                    for spec in ep.fields.values():
                        for f in (spec if isinstance(spec, tuple) else (spec,)):
                            self.assertIsInstance(f, Field)
                            if f.kind in ("text", "whole", "number", "list"):
                                self.assertIsInstance(f.most, int)
                    seen += 1
        self.assertGreater(seen, 40)

    def test_every_platform_route_that_takes_a_body_declares_its_fields(self):
        posts = sorted(path for (method, path) in self.platform.routes if method == "POST")
        no_body = {"/session/anonymous"}
        self.assertEqual([p for p in posts if p not in server.BODY_FIELDS and p not in no_body], [])
        self.assertEqual([p for p in posts if p.startswith("/agents/") and not server.BODY_FIELDS[p]], [])
        self.assertEqual(sorted(set(server.BODY_FIELDS) - set(posts)), [])


class AtTheGateway(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="dk-fields-")
        self.kit, self.platform = server.build(self.home)
        self.token = self.kit.anonymous()["token"]

    def tearDown(self):
        self.kit.db.close()
        shutil.rmtree(self.home, ignore_errors=True)

    def test_a_tool_endpoint_is_checked_before_its_handler_runs(self):
        product, ep = self.kit.routes[("POST", "/deal/counters/open")]
        called = []
        with mock.patch.object(ep, "handler", lambda ctx, p: called.append(p) or {"ok": True}):
            for payload, field in (({"title": "x" * 121}, "title"), ({"title": ["a"]}, "title"), ({"title": "ok", "deep": [[[[]]]] * 1}, None)):
                if field:
                    with self.assertRaises(InputError) as e:
                        self.kit.call(self.token, "POST", "/deal/counters/open", payload, purpose="open_counter")
                    self.assertTrue(str(e.exception).startswith(field + " must be "))
            self.assertEqual(called, [])
            self.kit.call(self.token, "POST", "/deal/counters/open", {"title": "x" * 120}, purpose="open_counter")
            self.assertEqual(len(called), 1)

    def test_wrong_types_and_sizes_are_400_with_the_field_name_over_http_routes(self):
        cases = (("POST", "/deal/send", "send_message", {"deal_id": "d", "kind": "ask", "fields": "text"}, "fields"),
                 ("POST", "/deal/send", "send_message", {"deal_id": "d", "kind": "ask", "reply_to": "2"}, "reply_to"),
                 ("POST", "/deal/leave", "leave_deal", {"deal_id": "d", "confirm": "true"}, "confirm"),
                 ("POST", "/quotedesk/reprice", "answer_counter_offer", {"quote_id": "q", "offer_total_minor": -1}, "offer_total_minor"),
                 ("POST", "/quotedesk/estimate", "prepare_estimate",
                  {"job_id": "J", "customer": "C", "request": "x" * 4001, "valid_until": "2026-12-31"}, "request"),
                 ("POST", "/shopdesk/answer", "answer_customer", {"thread_id": "t", "channel": "chat", "message": "m" * 2001}, "message"),
                 ("POST", "/shopdesk/rules", "publish_shop_rules", {"store": "s", "channel": "chat", "rules": {"a": 1}}, "rules"),
                 ("POST", "/slots/hold", "hold_slot", {"slot_ref": "s", "hold_key": "k" * 201}, "hold_key"),
                 ("POST", "/slots/hold", "hold_slot", {"slot_ref": "s", "hold_key": "key-12345", "check_only": 1}, "check_only"),
                 ("POST", "/slots/resources", "set_slot_resource",
                  {"name": "bay", "zone": "UTC", "slot_minutes": 99999, "buffer_minutes": 0, "hours": {"mon": [["09:00", "17:00"]]}}, "slot_minutes"),
                 ("POST", "/agents/buyer/approve", None, {"deal_id": "d", "evaluation_id": "e", "confirm": "yes"}, "confirm"),
                 ("POST", "/agents/buyer/step", None, {"deal_id": "d", "purchase_order": "a title"}, "purchase_order"),
                 ("POST", "/agents/buyer/claims", None, {"deal_id": "d", "seq": "1", "sources": ["s"]}, "seq"),
                 ("POST", "/agents/shop/step", None, {"deal_id": "d", "valid_days": 1000}, "valid_days"),
                 ("POST", "/agents/shop/invoice", None, {"deal_id": "d", "confirm": 1}, "confirm"),
                 ("POST", "/support", None, {"topic": "other", "message": "m" * 20_001}, "message"),
                 ("POST", "/search", None, {"text": "t" * 2001}, "text"),
                 ("POST", "/dossiers", None, {"title": {"a": 1}}, "title"),
                 ("POST", "/links/propose", None, {"result_id": "r", "to_product": "returnby", "values": []}, "values"),
                 ("POST", "/results/res_x/correct", None, {"corrections": "all of it"}, "corrections"))
        for method, path, purpose, body, field in cases:
            with self.subTest(route=path, field=field):
                code, out = self.platform.respond(method, path, self.token, json.dumps(body), purpose=purpose)
                self.assertEqual((code, out["error"]), (400, "input_error"))
                self.assertTrue(out["message"].startswith(field + " must be "), out["message"])

    def test_a_body_nested_too_deep_is_refused_on_any_route(self):
        deep = "[" * 40 + "]" * 40
        for path, purpose in (("/search", None), ("/deal/counters/open", "open_counter"), ("/results/res_x/correct", None)):
            code, out = self.platform.respond("POST", path, self.token, '{"text": "x", "title": "x", "more": ' + deep + "}", purpose=purpose)
            self.assertEqual((code, out["error"]), (400, "input_error"), path)
            self.assertIn("more: nested more than", out["message"])


if __name__ == "__main__":
    unittest.main()
