"""P4.7: a negation followed by an exception is a term to verify, never 'does not apply'; amounts written as words or with
a suffix currency are read or flagged."""
import unittest

from counter.fineprint import engine, rules, textdoc


def review(sentence: str) -> dict:
    return engine.review(textdoc.build([{"page": 1, "kind": "text", "text": "1. Terms\n" + sentence}]))


class NegationExceptionTest(unittest.TestCase):
    CASES = [
        ("We do not sell your personal information, except to our advertising partners.", "data_sharing", None),
        ("No early termination fee applies, except that a $200 fee applies if you leave in the first six months.", "early_termination_fee", 20000),
        ("We will not charge an early termination fee unless you cancel during the first year, in which case the fee is $100.",
         "early_termination_fee", 10000),
    ]

    def test_exception_becomes_a_card_to_verify(self):
        for sentence, ctype, minor in self.CASES:
            with self.subTest(sentence=sentence):
                r = review(sentence)
                self.assertEqual([n for n in r["negated"] if n.get("type") == ctype], [])
                cards = [c for c in r["cards"] if c["type"] == ctype]
                self.assertEqual(len(cards), 1)
                self.assertEqual(cards[0]["status"], "to_verify")
                self.assertTrue(cards[0]["negation_exception"])
                self.assertTrue(any("exception" in x for x in cards[0]["reasons"]))
                if minor:
                    self.assertIn(minor, [a["minor"] for a in cards[0]["values"]["amounts"]])

    def test_classifier_and_helper(self):
        s = "We do not sell your personal information, except to our advertising partners."
        self.assertEqual(rules.classify_sentence(s)["data_sharing"], "positive")
        self.assertEqual(rules.negation_exception("data_sharing", s), "except to our advertising partners")

    def test_plain_negations_still_apply(self):
        for s in ("We do not sell your personal information.", "No early termination fee applies to this plan.",
                  "The monthly price will not increase during the term."):
            with self.subTest(s=s):
                self.assertEqual(review(s)["cards"], [])

    def test_exception_before_negation_is_not_one(self):
        self.assertIsNone(rules.negation_exception("early_termination_fee",
                                                   "Except as stated in the order form, no early termination fee applies."))


class AmountWordingTest(unittest.TestCase):
    def amounts(self, sentence):
        return [a for c in review(sentence)["cards"] for a in c["values"]["amounts"]]

    def test_suffix_and_prefix_currency(self):
        for s in ("If you cancel early you must pay an early termination fee of 250 dollars.",
                  "If you cancel early you must pay an early termination fee of USD 250.",
                  "If you cancel early you must pay an early termination fee of 250 USD."):
            with self.subTest(s=s):
                self.assertEqual([a["minor"] for a in self.amounts(s)], [25000])

    def test_words_only_amount_is_flagged_to_verify(self):
        r = review("If you cancel early you must pay an early termination fee of two hundred fifty dollars.")
        card = r["cards"][0]
        self.assertEqual(card["status"], "to_verify")
        amt = card["values"]["amounts"][0]
        self.assertIsNone(amt["minor"])
        self.assertEqual(amt["readings"], [25000])
        self.assertTrue(any("in words" in x for x in card["reasons"]))

    def test_dollar_sign_and_word_counts_once(self):
        self.assertEqual([a["minor"] for a in self.amounts("An early termination fee of $250 dollars applies.")], [25000])


if __name__ == "__main__":
    unittest.main()
