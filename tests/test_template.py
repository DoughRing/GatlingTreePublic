"""The review folder that ships with the skill works as it is.   python3 -m unittest discover tests"""
import json
import pathlib
import shutil
import unittest

import test_tree
from fake_engine import FakeEngine, verdict
from review import Review

TEMPLATE = pathlib.Path(__file__).resolve().parent.parent / "skills/gatlingtree/review"


class Template(test_tree.Shop):
    def setUp(self):
        super().setUp()
        for f in TEMPLATE.iterdir():
            shutil.copy(f, self.folder / f.name)

    def test_it_runs_from_start_to_finish(self):
        def answer(ask, body):
            if body.get("tools"):
                return {"calls": [("verdict", {"holds": "real", "severity": "major", "title": "The total can go below zero", "reason": "Nothing stops it.", "deciding": "src/orders/save.py:15"})]}, "tool_calls"
            if "`apply_discount`" in ask:
                return verdict("issue", severity="major", location="src/orders/save.py, apply_discount", evidence="total -= order.discount", explanation="No lower limit."), "stop"
            return verdict("clean"), "stop"
        fake = FakeEngine(slots=8, answer=answer)
        try:
            lines = (self.folder / "review.jsonc").read_text().replace("http://localhost:8000/v1", fake.url).replace('"slots": 32', '"slots": 8').split("\n")
            first = lines.index('  // "judge": {')
            last = lines.index("  // },", first)
            lines[first:last + 1] = [line.replace("// ", "", 1) for line in lines[first:last + 1]]                   # as someone would who has a bigger model
            (self.folder / "review.jsonc").write_text("\n".join(lines))
            self.index()
            self.run_script("engine.py", "--tokens", "2000", "--levels", "1,4")
            out = self.run_script("tree.py")
            self.run_script("walk.py", "--steps", "1")
            self.run_script("walk.py")
            self.run_script("collect.py")
            self.run_script("settle.py")
        finally:
            fake.close()
        kinds = {q["kind"] for n in Review(self.folder).nodes() for q in n.questions}
        self.assertEqual(kinds, {"correctness", "standards", "efficiency", "duplication", "security", "concurrency"}, out)
        for n in Review(self.folder).nodes():
            for q in n.questions:
                self.assertNotRegex(q["ask"], r"\{(file|name|start)\}|<!--")
                self.assertIn("one JSON object", q["ask"])
        self.assertEqual(json.loads((self.folder / "findings.json").read_text())["unanswered"], 0)
        report = (self.folder / "report.md").read_text()
        self.assertIn("**Real and serious: 1. Real but minor: 0.**", report)
        self.assertIn("### 1. The total can go below zero", report)
        with open(self.folder / "verdicts.jsonl") as f:
            models = {json.loads(line).get("model") for line in f}
        self.assertEqual(models - {None}, {"BIGGER-MODEL-NAME"})
        ignored = (self.folder / ".gitignore").read_text().split("\n")
        self.assertEqual({f.name for f in self.folder.iterdir()} - set(ignored), {"review.jsonc", "brief.md", "questions.md", "judge.md", ".gitignore", "report.md", "LICENSE"})


if __name__ == "__main__":
    unittest.main()
