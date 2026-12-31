"""The second tree, with a judge that follows a script.   python3 -m unittest discover tests"""
import collections
import contextlib
import io
import json
import pathlib
import re
import sys
import time
import unittest

import test_tree
from fake_engine import FakeEngine, verdict

sys.path.insert(0, str(test_tree.SCRIPTS))
import engine as engines  # noqa: E402
import settle  # noqa: E402
from review import Review  # noqa: E402
from tree import Code  # noqa: E402

JUDGE = pathlib.Path(__file__).resolve().parent.parent / "skills/gatlingtree/review/judge.md"
BUG = dict(severity="major", location="src/orders/save.py, apply_discount", evidence="total -= order.discount", explanation="A big discount makes the total negative.")
LEAK = dict(severity="major", location="src/store/store.py, write_row", evidence="connection.close()", explanation="Not closed when put fails.")
GUESS = dict(severity="major", location="src/orders/checkout.py, checkout", evidence="nobody ever wrote this", explanation="It looks wrong.")
SMALL = dict(severity="minor", location="src/store/store.py, open_table", evidence='path = "data/" + name', explanation="The folder is fixed.")


def reviewers(ask, body):
    """The first tree's answers: two passes find the bug, one finds the leak, one makes something up, and one is minor."""
    for name, words, passes in (("apply_discount", BUG, ("right for every", "lose")), ("write_row", LEAK, ("lose",)), ("checkout", GUESS, ("callers",)), ("open_table", SMALL, ("lose", "callers"))):
        if "`%s`" % name in ask and any(p in ask for p in passes):
            return verdict("issue", **words), "stop"
    return verdict("clean"), "stop"


def ruling(holds, severity="none", reason="Read it.", deciding="src/a.py:1 x", title="The thing is wrong."):
    return {"calls": [("verdict", dict(holds=holds, severity=severity, title=title, reason=reason, deciding=deciding))]}, "tool_calls"


class Settling(test_tree.Shop):
    def first_tree(self, answer=reviewers, *walk, expect=0, **more):
        (self.folder / "judge.md").write_text(JUDGE.read_text())
        self.index()
        self.fake = FakeEngine(answer=answer)
        self.addCleanup(self.fake.close)
        self.settings(engine={"url": self.fake.url, "model": "small", "slots": 8}, **more)
        self.run_script("tree.py")
        self.run_script("walk.py", *walk, expect=expect)

    def judge(self, answer, *args, expect=0, engine=None, **settings):
        self.big = engine or FakeEngine(answer=answer)
        self.addCleanup(self.big.close)
        self.settings(engine={"url": self.fake.url, "model": "small", "slots": 8}, judge=dict({"url": self.big.url, "model": "big", "slots": 4}, **settings))
        out = self.run_script("settle.py", *args, expect=expect)
        self.verdicts = json.loads((self.folder / "verdicts.json").read_text())
        return out, (self.folder / "report.md").read_text()

    def empty_walk(self, answer):
        self.first_tree(answer, "--tries", "1", "--only", "src/orders/save.py", expect=1)
        self.run_script("collect.py")
        findings = json.loads((self.folder / "findings.json").read_text())
        self.assertEqual(findings["covered"], 0)
        self.assertGreater(findings["failed"], 0)

    @staticmethod
    def about(body):
        """Which problem this conversation is on, and what the tools have shown so far."""
        ask = next(m["content"] for m in body["messages"] if m["role"] == "user" and m["content"].startswith("Settle this"))
        return re.search(r"Where: \S+, (\w+)", ask).group(1), [m["content"] for m in body["messages"] if m["role"] == "tool"], ask

    def test_it_looks_things_up_then_decides(self):
        self.first_tree()
        shown = []

        def answer(_, body):
            name, seen, ask = self.about(body)
            if name == "apply_discount":
                if not seen:
                    return {"calls": [("search", {"pattern": r"apply_discount\("}), ("read", {"path": "tests/test_save.py"})]}, "tool_calls"
                shown.append((seen, ask))
                return ruling("real", "major", "Nothing stops it going below zero.", "src/orders/save.py:14 total -= order.discount", "A big discount makes the total negative.")
            return ruling("not_real", reason="It is fine.")
        out, report = self.judge(answer)
        self.assertEqual([(v["about"], v["decided"], v["severity"], len(v["checks"])) for v in self.verdicts],
                         [("apply_discount", "real", "major", 2), ("checkout", "not_real", "none", 2), ("write_row", "not_real", "none", 2)])
        seen, ask = shown[0]
        self.assertIn("src/orders/save.py:7: total = apply_discount(order)", seen[0])
        self.assertIn("    3      assert apply_discount(order) == 7", seen[1])
        self.assertIn("- Pass 1: A big discount makes the total negative.", ask)
        self.assertIn("1 of 3 passes on this question didn't report it", ask)
        self.assertNotIn("major", ask)                                                       # it rates the problem for itself
        self.assertIn("**Real and serious: 1. Real but minor: 0.**\n\nThat comes from 3 reports checked against the code. Not real: 2.\n", report)
        self.assertIn("### 1. A big discount makes the total negative\n", report)
        self.assertIn("src/orders/save.py:14 total -= order.discount", report)
        self.assertIn("## Checked and Rejected\n\n2. **The thing is wrong** (`src/orders/checkout.py`, `checkout`, correctness). Checks: not real, not real. It is fine. Decided at `src/a.py:1`.\n3. ", report)
        self.assertIn("rated minor, and so not checked: 1.", report)
        self.assertIn("asked 20 questions about 3 files", report)
        self.assertEqual(self.verdicts[0]["checks"][0]["looks"], 2)

    def test_it_shows_that_it_is_getting_somewhere(self):
        self.first_tree()

        def slow(_, body):
            time.sleep(.4)
            return ruling("not_real") if len(self.about(body)[1]) > 2 else ({"calls": [("list", {})]}, "tool_calls")
        out, _ = self.judge(slow, "--every", "1")
        self.assertRegex(out, r"0 of 6 answered .* [1-9]\d* look-ups")

    def test_the_judge_starts_from_what_the_reviewers_saw(self):
        self.first_tree()
        self.judge(lambda a, body: ruling("real", "major"))
        first = next(e for e in self.big.questions() if "apply_discount" in e["ask"])
        prompt = "".join(first["pieces"])
        for words in ("# Judge's Brief", "# The Reviewers' Brief", "Be careful.", "R-1: Close what you open", "never below zero", "def apply_discount", "# Ring 1", "def write_row(table", "# Ring 2"):
            self.assertIn(words, prompt)
        self.assertLess(self.big.read, sum(e["size"] for e in self.big.log) * .75)            # it shares beginnings too

    def test_a_split_gets_a_third_check_and_nothing_else_does(self):
        self.first_tree()
        said = []

        def answer(_, body):
            name = self.about(body)[0]
            if name != "write_row":
                return ruling("not_real")
            said.append(1)
            return ruling("real", "minor") if len(said) != 2 else ruling("not_real")
        out, report = self.judge(answer)
        got = {v["about"]: (v["decided"], v["severity"], len(v["checks"])) for v in self.verdicts}
        self.assertEqual(got, {"apply_discount": ("not_real", "none", 2), "checkout": ("not_real", "none", 2), "write_row": ("real", "minor", 3)})
        self.assertIn("1 more check, where the first two disagreed", out)

    def test_so_does_a_split_on_how_serious_it_is(self):
        self.first_tree()
        said = []

        def answer(_, body):
            if self.about(body)[0] != "write_row":
                return ruling("real", "minor")
            said.append(1)
            severity = "minor" if len(said) == 1 else "major"
            return ruling("real", severity, reason=severity + " reason.")
        _, report = self.judge(answer)
        got = {v["about"]: (v["severity"], len(v["checks"])) for v in self.verdicts}
        self.assertEqual(got, {"apply_discount": ("minor", 2), "checkout": ("minor", 2), "write_row": ("major", 3)})
        self.assertIn("One check said real (minor):** minor reason.", report)

    def test_a_check_that_disagreed_is_heard(self):
        """The best argument against a finding is the reason of the check that turned it down."""
        self.first_tree()
        said = collections.Counter()

        def answer(_, body):
            name = self.about(body)[0]
            said[name] += 1
            if name == "write_row":
                return ruling("not_real", reason="The caller closes it.") if said[name] == 2 else ruling("real", "major", "It is never closed.", "src/store/store.py:8 connection.close()")
            if name == "checkout":
                return ruling("real", "major", "It is wrong.") if said[name] == 1 else ruling("not_real", reason="It is fine.")
            return ruling("real", "major")
        _, report = self.judge(answer)
        self.assertIn("\n- **One check said not real:** The caller closes it.\n\nIt is never closed.\n", report)
        self.assertIn("It is fine. Decided at `src/a.py:1`. **One check said real (major):** It is wrong.\n", report)
        self.assertEqual(report.count("One check said"), 2)

    def test_what_counts_as_the_same_fault(self):
        row = lambda title, severity, rule="", line=10: dict(title=title, severity=severity, rule=rule, about="f", deciding="src/a.py:%d" % line)
        faults = lambda *rows: [[r["title"] for r in g] for g in settle.merge(rows)]
        self.assertEqual(faults(row("a", "major"), row("b", "major", line=11)), [["a"], ["b"]])
        self.assertEqual(faults(row("a", "minor"), row("b", "major")), [["b", "a"]])                     # rated differently, but one fault, and a serious one
        self.assertEqual(faults(row("a", "major", "R-1"), row("b", "major", "R-2")), [["a"], ["b"]])     # one line can break two rules
        self.assertEqual(faults(row("a", "major", "R-1"), row("b", "major"), row("c", "major", "R-1")), [["a", "b", "c"]])

    def test_one_fault_seen_from_two_functions_is_listed_once(self):
        def answer(ask, body):
            if "lose" in ask and ("`save_order`" in ask or "`checkout`" in ask):
                name = "save_order" if "`save_order`" in ask else "checkout"
                return verdict("issue", severity="major", location=name, evidence="total = %s(order)" % ("apply_discount" if name == "save_order" else name), explanation="Wrong total."), "stop"
            return reviewers(ask, body)
        self.first_tree(answer)
        said = {"apply_discount": ("apply_discount can go below zero", "src/orders/save.py:15\n    total -= order.discount"), "save_order": ("The saved total can be negative", "save.py, in apply_discount, lines 14 to 16:\n    total -= order.discount"),
                "checkout": ("Something else about checkout", "src/orders/checkout.py:7"), "write_row": ("write_row leaks", "src/store/store.py:8")}
        _, report = self.judge(lambda a, body: ruling("real", "major", "Because.", said[self.about(body)[0]][1], said[self.about(body)[0]][0]))
        self.assertIn("**Real and serious: 3. Real but minor: 0.**\n\nThat comes from 5 reports", report)
        self.assertIn("- **Where:** `src/orders/save.py`, `apply_discount`", report)
        self.assertIn("- **Also reported as:** The saved total can be negative (`src/orders/save.py`, `save_order`, correctness). Checks: real (major), real (major)\n", report)
        self.assertEqual(len({v["number"] for v in self.verdicts}), 3)

    def test_where_a_verdict_points(self):
        self.assertEqual(settle.spot("src/a.py:12\n  x"), ("src/a.py", 12, 12))
        self.assertEqual(settle.spot("`src/[id]/page.tsx`, lines 61-63:"), ("src/[id]/page.tsx", 61, 63))
        self.assertEqual(settle.spot("src/a.tsx, Approve (post helper), line 62:"), ("src/a.tsx", 62, 62))
        self.assertEqual(settle.spot("src/a.py:1-300"), ("src/a.py", 1, 11))
        self.assertIsNone(settle.spot("total -= order.discount"))
        near = lambda a, b: settle.same_spot({"deciding": a}, {"deciding": b})
        self.assertTrue(near("a/mod.rs:10", "mod.rs, lines 8 to 12"))
        self.assertFalse(near("a/mod.rs:10", "b/mod.rs:10"))
        self.assertFalse(near("a/mod.rs:10", "a/mod.rs:11"))

    def test_minor_problems_wait_until_they_are_asked_for(self):
        self.first_tree()
        self.judge(lambda a, body: ruling("not_real"))
        self.assertNotIn("open_table", {v["about"] for v in self.verdicts})
        n = len(self.big.questions())
        self.settings(engine={"url": self.fake.url, "model": "small", "slots": 8}, judge={"url": self.big.url, "model": "big", "slots": 4})
        self.run_script("settle.py", "--minor")
        self.assertEqual(len(self.big.questions()) - n, 2)                                    # only the new one, twice
        self.assertIn("open_table", {v["about"] for v in json.loads((self.folder / "verdicts.json").read_text())})
        self.assertNotIn("not checked", (self.folder / "report.md").read_text())

    def test_questions_without_a_clear_answer_are_settled_too(self):
        def answer(ask, body):
            if "`open_table`" in ask and "callers" in ask or "`save_order`" in ask and "lose" in ask:
                return verdict("unsure", explanation="I would need to see make_handle."), "stop"
            if "`write_row`" in ask and "callers" in ask:
                return "I give up.", "stop"
            return verdict("clean"), "stop"
        with self.assertRaises(AssertionError):                                              # the walk says that one has no answer
            self.first_tree(answer)
        asks = {}

        def decide(_, body):
            name, _, ask = self.about(body)
            asks[name] = ask
            return ruling("real", "major") if name == "write_row" else ruling("not_real")
        out, report = self.judge(decide)
        self.assertEqual(set(asks), {"open_table", "write_row"})                              # not save_order: a later pass saw more code, and could tell
        self.assertIn("Settle this open question.", asks["open_table"])
        self.assertIn("What was asked: Question (correctness): What do the callers of `open_table` need?", asks["open_table"])
        self.assertIn("- Pass 3: Couldn't tell. I would need to see make_handle.", asks["open_table"])
        self.assertIn("- Pass 3: No usable answer", asks["write_row"])
        self.assertIn("got no usable answer there, and were settled here instead: 1.", report)

    def test_the_report_says_when_the_first_tree_is_not_finished(self):
        self.first_tree(reviewers, "--steps", "1")
        _, report = self.judge(lambda a, body: ruling("not_real"))
        self.assertIn("**The first tree isn't finished.** It has answered", report)
        self.assertRegex(report, r"about 1 of 3 files")

    def test_there_is_a_report_even_when_nothing_serious_was_found(self):
        self.first_tree(lambda ask, body: (verdict("clean"), "stop"))
        out, report = self.judge(lambda a, body: ruling("real"))
        self.assertIn("nothing to settle", out)
        self.assertIn("**Real and serious: 0. Real but minor: 0.**", report)
        self.assertEqual(self.big.log, [])

    def test_collect_still_rejects_a_walk_that_never_ran(self):
        self.index()
        self.run_script("tree.py")
        self.assertIn("Run walk.py first", self.run_script("collect.py", expect=1))

    def test_all_invalid_answers_are_collected_and_settled(self):
        self.empty_walk(lambda ask, body: ("not JSON", "stop"))
        _, report = self.judge(lambda a, body: ruling("not_real"))
        self.assertTrue(self.verdicts)
        self.assertIn("Checked and Rejected", report)

    def test_all_cut_answers_are_collected_and_settled(self):
        self.empty_walk(lambda ask, body: (verdict("clean")[:20], "length"))
        _, report = self.judge(lambda a, body: ruling("not_real"))
        self.assertTrue(self.verdicts)
        self.assertIn("Checked and Rejected", report)

    def test_open_question_keeps_its_long_file_part(self):
        source = {"src/long.py": "def first(x):\n    value = x + 1\n    return value\n\n\ndef later(x):\n    value = x + 2\n    return value\n"}
        (self.root / "src/long.py").write_text(source["src/long.py"])
        self.commit("long file")
        self.index(files=source)
        (self.folder / "judge.md").write_text(JUDGE.read_text())

        def answer(ask, body):
            if "`later`" in ask:
                return verdict("unsure", explanation="Need more context."), "stop"
            return verdict("clean"), "stop"

        self.fake = FakeEngine(answer=answer)
        self.addCleanup(self.fake.close)
        self.settings(files="src/long.py", areas=[], read="brief.md", limits={"code": 16, "ring1": 0, "ring2": 0, "shortest_function": 1},
                      engine={"url": self.fake.url, "model": "small", "slots": 4})
        self.run_script("tree.py")
        self.run_script("walk.py")
        first = Review(self.folder)
        second = Review(self.folder, "second.jsonl", "verdicts.jsonl", "judge")
        settle.plant(first, second, False)
        target = next(n for n in second.nodes() if any(q["about"] == "later" for q in n.questions))
        self.assertIn("def later", target.text)
        self.assertNotIn("def first", target.text)

    def test_a_verdict_written_as_text_counts(self):
        self.first_tree()
        self.judge(lambda a, body: ('I am done.\n{"holds": "real", "severity": "major", "reason": "Seen.", "deciding": "x"}', "stop"))
        self.assertEqual({v["decided"] for v in self.verdicts}, {"real"})
        self.assertEqual({v["title"] for v in self.verdicts}, {"apply_discount", "checkout", "write_row"})         # no title, so the name will do

    def test_a_judge_that_never_decides_is_reported(self):
        self.first_tree()

        def answer(_, body):
            if self.about(body)[0] == "checkout":
                return {"calls": [("list", {})]}, "tool_calls"
            return ruling("not_real")
        out, report = self.judge(answer, "--tries", "1", expect=1)
        self.assertEqual({v["about"]: v["decided"] for v in self.verdicts}["checkout"], "not checked")
        self.assertIn("## Not Checked Yet\n\n- **checkout** (`src/orders/checkout.py`, `checkout`, correctness): It looks wrong.\n", report)
        self.assertEqual(sum("last look" in e["ask"] for e in self.big.questions()), 2 * 3)
        self.assertEqual([sum("look things up %d more times" % n in e["ask"] for e in self.big.questions()) for n in (11, 10, 3)], [0, 2, 2])       # it is warned
        self.assertGreater(len(self.big.questions()), 2 * settle.LOOKS)

    def test_a_judge_that_runs_out_of_room_decides_with_what_it_has(self):
        self.first_tree()

        def answer(_, body):
            name, seen, _ = self.about(body)
            if name == "checkout" and "last look" not in body["messages"][-1]["content"]:
                return {"calls": [("read", {"path": "src/store/store.py"})]}, "tool_calls"
            return ruling("not_real", reason="With what I had.")
        out, report = self.judge(answer, engine=FakeEngine(answer=answer, context=12000), max_tokens=2000)
        checks = {v["about"]: v["checks"] for v in self.verdicts}["checkout"]
        self.assertEqual([c["reason"] for c in checks], ["With what I had."] * 2)
        self.assertTrue(all(2 < c["looks"] < settle.LOOKS for c in checks), checks)
        last = [e for e in self.big.questions() if "last look" in e["ask"]]
        self.assertTrue(all("no room left" in e["ask"] and e["limit"] == 1000 for e in last))

    def test_every_request_carries_the_same_tools(self):
        """Tools are written at the top of a prompt, so one request without them would share nothing with the rest."""
        self.first_tree()
        seen = []
        real = FakeEngine.serve

        def spy(fake, web, body):
            seen.append(json.dumps(body.get("tools")))
            return real(fake, web, body)
        FakeEngine.serve = spy
        try:
            self.judge(lambda a, body: ruling("real", "major"))
        finally:
            FakeEngine.serve = real
        self.assertEqual(len(set(seen)), 1)
        self.assertIn("verdict", seen[0])

    def test_each_check_can_have_its_own_name(self):
        self.first_tree()
        seen = {}

        def answer(_, body):
            name, shown, ask = self.about(body)
            seen.setdefault(body["session"], []).append(name)
            return ruling("not_real") if shown else ({"calls": [("list", {"path": "src"})]}, "tool_calls")
        self.judge(answer, question_request={"session": "s-{id}"})
        self.assertEqual(len(seen), 6)
        self.assertTrue(all(len(names) == 2 and len(set(names)) == 1 for names in seen.values()))

    def test_a_call_that_makes_no_sense_is_answered_not_repeated_back(self):
        self.first_tree()
        sent = []

        def answer(_, body):
            name, shown, _ = self.about(body)
            if shown:
                sent.append((shown, [c["function"]["arguments"] for m in body["messages"] for c in m.get("tool_calls", [])]))
                return ruling("not_real")
            return {"calls": [("read", '{"path": "src/orders'), ("fly", {})]}, "tool_calls"
        self.judge(answer)
        shown, arguments = sent[0]
        self.assertIn("didn't work", shown[0])
        self.assertIn("no tool called fly", shown[1])
        self.assertEqual(arguments, ["{}", "{}"])                                            # half a line of JSON would get the conversation refused

    def test_an_engine_that_numbers_every_call_zero(self):
        self.first_tree()
        sent = []

        def answer(_, body):
            _, shown, _ = self.about(body)
            if shown:
                sent.append(shown)
                return ruling("not_real")
            return {"calls": [("list", {"path": "src"}), ("read", {"path": "docs/rules.md"})]}, "tool_calls"
        self.judge(answer, engine=FakeEngine(answer=answer, numbers=False))
        self.assertEqual(sent[0], ["orders/\nstore/", "docs/rules.md, lines 1 to 3 of 3\n    1  # Rules\n    2  \n    3  R-1: Close what you open."])


class Desk(test_tree.Shop):
    def desk(self):
        (self.root / "src/orders/save.py").write_text("half an edit")                          # the working copy is never read
        d = settle.Desk(Code(Review(self.folder)))
        self.addCleanup(d.close)
        return d

    def test_search(self):
        d = self.desk()
        self.assertEqual(d.use("search", '{"pattern": "def \\\\w+_row"}'), "src/store/store.py:4: def write_row(table, key, value):")
        self.assertEqual(d.use("search", '{"pattern": "totals?", "path": "docs"}'), "docs/orders.md:3: A total is never below zero.")
        self.assertIn("save.py:16: return total", d.use("search", '{"pattern": "return (total|nothing)", "path": "*.py"}'))
        self.assertEqual(d.use("search", '{"pattern": "no such thing"}'), "No matches.")
        self.assertEqual(d.use("search", '{"pattern": "total", "path": "lib"}'), "There are no files under lib.")
        self.assertIn("doesn't work", d.use("search", '{"pattern": "("}'))
        self.assertRegex(d.use("search", '{"pattern": ""}'), r"\(These are the first 50 of \d+ matches: \d+ in src, .*\d+ in docs")
        self.assertIn("save.py:7", d.use("search", '{"pattern": "apply_d.{0,9}t.order"}'))

    def test_a_search_that_would_never_finish_is_stopped(self):
        (self.root / "src/long.py").write_text("x = '%s!'\n" % ("a" * 60))
        self.commit("long")
        d, before, began = self.desk(), settle.SEARCH_SECONDS, time.time()
        settle.SEARCH_SECONDS = 2
        try:
            self.assertIn("took too long", d.use("search", '{"pattern": "(a+)+$"}'))
        finally:
            settle.SEARCH_SECONDS = before
        self.assertLess(time.time() - began, 10)
        self.assertIn("src/long.py:1", d.use("search", '{"pattern": "a{60}!"}'))                 # and the next one works

    def test_read_and_list(self):
        d = self.desk()
        self.assertIn("    5  def save_order(order):", d.use("read", '{"path": "src/orders/save.py"}'))
        self.assertTrue(d.use("read", '{"path": "store.py", "start": 4}').startswith("src/store/store.py, lines 4 to "))
        self.assertIn("lines 22 to 22 of 22\n   22      return handle", d.use("read", '{"path": "store.py", "start": 900}'))
        self.assertIn("no file nope.py", d.use("read", '{"path": "nope.py"}'))
        self.assertEqual(d.use("list", '{"path": "src"}'), "orders/\nstore/")
        self.assertIn("There is no tool", d.use("delete", "{}"))
        self.assertIn("didn't work", d.use("read", '{"file": "x"}'))
        self.assertIn("didn't work", d.use("read", '[1, 2]'))
        self.assertIn("lines 1 to 3 of 3", d.use("read", '{"path": "docs/rules.md", "start": 1, "start_comment": ""}'))       # an argument it made up
        self.assertIn("no file", d.use("read", '{"path": "../../etc/passwd"}'))

    def test_votes(self):
        v = lambda holds, severity="none": {"holds": holds, "severity": severity}
        self.assertEqual(settle.tally([v("real", "major"), v("real", "major")])[:2], ("real", "major"))
        self.assertEqual(settle.tally([v("real", "major"), v("real", "minor")])[:2], ("real", "minor"))       # still tied: minor
        self.assertEqual(settle.tally([v("real", "major"), v("not_real"), v("real", "major")])[:2], ("real", "major"))
        self.assertEqual(settle.tally([v("real", "major"), v("not_real"), v("unsure")])[:2], ("unsettled", "none"))
        self.assertEqual(settle.tally([v("unsure"), v("unsure")])[:2], ("unsettled", "none"))


class JudgesEngine(unittest.TestCase):
    """engine.py --judge"""

    def check(self, answer, **k):
        fake = FakeEngine(answer=answer, **k)
        try:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                good = engines.test_tools(engines.Engine({"url": fake.url, "model": "m", "max_tokens": 500}), 3000)
            return good, out.getvalue()
        finally:
            fake.close()

    def test_verdict_json_recovery_handles_multiple_objects_and_bad_escapes(self):
        reply = engines.Reply()
        reply.text = '{"holds": "not_real", "reason": "No."}\n{"holds": "real", "reason": "Yes."}'
        self.assertEqual(settle.read_verdict(reply)["holds"], "not_real")
        reply.text = ""
        reply.calls = [{"name": "verdict", "arguments": r'{"holds": "real", "reason": "bad \u12 escape"}'}]
        self.assertEqual(settle.read_verdict(reply)["holds"], "real")

    @staticmethod
    def able(ask, body):
        if body["messages"][-1]["role"] == "tool":
            return ask, "stop"
        return {"calls": [("look_up", {"ship": "Harbour Violin"})]}, "tool_calls"

    def test_an_engine_that_can(self):
        good, out = self.check(self.able, saves="turns")
        self.assertTrue(good, out)

    def test_engines_that_cannot(self):
        good, out = self.check(lambda ask, body: ("I think it is 12.", "stop"))
        self.assertFalse(good)
        self.assertIn("without the tool", out)
        good, out = self.check(lambda ask, body: ("No idea.", "stop") if body["messages"][-1]["role"] == "tool" else self.able(ask, body), saves="turns")
        self.assertFalse(good)
        self.assertIn("doesn't act on", out)
        good, out = self.check(self.able, saves="nothing")
        self.assertFalse(good)
        self.assertIn("each look would read the whole conversation again", out)


if __name__ == "__main__":
    unittest.main()
