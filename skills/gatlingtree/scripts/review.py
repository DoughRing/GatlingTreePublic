"""What a review folder holds. The other scripts share this; there is nothing to run here.

    review.jsonc     settings: the code, the areas, the engine
    brief.md         the instructions at the start of every prompt
    questions.md     the questions, each worded three ways
    graph.json       made by graph.py: how the code connects
    tree.jsonl       made by tree.py: every piece of prompt, in walking order
    answers.jsonl    made by walk.py: every answer, saved as it arrives
    findings.md      made by collect.py: what was reported, worst first
    judge.md         the instructions for the second tree
    verdicts.jsonl   made by settle.py: every check of a finding
    report.md        made by settle.py: what turned out to be real, worst first

The review itself is review.jsonc and the three .md files you write: brief, questions and judge. Keep those in version control
with the code.
"""
import hashlib
import json
import pathlib
import re
import sys


def fail(message):
    sys.exit("Error: " + message)


def plural(n, thing):
    return "{:,} {}{}".format(n, thing, "" if n == 1 else "s")


def open_many_files():
    """Each request holds a file open, and macOS allows only 256 of them by default."""
    try:
        import resource
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        if soft < 4096:
            resource.setrlimit(resource.RLIMIT_NOFILE, (4096 if hard == resource.RLIM_INFINITY else min(4096, hard), hard))
    except (ImportError, ValueError, OSError):
        pass


def seal(*parts):
    """A short fingerprint of some text."""
    h = hashlib.sha256()
    for p in parts:
        h.update(p.encode("utf-8", "replace"))
        h.update(b"\0")
    return h.hexdigest()[:20]


def json_objects(text):
    """JSON objects in model output, with a second pass for lone backslashes."""
    text = str(text or "")
    escaped = re.sub(r'\\(?!["\\/bfnrt]|u[0-9a-fA-F]{4})', r"\\\\", text)
    for candidate in (text, escaped):
        for m in re.finditer(r"\{", candidate):
            try:
                found, _ = json.JSONDecoder(strict=False).raw_decode(candidate, m.start())
            except ValueError:
                continue
            if isinstance(found, dict):
                yield found


class Node:
    """One piece of prompt. `pieces` is everything from the top of the tree down to and including this one."""

    def __init__(self, record, parent):
        self.id, self.name, self.text = record["id"], record["name"], record["text"]
        self.file, self.areas = record.get("file"), record.get("areas", [])
        self.questions = record.get("questions", [])
        self.parent = parent
        self.pieces = (parent.pieces if parent else []) + [self.text]
        self.length = (parent.length if parent else 0) + len(self.text)
        self.seal = seal(parent.seal if parent else "", self.text)
        self.step = None if not self.file else parent.step if parent is not None and parent.step is not None else self.id
        self.tokens = None           # the real length of its prompt, once the engine has read it
        self.returns = False         # the walk comes back here for another branch
        self.stale = False           # the engine has dropped it from its cache


class Review:
    """The folder, seen through one of its two trees: which tree file, which file of answers, and which engine."""

    def __init__(self, folder, tree="tree.jsonl", answers="answers.jsonl", engine="engine"):
        self.folder = pathlib.Path(folder).expanduser().resolve()
        path = self.folder / "review.jsonc"
        if not path.exists():
            fail("%s has no review.jsonc. Copy the review folder from the skill and fill it in." % self.folder)
        text = re.sub(r"(?m)^\s*//.*$", "", path.read_text())            # whole-line comments; line numbers stay right
        try:
            self.settings = json.loads(text)
        except ValueError as e:
            fail("%s: %s" % (path, e))
        self.tree, self.record = tree, answers
        self.engine = self.settings.get(engine) or self.settings.get("engine", {})

    def path(self, name):
        return self.folder / name

    def key(self, node, question):
        """The fingerprint of one request: the whole prompt, the question's identity and wording, and every setting that
        changes the request. An answer is kept for as long as none of those change, so a second run asks only what is new."""
        identity = json.dumps({k: question.get(k) for k in ("kind", "file", "about", "pass")}, sort_keys=True)
        again = ("check %d" % question["check"],) if "check" in question else ()      # the same question, asked independently
        return seal(node.seal, question["ask"], identity, self.engine.get("model", ""), self.engine.get("layout", "system"),
                    str(self.engine.get("max_tokens", 30000)), str(bool(self.engine.get("pair", False))),
                    json.dumps(self.engine.get("request", {}), sort_keys=True), json.dumps(self.engine.get("question_request", {}), sort_keys=True), *again)

    def header(self):
        path = self.path(self.tree)
        if not path.exists():
            fail("there is no tree.jsonl yet. Run tree.py first.")
        with open(path) as f:
            return json.loads(f.readline())

    def nodes(self):
        """Every node in walking order: parents before children, one branch finished before the next begins."""
        path = []
        with open(self.path(self.tree)) as f:
            next(f)
            for line in f:
                record = json.loads(line)
                while path and path[-1].id != record["parent"]:
                    path.pop()
                if record["parent"] is not None and not path:
                    fail("%s is not in walking order at %s" % (self.tree, record["name"]))
                node = Node(record, path[-1] if path else None)
                path.append(node)
                yield node

    def journal(self):
        """Every complete line of the saved answers. A run that was killed can leave half a line; it is skipped."""
        path = self.path(self.record)
        if path.exists():
            with open(path, errors="replace") as f:
                for line in f:
                    try:
                        yield json.loads(line)
                    except ValueError:
                        pass

    def answers(self):
        """The latest answer for each fingerprint."""
        return {r["key"]: r for r in self.journal() if "answer" in r}
