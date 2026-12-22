"""Input a person can get wrong is answered with a 400 and its reason, never with an unexpected error."""
import json
import tempfile
import unittest

from fixtures import quotes as samples

from counter import server
from counter.core.kit import InputError
from counter.returnby import dates, resolve


class BadInput(unittest.TestCase):
    def test_days_that_are_not_a_number(self):
        for key in ("days_before", "ship_buffer_days"):
            with self.assertRaises(InputError):
                resolve._settings_for(None, {key: "abc"})
        self.assertEqual(resolve._settings_for(None, {"days_before": "3"})["days_before"], 3)

    def test_a_time_zone_nobody_has(self):
        from datetime import datetime, timezone
        with self.assertRaises(InputError):
            dates.to_local(datetime(2026, 1, 2, 3, tzinfo=timezone.utc), "Mars/Phobos")

    def test_a_body_that_is_not_text_or_holds_an_endless_number(self):
        for raw in (b'{"text":"\xff"}', b'{"n":' + b"9" * 5000 + b"}", b"{"):
            try:
                server._json_object(raw)
            except InputError:
                continue
            except Exception as exc:  # noqa: BLE001 - anything else is the failure this test is for
                self.fail(f"{type(exc).__name__} instead of InputError")

    def test_a_correction_to_a_field_that_is_not_there(self):
        with tempfile.TemporaryDirectory() as home:
            kit, platform = server.build(home)
            token = platform.respond("POST", "/session/anonymous", {}, None)[1]["token"]
            made = kit.call(token, "POST", "/quotes/evaluate", samples.evaluate_payload(1), purpose="evaluate_quote")
            with self.assertRaises(InputError):
                text_field = next(k for k, v in samples.evaluate_payload(1)["quote"].items() if isinstance(v, str))
                kit.correct(token, made["result_id"], {f"quote.{text_field}.0.x": 1})


if __name__ == "__main__":
    unittest.main()
