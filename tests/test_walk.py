"""The walker against a pretend engine.   python3 -m unittest discover tests"""
import contextlib
import io
import json
import pathlib
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest

HERE = pathlib.Path(__file__).resolve().parent
SCRIPTS = HERE.parent / "skills/gatlingtree/scripts"
sys.path[:0] = [str(SCRIPTS), str(HERE)]
import walk  # noqa: E402
from engine import Engine, Reply  # noqa: E402
from fake_engine import FakeEngine, verdict  # noqa: E402
from review import Review  # noqa: E402

BRIEF, SPEC, CODE, RING = 4000, 3000, 900, 500


class Case(unittest.TestCase):
    def setUp(self):
        self.folder = pathlib.Path(tempfile.mkdtemp())
        self.engines = []

    def tearDown(self):
        for e in self.engines:
            e.close()
        shutil.rmtree(self.folder)

    def engine(self, **k):
        e = FakeEngine(**k)
        self.engines.append(e)
        return e

    def plant(self, engine, areas=3, files=6, asks=4, layout="system", change=None, **more):
        """A tree: a brief, areas, files, and two rings under each file, with `asks` questions at every level."""
        rows, n = [], 0

        def add(parent, name, size, **k):
            nonlocal n
            text = ("%s. " % name * size)[:size] + "\n"
            if change and change in name:
                text = "Edited. " + text
            rows.append(dict(id=n, parent=parent, name=name, text=text, **k))
            n += 1
            return n - 1
        root = add(None, "brief", BRIEF)
        for a in range(areas):
            area = add(root, "area%d" % a, SPEC, areas=["area%d" % a])
            for f in range(files):
                at, path = area, "src/area%d/file%d.py" % (a, f)
                for level in range(3):
                    qs = [{"kind": "correctness", "file": path, "about": "f%d" % q, "pass": level + 1, "ask": "Question %d.%d.%d.%d" % (a, f, level, q)} for q in range(asks)]
                    at = add(at, "%s level %d" % (path, level), CODE if level == 0 else RING, file=path, areas=["area%d" % a], questions=qs)
        with open(self.folder / "tree.jsonl", "w") as out:
            out.write(json.dumps({"tree": 1, "commit": "", "questions": areas * files * 3 * asks}) + "\n")
            for r in rows:
                out.write(json.dumps(r) + "\n")
        settings = {"engine": dict({"url": engine.url, "model": "fake", "slots": engine.slots, "layout": layout, "question_request": {"drop": True}}, **more)}
        (self.folder / "review.jsonc").write_text("// a comment\n" + json.dumps(settings))
        self.count = areas * files * 3 * asks
        return rows

    def start(self, *args):
        return subprocess.Popen([sys.executable, str(SCRIPTS / "walk.py"), str(self.folder), "--every", "1", *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def walk(self, *args, expect=0):
        p = self.start(*args)
        out, _ = p.communicate(timeout=120)
        self.assertEqual(p.returncode, expect, out)
        return out

    def journal(self):
        with open(self.folder / "answers.jsonl") as f:
            return [json.loads(l) for l in f if l.strip()]

    def answers(self):
        return [r for r in self.journal() if "answer" in r]


class Walking(Case):
    def test_every_question_is_asked_once_with_exactly_its_own_prompt(self):
        e = self.engine()
        rows = self.plant(e)
        self.walk()
        self.assertEqual(len(self.answers()), self.count)
        parents = {r["id"]: r for r in rows}
        expected = {}
        for r in rows:
            path, up = [], r
            while up is not None:
                path.insert(0, up["text"])
                up = parents.get(up["parent"])
            for q in r.get("questions", []):
                expected[q["ask"]] = "".join(path)
        self.assertEqual({x["ask"]: "".join(x["pieces"]) for x in e.questions()}, expected)
        self.assertEqual(len(e.questions()), self.count)

    def test_only_new_text_is_read_even_with_a_small_cache(self):
        e = self.engine(room=8)                                             # room for a path and little else
        rows = self.plant(e)
        self.walk()
        text = sum(len(r["text"]) for r in rows)
        tags = 60 * len(e.log)                                              # the question itself, and the tags around it
        self.assertLess(e.read, text + tags)

    def test_each_piece_is_read_once_even_if_the_first_question_takes_its_place(self):
        """Seen on a real engine: each piece was read twice in the middle of a walk, when slots came free one by one."""
        read = {}
        for pair in (False, True):
            e = self.engine(slots=6, saves="taken", answer_time=lambda ask: .1 + (sum(map(ord, ask)) % 7) / 50)
            (self.folder / "answers.jsonl").unlink(missing_ok=True)
            rows = self.plant(e, areas=2, files=4, asks=6, layout="turns", pair=pair)
            self.walk()
            self.assertEqual(len(self.answers()), self.count)
            read[pair] = e.read - 90 * len(e.log)                           # the questions themselves, and the tags around them
        text = sum(len(r["text"]) for r in rows)
        self.assertGreater(read[False], 1.6 * text)
        self.assertLess(read[True], 1.25 * text)

    def test_it_goes_depth_first(self):
        e = self.engine(slots=1)
        self.plant(e)
        self.walk()
        order = [tuple(map(int, re.findall(r"\d+", x["ask"]))) for x in e.questions()]
        self.assertEqual(order, sorted(order))

    def test_a_slow_answer_never_holds_up_the_walk(self):
        e = self.engine(slots=4, answer_time=lambda ask: 3 if ask == "Question 0.0.0.0" else .02)
        self.plant(e)
        self.walk()
        slow = next(x for x in e.questions() if x["ask"] == "Question 0.0.0.0")
        later = [x for x in e.questions() if x["began"] < slow["ended"]]
        self.assertGreater(len(later), self.count * .9)

    def test_the_slots_are_filled_and_never_overfilled(self):
        e = self.engine(slots=16, answer_time=lambda ask: .05 + (hash(ask) % 100) / 400)
        self.plant(e, areas=2, files=10, asks=8)
        began = time.time()
        out = self.walk()
        self.assertEqual(e.waited, 0)                                       # nothing ever queued inside the engine
        self.assertLessEqual(e.peak, 16)
        work = sum(x["ended"] - x["began"] for x in e.questions())
        busy = work / 16 / (max(x["ended"] for x in e.questions()) - min(x["began"] for x in e.questions()))
        self.assertGreater(busy, .85, out)
        self.assertLess(time.time() - began, 60)

    def test_walking_beats_finishing_each_step_first(self):
        """The point of it all: with uneven answers, waiting for each step to finish would take far longer."""
        times = lambda ask: .4 if ask.endswith(".0") else .02
        e = self.engine(slots=8, answer_time=times)
        self.plant(e, areas=1, files=10, asks=4)
        self.walk()
        took = max(x["ended"] for x in e.questions()) - min(x["began"] for x in e.questions())
        self.assertLess(took, .5 * 10 * 3 * .4)                              # each level finished in turn would take 12 s

    def test_a_conversation_layout_for_engines_that_save_whole_turns(self):
        e = self.engine(saves="turns", room=8)
        rows = self.plant(e, layout="turns")
        self.walk()
        self.assertLess(e.read, sum(len(r["text"]) for r in rows) + 200 * len(e.log))
        self.assertEqual(len(self.answers()), self.count)
        self.assertEqual(e.questions()[0]["pieces"], [rows[0]["text"], rows[1]["text"], rows[2]["text"]])

    def test_sections_and_short_stretches(self):
        e = self.engine()
        self.plant(e)
        self.walk("--only", "area1")
        self.assertEqual({x["ask"].split(".")[0] for x in e.questions()}, {"Question 1"})
        self.walk("--only", "src/area2/file3.py")
        self.assertEqual(len(self.answers()), self.count // 3 + 12)
        before = len(self.answers())
        self.walk("--steps", "2")
        self.assertEqual(len(self.answers()), before + 24)
        self.walk("--steps", "2")                                            # the next two, not the same two
        self.assertEqual(len(self.answers()), before + 48)
        self.walk()
        self.assertEqual(len({r["key"] for r in self.answers()}), self.count)
        self.assertEqual(len(self.answers()), self.count)


class Stopping(Case):
    def stop_partway(self, how):
        e = self.engine(slots=4, answer_time=lambda ask: .05)
        self.plant(e)
        p = self.start()
        while len(e.questions()) < 60:
            time.sleep(.01)
        how(p)
        out, _ = p.communicate(timeout=20)
        saved = len(self.answers_so_far())
        self.assertGreater(saved, 30)
        self.assertLess(saved, self.count)
        return e, p, out, saved

    def answers_so_far(self):
        return [r for r in Review(self.folder).journal() if "answer" in r]

    def carry_on(self, e, saved):
        asked = len(e.questions())
        read = e.read
        e.cache.clear()                                                     # the engine was busy with something else meanwhile
        self.walk()
        answers = self.answers_so_far()
        self.assertEqual(len(answers), self.count)
        self.assertEqual(len({r["key"] for r in answers}), self.count)       # nothing twice, nothing missed
        self.assertEqual(len(e.questions()) - asked, self.count - saved)
        first = e.loads()[-len([1 for x in e.loads() if x["began"] > 0]):]
        self.assertTrue(first)
        return e.read - read

    def test_the_stop_file_stops_it_at_once_and_the_next_run_carries_on(self):
        e, p, out, saved = self.stop_partway(lambda p: (self.folder / "STOP").touch())
        self.assertEqual(p.returncode, 75, out)
        self.assertFalse((self.folder / "STOP").exists())
        self.carry_on(e, saved)

    def test_ctrl_c(self):
        e, p, out, saved = self.stop_partway(lambda p: p.send_signal(signal.SIGINT))
        self.assertEqual(p.returncode, 75, out)
        self.assertIn("carry on", out)
        self.carry_on(e, saved)

    def test_a_kill_that_tears_the_last_line(self):
        e, p, out, saved = self.stop_partway(lambda p: p.send_signal(signal.SIGKILL))
        with open(self.folder / "answers.jsonl", "a") as f:
            f.write('{"key": "torn", "answ')
        self.carry_on(e, saved)

    def test_a_finished_walk_asks_nothing_more(self):
        e = self.engine()
        self.plant(e)
        self.walk()
        n = len(e.log)
        self.walk()
        self.assertEqual(len(e.log), n)

    def test_totals_cover_every_sitting(self):
        e, p, out, saved = self.stop_partway(lambda p: (self.folder / "STOP").touch())
        out = self.walk()
        self.assertIn("Altogether: %d answers" % self.count, out)
        self.assertIn("over 2 sittings", out)

    def test_after_an_edit_only_what_changed_is_asked_again(self):
        e = self.engine()
        self.plant(e)
        self.walk()
        n = len(e.questions())
        self.plant(e, change="area1/file2.py level 1")
        self.walk()
        again = {x["ask"] for x in e.questions()[n:]}
        self.assertEqual(again, {"Question 1.2.%d.%d" % (level, q) for level in (1, 2) for q in range(4)})

    def test_duplicate_wordings_have_distinct_request_keys(self):
        e = self.engine()
        self.plant(e, areas=1, files=1, asks=1)
        review = Review(self.folder)
        node = next(n for n in review.nodes() if n.questions)
        question = node.questions[0]
        base = review.key(node, question)
        for changed in (dict(question, about="another"), dict(question, kind="other"), dict(question, **{"pass": question["pass"] + 1})):
            self.assertEqual(changed["ask"], question["ask"])
            self.assertNotEqual(review.key(node, changed), base)

    def test_request_settings_change_the_request_key(self):
        e = self.engine()
        self.plant(e, areas=1, files=1, asks=1)
        review = Review(self.folder)
        node = next(n for n in review.nodes() if n.questions)
        question = node.questions[0]
        base, original = review.key(node, question), dict(review.engine)
        for name, value in (("layout", "turns"), ("question_request", {"drop": False}), ("max_tokens", 123), ("pair", True), ("request", {"temperature": 0}), ("model", "other")):
            with self.subTest(setting=name):
                review.engine.clear()
                review.engine.update(original)
                review.engine[name] = value
                self.assertNotEqual(review.key(node, question), base)


class Trouble(Case):
    def test_unusable_answers_are_asked_again_and_never_counted_as_clean(self):
        seen = {}

        def answer(ask, body):
            seen[ask] = seen.get(ask, 0) + 1
            if ask == "Question 0.1.0.0" and seen[ask] < 3:
                return "I think it is fine.", "stop"
            if ask == "Question 0.1.0.2":                                     # finished its answer, then rambled on to the limit
                return verdict("clean") + " And another thing", "length"
            return "Here you go:\n```json\n%s\n```" % verdict("issue", evidence="a \\d b"), "stop"
        e = self.engine(answer=answer)
        self.plant(e, max_tokens=100)
        out = self.walk()
        self.assertEqual(len(self.answers()), self.count)
        self.assertEqual(seen["Question 0.1.0.0"], 3)
        self.assertEqual(seen["Question 0.1.0.2"], 1)
        self.assertIn("again", out)

    def test_an_answer_that_ran_out_of_room_is_left_for_the_second_tree(self):
        """Asking again rarely makes it shorter, and the judge can do it better."""
        def answer(ask, body):
            return (verdict("clean")[:20], "length") if ask == "Question 0.1.0.1" and body["max_tokens"] < 400 else (verdict("clean"), "stop")
        e = self.engine(answer=answer)
        self.plant(e, areas=1, files=2, max_tokens=300)
        out = self.walk(expect=1)
        self.assertIn("1 question ran out of room before the answer. The second tree settles those.", out)
        self.assertEqual(len(e.questions()), self.count)                    # it was asked once
        self.assertEqual([r["tail"] for r in self.journal() if "failed" in r], [verdict("clean")[:20]])
        self.assertIn("ran out of room", self.walk(expect=1))
        self.assertEqual(len(e.questions()), self.count)                    # and isn't asked again while nothing has changed
        self.plant(e, areas=1, files=2, max_tokens=600)
        self.walk()
        self.assertEqual(len(e.questions()), self.count * 2)                 # max_tokens is part of every request key

    def test_it_stops_when_half_of_the_answers_run_out_of_room(self):
        e = self.engine(answer=lambda ask, body: (verdict("clean")[:20], "length") if ask[-1] in "012" else (verdict("clean"), "stop"))
        self.plant(e)
        self.assertIn("Half of the answers are running out of room", self.walk(expect=2))
        self.assertLess(len(e.questions()), 100)

    def test_a_question_that_never_works_is_reported(self):
        e = self.engine(answer=lambda ask, body: ("no", "stop") if ask == "Question 2.0.0.0" else (verdict("clean"), "stop"))
        self.plant(e)
        out = self.walk(expect=1)
        self.assertEqual(len(self.answers()), self.count - 1)
        self.assertIn("1 question still without a usable answer after 3 tries", out)
        self.assertEqual(sum("failed" in r for r in self.journal()), 3)

    def test_a_backslash_the_model_forgot_to_escape(self):
        e = self.engine(answer=lambda ask, body: (r'{"verdict": "issue", "evidence": "re.match(\"\d+\")"}', "stop"))
        self.plant(e, areas=1, files=1)
        self.walk()
        self.assertEqual(self.answers()[0]["answer"]["evidence"], r're.match("\d+")')

    def test_json_recovery_handles_an_incomplete_unicode_escape(self):
        reply = Reply()
        reply.text = r'{"verdict": "issue", "evidence": "bad \u12 escape"}'
        reply.finish = "stop"
        answer, wrong = walk.read_answer(reply)
        self.assertIsNone(wrong)
        self.assertEqual(answer["verdict"], "issue")

    def test_a_rejected_load_is_not_retried_by_a_healthy_probe(self):
        e = self.engine(context=100)                                         # loads are too long, but the probe is short
        self.plant(e, areas=1, files=1, asks=1)
        review = Review(self.folder)
        walker = walk.Walk(review, Engine(review.engine), every=0)
        try:
            walker.load(next(review.nodes()))
            self.assertIsNotNone(walker.fatal)
            self.assertIn("rejected a load", walker.fatal)
            self.assertIsNone(walker.trouble)
        finally:
            walker.close()

    def test_it_waits_for_an_engine_that_restarts(self):
        e = self.engine(slots=4, answer_time=lambda ask: .05)
        self.plant(e)
        p = self.start("--patience", ".5")
        while len(e.questions()) < 60:
            time.sleep(.01)
        e.down = True
        time.sleep(26)                                                      # longer than the walk shrugs off
        e.cache.clear()
        e.down = False
        out, _ = p.communicate(timeout=90)
        self.assertEqual(p.returncode, 0, out)
        self.assertIn("It's back", out)
        self.assertEqual(len(self.answers()), self.count)

    def test_it_says_so_when_the_engine_never_comes_back(self):
        e = self.engine()
        self.plant(e)
        e.down = True
        out = self.walk("--patience", ".02", expect=2)
        self.assertIn("didn't come back", out)

    def test_it_stops_when_prompts_are_not_reused(self):
        e = self.engine(saves="nothing")
        self.plant(e, asks=8)
        out = self.walk(expect=2)
        self.assertIn("isn't reusing", out)
        self.assertLess(len(e.questions()), 120)

    def test_an_engine_that_does_not_report_reuse_is_fine(self):
        e = self.engine(reports=False)
        self.plant(e)
        out = self.walk()
        self.assertNotIn("reused", out)
        self.assertEqual(len(self.answers()), self.count)

    def test_a_fork_that_was_forgotten_is_read_again_only_once(self):
        """The cache holds so little that the area's place is lost while its first file is being asked about."""
        e = self.engine(room=3)
        rows = self.plant(e, areas=1, files=8)
        self.walk()
        once = sum(len(r["text"]) for r in rows)
        self.assertLess(e.read, once + 9 * (BRIEF + SPEC) * 2 + 200 * len(e.log))
        self.assertEqual(len(self.answers()), self.count)

    def test_a_second_walk_in_the_same_folder_is_refused(self):
        e = self.engine(slots=4, answer_time=lambda ask: .05)
        self.plant(e)
        p = self.start()
        while len(e.questions()) < 5:
            time.sleep(.01)
        self.assertIn("another walk is already running", self.walk(expect=1))
        out, _ = p.communicate(timeout=60)
        self.assertEqual(p.returncode, 0, out)
        self.assertEqual(len(self.answers()), self.count)

    def test_it_stops_when_it_cannot_save(self):
        e = self.engine()
        self.plant(e)
        limited = "import resource, runpy, sys; resource.setrlimit(resource.RLIMIT_FSIZE, (20000, 20000)); sys.argv.pop(0); sys.path.insert(0, %r); runpy.run_path(sys.argv[0], run_name='__main__')" % str(SCRIPTS)
        r = subprocess.run([sys.executable, "-c", limited, str(SCRIPTS / "walk.py"), str(self.folder)], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("Can't save to answers.jsonl", r.stdout)
        self.assertNotIn("Traceback", r.stderr)
        self.assertLess(len(e.questions()), self.count)
        self.walk()                                                         # with room again, it carries on, past the line that was cut short
        self.assertEqual(len(Review(self.folder).answers()), self.count)

    def test_nothing_is_still_running_when_it_ends(self):
        """A thread that is printing while Python shuts down makes it abort, and a finished walk looks like a crash."""
        e = self.engine()
        self.plant(e, areas=1, files=1)
        review = Review(self.folder)
        before = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM)}
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(walk.Walk(review, Engine(review.engine), every=0).run(), 0)
        finally:
            for s, handler in before.items():
                signal.signal(s, handler)
        self.assertEqual([t.name for t in threading.enumerate() if t.name == "watch"], [])


if __name__ == "__main__":
    unittest.main()
