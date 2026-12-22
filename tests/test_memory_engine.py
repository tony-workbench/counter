"""The memory's rules without the gateway: who gets which value. A seeded matrix of agents, topics and tasks runs
random grants, revokes, writes, answers and forgets, and after every step checks every agent against a separate, much
simpler model of the rules; an agent must never get a value it was not granted."""
from __future__ import annotations

import random
import shutil
import tempfile
import unittest

from counter.core.ids import pin_clock
from counter.core.kit import Context, Toolkit
from counter.memory import engine
from counter.memory.engine import USER, Refused
from counter.memory.service import PRODUCT

AGENTS = ("buyer_agent", "shop_agent", "haggle", "returnby")
TOPICS = ("budget", "allergies", "pets", "split_group", "delivery_times")
TASKS = ("deal-1", "deal-2")
SEED = 20261221
CASES = 600


class Base(unittest.TestCase):
    def setUp(self):
        pin_clock("2026-12-21T12:00:00Z")
        self.tmp = tempfile.mkdtemp(prefix="mem-")
        self.kit = Toolkit(self.tmp).register(PRODUCT)
        self.ctx = self.workspace()

    def tearDown(self):
        pin_clock(None)
        self.kit.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def workspace(self) -> Context:
        return Context(self.kit, {"workspace_id": self.kit.anonymous()["workspace_id"]}, PRODUCT, None)

    def got(self, agent, topics, task=None, ctx=None):
        out = engine.recall(ctx or self.ctx, agent, "self", list(topics), task)
        return {i["topic"]: i["value"] for i in out["items"]}

    def refused(self, code, fn, *a, **k):
        with self.assertRaises(Refused) as e:
            fn(*a, **k)
        self.assertEqual(e.exception.code, code)


class Sharing(Base):
    def test_an_agent_that_was_not_named_gets_nothing(self):
        engine.remember(self.ctx, USER, None, "pets", "two dogs")
        engine.grant(self.ctx, USER, "buyer_agent", ["pets"])
        self.assertEqual(self.got("buyer_agent", TOPICS), {"pets": "two dogs"})
        for other in AGENTS[1:]:
            out = engine.recall(self.ctx, other, None, list(TOPICS))
            self.assertEqual((out["items"], out["missing"]), ([], list(TOPICS)))

    def test_a_grant_covers_only_the_topics_it_names(self):
        for t in TOPICS:
            engine.remember(self.ctx, USER, None, t, "v-" + t)
        engine.grant(self.ctx, USER, "shop_agent", ["pets", "delivery_times"])
        self.assertEqual(self.got("shop_agent", TOPICS), {"pets": "v-pets", "delivery_times": "v-delivery_times"})

    def test_only_the_user_grants_and_revokes(self):
        for who in (*AGENTS, "someone", ""):
            self.refused("not_user", engine.grant, self.ctx, who, "buyer_agent", ["pets"])
            self.refused("not_user", engine.revoke, self.ctx, who, "buyer_agent")
            self.refused("not_user", engine.forget, self.ctx, who, None, "pets")
            self.refused("not_user", engine.confirm, self.ctx, who, "rec_x", True)
        self.assertEqual(engine.grants(self.ctx), [])
        self.refused("bad_request", engine.grant, self.ctx, USER, "buyer_agent", [])
        self.refused("bad_request", engine.grant, self.ctx, USER, "", ["pets"])

    def test_revoke_one_topic_then_every_topic(self):
        engine.grant(self.ctx, USER, "buyer_agent", ["pets", "budget", "allergies"])
        for t in ("pets", "budget", "allergies"):
            engine.remember(self.ctx, USER, None, t, "v-" + t)
        self.assertEqual(engine.revoke(self.ctx, USER, "buyer_agent", ["budget"])["topics"], ["budget"])
        self.assertEqual(sorted(self.got("buyer_agent", TOPICS)), ["allergies", "pets"])
        self.assertEqual(engine.revoke(self.ctx, USER, "buyer_agent")["topics"], ["allergies", "pets"])
        self.assertEqual(self.got("buyer_agent", TOPICS), {})
        self.assertEqual(self.got(USER, TOPICS), {"pets": "v-pets", "budget": "v-budget", "allergies": "v-allergies"})   # the values stay

    def test_revoking_one_agent_leaves_the_others(self):
        engine.remember(self.ctx, USER, None, "pets", "a cat")
        for a in AGENTS:
            engine.grant(self.ctx, USER, a, ["pets"])
        engine.revoke(self.ctx, USER, "haggle", ["pets"])
        self.assertEqual([bool(self.got(a, ["pets"])) for a in AGENTS], [True, True, False, True])

    def test_what_an_agent_hears_without_a_grant_stays_in_its_own_notes(self):
        w = engine.remember(self.ctx, "buyer_agent", None, "pets", "a parrot")
        self.assertEqual((w["in"], w["shared"]), ("buyer_agent's own notes", False))
        self.assertEqual(self.got("buyer_agent", ["pets"]), {"pets": "a parrot"})
        for other in (USER, *AGENTS[1:]):
            self.assertEqual(self.got(other, ["pets"]), {})
        # a later grant points the agent at the user's memory, which does not hold the note
        engine.grant(self.ctx, USER, "buyer_agent", ["pets"])
        self.assertEqual(self.got("buyer_agent", ["pets"]), {})
        self.assertEqual([v["kept_in"] for v in engine.export(self.ctx)["values"]], ["buyer_agent's own notes"])

    def test_said_once_to_one_agent_every_chosen_agent_knows_it_and_who_heard_it(self):
        for a in ("buyer_agent", "shop_agent"):
            engine.grant(self.ctx, USER, a, ["pets"])
        engine.remember(self.ctx, "buyer_agent", None, "pets", "two dogs", words="I have two dogs", words_range=[0, 15], source="user_said")
        item = engine.recall(self.ctx, "shop_agent", None, ["pets"])["items"][0]
        self.assertEqual((item["value"], item["heard_by"], item["words"], item["version"], item["shared"], item["scope"]),
                         ("two dogs", "buyer_agent", "I have two dogs", 1, True, "from_now_on"))
        self.assertEqual(self.got("haggle", ["pets"]), {})

    def test_a_read_only_grant_cannot_change_a_lasting_value(self):
        engine.remember(self.ctx, USER, None, "pets", "a cat")
        engine.grant(self.ctx, USER, "shop_agent", ["pets"], write=False)
        self.refused("read_only", engine.remember, self.ctx, "shop_agent", None, "pets", "no pets")
        self.assertEqual(self.got("shop_agent", ["pets"]), {"pets": "a cat"})
        engine.remember(self.ctx, "shop_agent", None, "pets", "the cat is away", scope="this_time", task_id="deal-1")
        self.assertEqual(self.got("shop_agent", ["pets"], "deal-1"), {"pets": "the cat is away"})
        self.assertEqual(self.got("buyer_agent", ["pets"], "deal-1"), {})
        engine.grant(self.ctx, USER, "shop_agent", ["pets"], write=True)
        self.assertEqual(engine.remember(self.ctx, "shop_agent", None, "pets", "two cats")["version"], 2)


class Scopes(Base):
    def setUp(self):
        super().setUp()
        for a in AGENTS:
            engine.grant(self.ctx, USER, a, ["budget", "delivery_times"])

    def test_this_time_stays_with_one_agent_and_one_task(self):
        engine.remember(self.ctx, "buyer_agent", None, "budget", "50", scope="from_now_on")
        engine.remember(self.ctx, "buyer_agent", None, "budget", "200", scope="this_time", task_id="deal-1")
        self.assertEqual(self.got("buyer_agent", ["budget"], "deal-1"), {"budget": "200"})
        self.assertEqual(self.got("buyer_agent", ["budget"], "deal-2"), {"budget": "50"})
        self.assertEqual(self.got("buyer_agent", ["budget"]), {"budget": "50"})
        for other in AGENTS[1:]:
            self.assertEqual(self.got(other, ["budget"], "deal-1"), {"budget": "50"})
        self.assertEqual(self.got(USER, ["budget"], "deal-1"), {"budget": "50"})

    def test_a_this_time_value_with_no_lasting_one_reaches_nobody_else(self):
        engine.remember(self.ctx, "shop_agent", None, "delivery_times", "after 6pm", scope="this_time", task_id="deal-1")
        self.assertEqual(self.got("shop_agent", ["delivery_times"], "deal-1"), {"delivery_times": "after 6pm"})
        for agent, task in (("shop_agent", "deal-2"), ("shop_agent", None), ("buyer_agent", "deal-1"), (USER, "deal-1")):
            self.assertEqual(self.got(agent, ["delivery_times"], task), {})

    def test_scope_and_task_are_checked(self):
        self.refused("bad_request", engine.remember, self.ctx, "buyer_agent", None, "budget", "50", scope="this_time")
        self.refused("bad_request", engine.remember, self.ctx, "buyer_agent", None, "budget", "50", scope="forever")
        self.refused("bad_request", engine.remember, self.ctx, "buyer_agent", None, "budget", None)
        self.refused("bad_request", engine.remember, self.ctx, "buyer_agent", None, "budget", "x" * 9000)

    def test_versions_count_up_and_a_stale_write_is_refused(self):
        self.assertEqual(engine.remember(self.ctx, USER, None, "budget", "50")["version"], 1)
        self.assertEqual(engine.remember(self.ctx, "buyer_agent", None, "budget", "60", expected_version=1)["version"], 2)
        self.refused("stale_version", engine.remember, self.ctx, "shop_agent", None, "budget", "70", expected_version=1)
        item = engine.recall(self.ctx, "shop_agent", None, ["budget"])["items"][0]
        self.assertEqual((item["value"], item["version"], item["heard_by"]), ("60", 2, "buyer_agent"))
        history = engine.export(self.ctx)["values"][0]["history"]
        self.assertEqual([(h["version"], h["value"], h["heard_by"]) for h in history], [(1, "50", USER), (2, "60", "buyer_agent")])

    def test_a_subject_is_its_own_memory(self):
        engine.remember(self.ctx, "shop_agent", "Customer-17", "delivery_times", "weekends")
        engine.remember(self.ctx, "shop_agent", "customer-18", "delivery_times", "mornings")
        self.assertEqual(engine.recall(self.ctx, "shop_agent", " customer-17 ", ["delivery_times"])["items"][0]["value"], "weekends")
        self.assertEqual(self.got("shop_agent", ["delivery_times"]), {})
        engine.forget(self.ctx, USER, "customer-17", "delivery_times")
        self.assertEqual(engine.recall(self.ctx, "shop_agent", "customer-17", ["delivery_times"])["missing"], ["delivery_times"])
        self.assertEqual(engine.recall(self.ctx, "shop_agent", "customer-18", ["delivery_times"])["items"][0]["value"], "mornings")


class PendingAndForget(Base):
    CAND = {"topic": "allergies", "value": "peanuts", "scope": "from_now_on", "words": "I'm allergic to peanuts", "words_range": [0, 23]}

    def setUp(self):
        super().setUp()
        for a in AGENTS[:2]:
            engine.grant(self.ctx, USER, a, ["allergies", "budget"])

    def test_a_waiting_value_is_not_a_value_until_the_user_says_yes(self):
        w = engine.add_pending(self.ctx, "buyer_agent", None, self.CAND, "sensitive")
        for a in (USER, *AGENTS):
            self.assertEqual(self.got(a, ["allergies"]), {})
        self.assertEqual([p["pending_id"] for p in engine.pending(self.ctx)], [w["pending_id"]])
        out = engine.confirm(self.ctx, USER, w["pending_id"], True)
        self.assertEqual((out["saved"], out["version"], out["heard_by"]), (True, 1, "buyer_agent"))
        item = engine.recall(self.ctx, "shop_agent", None, ["allergies"])["items"][0]
        self.assertEqual((item["value"], item["source"], item["heard_by"], item["words"]), ("peanuts", "user_confirmed", "buyer_agent", self.CAND["words"]))
        self.assertEqual(engine.pending(self.ctx), [])
        self.assertIsNone(engine.confirm(self.ctx, USER, w["pending_id"], True))      # answered once

    def test_no_drops_it_for_good(self):
        w = engine.add_pending(self.ctx, "buyer_agent", None, self.CAND, "sensitive")
        self.assertEqual(engine.confirm(self.ctx, USER, w["pending_id"], False)["saved"], False)
        self.assertEqual((self.got("buyer_agent", ["allergies"]), engine.pending(self.ctx)), ({}, []))
        self.assertIsNone(engine.confirm(self.ctx, USER, w["pending_id"], True))

    def test_forget_erases_for_every_agent_with_history_and_pending(self):
        engine.remember(self.ctx, "buyer_agent", None, "allergies", "peanuts")
        engine.remember(self.ctx, "shop_agent", None, "allergies", "peanuts and shellfish")
        engine.remember(self.ctx, "shop_agent", None, "allergies", "none today", scope="this_time", task_id="deal-1")
        engine.remember(self.ctx, "haggle", None, "allergies", "a private note")          # haggle has no grant: its own notes
        engine.remember(self.ctx, USER, None, "budget", "50")
        w = engine.add_pending(self.ctx, "buyer_agent", None, {**self.CAND, "value": "eggs"}, "sensitive")
        out = engine.forget(self.ctx, USER, None, "allergies")
        self.assertEqual((out["removed"], out["pending_dropped"]), (3, 1))
        for a in (USER, *AGENTS):
            for task in (None, *TASKS):
                self.assertEqual(self.got(a, ["allergies"], task), {})
        self.assertIsNone(engine.confirm(self.ctx, USER, w["pending_id"], True))          # a late yes brings nothing back
        export = engine.export(self.ctx)
        self.assertEqual([(v["topic"], v["value"]) for v in export["values"]], [("budget", "50")])
        rows = self.kit.db.query("SELECT body_json FROM records WHERE product='memory'")
        self.assertFalse(any(word in r["body_json"] for r in rows for word in ("peanuts", "shellfish", "private note", "eggs")))
        self.assertEqual(engine.remember(self.ctx, "buyer_agent", None, "allergies", "sesame")["version"], 1)   # the history is gone too

    def test_nothing_passes_between_workspaces(self):
        other = self.workspace()
        engine.remember(self.ctx, "buyer_agent", None, "allergies", "peanuts")
        w = engine.add_pending(self.ctx, "buyer_agent", None, self.CAND, "sensitive")
        engine.grant(other, USER, "buyer_agent", ["allergies"])
        self.assertEqual(self.got("buyer_agent", ["allergies"], ctx=other), {})
        self.assertEqual(self.got(USER, ["allergies"], ctx=other), {})
        self.assertEqual((engine.pending(other), engine.export(other)["values"]), ([], []))
        self.assertIsNone(engine.confirm(other, USER, w["pending_id"], True))
        self.assertEqual(engine.forget(other, USER, None, "allergies")["removed"], 0)
        self.assertEqual(engine.revoke(other, USER, "buyer_agent")["topics"], ["allergies"])
        self.assertEqual(self.got("shop_agent", ["allergies"]), {"allergies": "peanuts"})     # the first workspace is untouched
        self.assertEqual(len(engine.grants(self.ctx)), 4)


class Model:
    """A second, much simpler statement of the rules, kept in plain dicts, to check the engine against."""

    def __init__(self):
        self.grants, self.lasting, self.this_time, self.waiting, self.origin = {}, {}, {}, {}, {}

    def space(self, who, topic):
        return USER if who == USER or (who, topic) in self.grants else who

    def write(self, who, topic, value, scope, task):
        space = self.space(who, topic)
        if who != USER and space == USER and not self.grants[(who, topic)] and scope == "from_now_on":
            return False
        if scope == "from_now_on":
            self.lasting[(space, topic)] = value
        else:
            self.this_time[(space, topic, who, task)] = value
        self.origin[value] = {"space": space, "topic": topic, "scope": scope, "who": who, "task": task}
        return True

    def read(self, who, topic, task):
        space = self.space(who, topic)
        if task and (space, topic, who, task) in self.this_time:
            return self.this_time[(space, topic, who, task)]
        return self.lasting.get((space, topic))

    def forget(self, topic):
        self.lasting = {k: v for k, v in self.lasting.items() if k[1] != topic}
        self.this_time = {k: v for k, v in self.this_time.items() if k[1] != topic}
        self.waiting = {k: v for k, v in self.waiting.items() if v["topic"] != topic}


class SeededMatrix(Base):
    """CASES generated cases. Each is a fresh workspace and a random run of grants, revokes, writes, waiting values,
    answers and forgets; after every step every agent is asked for every topic in every task."""

    def step(self, rng, ctx, model, n):
        op = rng.choice(("grant", "grant", "revoke", "revoke_all", "write", "write", "write", "wait", "answer", "forget"))
        agent, topic = rng.choice(AGENTS), rng.choice(TOPICS)
        who = rng.choice((USER, *AGENTS))
        scope = rng.choice(engine.SCOPES)
        task = rng.choice(TASKS) if scope == "this_time" else None
        value = f"v{n}"
        if op == "grant":
            write = rng.random() < 0.7
            topics = rng.sample(TOPICS, rng.randint(1, 3))
            engine.grant(ctx, USER, agent, topics, write=write)
            model.grants.update({(agent, t): write for t in topics})
        elif op == "revoke":
            engine.revoke(ctx, USER, agent, [topic])
            model.grants.pop((agent, topic), None)
        elif op == "revoke_all":
            engine.revoke(ctx, USER, agent)
            model.grants = {k: v for k, v in model.grants.items() if k[0] != agent}
        elif op == "write":
            expect = model.write(who, topic, value, scope, task)
            try:
                engine.remember(ctx, who, None, topic, value, scope=scope, task_id=task)
                self.assertTrue(expect, "the engine saved a write the rules refuse")
            except Refused as exc:
                self.assertEqual((expect, exc.code), (False, "read_only"))
        elif op == "wait":
            w = engine.add_pending(ctx, who, None, {"topic": topic, "value": value, "scope": scope}, "sensitive", task)
            model.waiting[w["pending_id"]] = {"who": who, "topic": topic, "value": value, "scope": scope, "task": task}
        elif op == "answer" and model.waiting:
            pid = rng.choice(sorted(model.waiting))
            w, yes = model.waiting[pid], rng.random() < 0.6
            saved = yes and model.write(w["who"], w["topic"], w["value"], w["scope"], w["task"])
            try:
                self.assertEqual(engine.confirm(ctx, USER, pid, yes)["saved"], bool(saved))
                del model.waiting[pid]
            except Refused as exc:
                self.assertEqual((saved, exc.code), (False, "read_only"))      # it keeps waiting
        elif op == "forget":
            self.assertEqual(engine.forget(ctx, USER, None, topic)["pending_dropped"], sum(1 for w in model.waiting.values() if w["topic"] == topic))
            model.forget(topic)
        return op

    def check(self, ctx, model):
        """Every agent, every topic, every task: exactly what the rules give, and never more than was granted."""
        checks = 0
        waiting = {w["value"] for w in model.waiting.values()}
        for who in (USER, *AGENTS):
            for task in (None, *TASKS):
                out = engine.recall(ctx, who, None, list(TOPICS), task)
                got = {i["topic"]: i for i in out["items"]}
                self.assertEqual(sorted([*got, *out["missing"]]), sorted(TOPICS))
                for topic in TOPICS:
                    checks += 1
                    value = got[topic]["value"] if topic in got else None
                    self.assertEqual(value, model.read(who, topic, task), (who, topic, task))
                    if value is None:
                        continue
                    o = model.origin[value]
                    self.assertEqual(o["topic"], topic)
                    self.assertNotIn(value, waiting)
                    granted = who == USER or (who, topic) in model.grants
                    if o["space"] == USER:
                        self.assertTrue(granted, f"{who} got {topic} from the user's memory without a grant")
                    else:
                        self.assertEqual((o["space"], granted), (who, False), f"{who} got another agent's own note")
                    if o["scope"] == "this_time":
                        self.assertEqual((o["who"], o["task"]), (who, task), f"{who} got a this-time value of another agent or task")
                    self.assertEqual(got[topic]["shared"], who != USER and o["space"] == USER)
        return checks

    def test_no_agent_ever_gets_a_value_it_was_not_granted(self):
        rng = random.Random(SEED)
        checks, seen, n = 0, {}, 0
        for case in range(CASES):
            ctx, model = self.workspace(), Model()
            for _ in range(rng.randint(4, 9)):
                n += 1
                op = self.step(rng, ctx, model, n)
                seen[op] = seen.get(op, 0) + 1
            checks += self.check(ctx, model)
            if case % 20 == 0:          # and the grants themselves are exactly what the user set
                self.assertEqual({(g["agent"], g["topic"]): g["access"] == "write" for g in engine.grants(ctx)}, model.grants)
        self.assertEqual(CASES, 600)
        self.assertGreaterEqual(checks, CASES * len(TOPICS) * (len(AGENTS) + 1) * 3)
        self.assertTrue(all(seen.get(op, 0) > 100 for op in ("grant", "revoke", "revoke_all", "write", "wait", "answer", "forget")), seen)

    def test_every_step_of_a_long_run_in_one_workspace(self):
        rng = random.Random(SEED + 1)
        ctx, model = self.workspace(), Model()
        for n in range(1, 121):
            self.step(rng, ctx, model, 100000 + n)
            self.check(ctx, model)


if __name__ == "__main__":
    unittest.main()
