"""The buyer's agent: a yes needs the agent's own check of the quote, and a shop cannot make the buyer's tools read
message after message without end."""
from __future__ import annotations

import unittest

from counter.agents import buyer as buyer_agent
from counter.core.kit import InputError

from test_agent_buyer_tools import CATALOGUE, PO, Base


class TheBuyersYes(Base):
    def test_a_saved_result_that_is_not_the_quotes_check_is_refused_in_plain_words(self):
        self.quote()
        seq = self.send(self.shop, "answer", {"text": CATALOGUE})
        out = self.agent.step(self.deal, PO)
        scam = next(c for c in out["checked"] if c["tool"] == "scamcheck" and c["about"] == seq)
        for not_a_check in (scam["result_id"], ["res_1"], 7):
            with self.assertRaises(InputError) as e:
                self.agent.approve(self.deal, not_a_check, True)
            self.assertIn("evaluation_id", str(e.exception))
        self.assertEqual(self.thread()["stage"]["accepted"], None)
        ask = next(n for n in out["needs_you"] if n["what"] == "approve")
        self.assertEqual(self.agent.approve(self.deal, ask["evaluation_id"], True)["accepted"]["total_minor"], ask["total_minor"])


class AutomaticRunsHaveALimit(Base):
    def test_scam_check_reads_twenty_messages_of_a_deal_and_lists_the_rest_as_not_checked(self):
        self.quote()
        sent = [self.send(self.shop, "answer", {"text": f"{CATALOGUE}/{n}"}) for n in range(buyer_agent.AUTO_RUNS + 2)]
        out = self.agent.step(self.deal, PO)
        rows = [c for c in out["checked"] if c["tool"] == "scamcheck"]
        self.assertEqual([c["about"] for c in rows], sent)
        self.assertEqual(len(self.kit.results(self.buyer, "scamcheck")), buyer_agent.AUTO_RUNS)
        for c in rows[buyer_agent.AUTO_RUNS:]:
            self.assertEqual((c["status"], c["result_id"]), ("not_checked", None))
            self.assertIn("not checked: Scam Check already read 20 messages of this deal", c["open"][0])
        again = self.agent.step(self.deal, PO)          # nothing more is read on the next step either
        self.assertEqual([c["status"] for c in again["checked"] if c["tool"] == "scamcheck"], [c["status"] for c in rows])
        self.assertEqual(len(self.kit.results(self.buyer, "scamcheck")), buyer_agent.AUTO_RUNS)

    def test_fine_print_has_the_same_limit_of_its_own(self):
        old = buyer_agent.AUTO_RUNS
        buyer_agent.AUTO_RUNS = 2
        try:
            for v in (1, 2, 3):
                self.send(self.shop, "quote", {"quote_ref": "Q-7", "version": v, "text": "Lamp: $10.00\nTotal: $10.00", "currency": "USD", "total_minor": 1000,
                                               "valid_until": "2026-12-20", "terms_text": f"Terms, version {v}: the buyer may cancel within 14 days."})
            out = self.agent.step(self.deal, PO)
        finally:
            buyer_agent.AUTO_RUNS = old
        self.assertEqual([c["status"] == "not_checked" for c in out["checked"] if c["tool"] == "fineprint"], [False, False, True])
        self.assertEqual(len(self.kit.results(self.buyer, "fineprint")), 2)


if __name__ == "__main__":
    unittest.main()
