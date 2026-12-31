#!/usr/bin/env python3
"""Turn the code, its graph and your questions into a tree of prompts.

    python3 tree.py REVIEW_FOLDER
    python3 tree.py REVIEW_FOLDER --show PATH       print one whole prompt from that file, as the model will see it

Reads review.jsonc, the brief, the questions and graph.json. Writes tree.jsonl: one line for each piece of prompt, in the
order the walk will take them. From the top down, a prompt is:

    the brief and the rules         every question shares these
    an area's rules or spec         one level for each area, and areas can hold smaller areas
    the code being judged           one file, or part of a long one. Pass 1 asks here
    ring 1                          what that code uses, what uses it, and their tests. Pass 2 asks here
    ring 2                          one link further out. Pass 3 asks here

Each file is one step of the walk. Without a graph, or for documents, a step is just the file. The same inputs always
give the same tree, so a prompt changes only when something in it does.
"""
import argparse
import collections
import fnmatch
import json
import os
import pathlib
import re
import subprocess
import threading

from graph import TEST_FILE
from review import Review, fail, plural

HUB = 60                 # a definition with more links than this shows only its first line, and isn't followed
LONG_BODY = 80           # so does one with more lines than this
LIMITS = {"code": 10000, "ring1": 8000, "ring2": 4000, "read": 0, "shortest_function": 1}      # tokens, except the last, which is lines
CHARS_PER_TOKEN = 3.7    # near enough for sizing; the walk reports real numbers


def tokens(text):
    return int(len(text) / CHARS_PER_TOKEN)


def matches(path, patterns):
    """`*` also matches slashes, so src/orders/* covers everything below that folder."""
    return any(fnmatch.fnmatchcase(path, p) for p in ([patterns] if isinstance(patterns, str) else patterns or []))


# ---------------------------------------------------------------- the code

class Code:
    """The repository's text at one commit, never the working copy, which can change during a run. A folder that isn't a
    git repository is read as it is."""

    def __init__(self, review, commit=None):
        repo = pathlib.Path(os.path.expanduser(review.settings.get("repo", "..")))
        self.root = (review.folder / repo).resolve()
        self.commit, self.git, self.cache, self.split, self.lock = "", None, {}, {}, threading.Lock()
        if not self.root.is_dir():
            fail('"repo" is %s, which is not a folder.' % self.root)
        wanted = commit or review.settings.get("commit", "HEAD")
        run = lambda *a: subprocess.run(["git", "-C", str(self.root)] + list(a), capture_output=True, text=True)
        top = run("rev-parse", "--show-toplevel")
        if top.returncode == 0 and wanted:
            self.root = pathlib.Path(top.stdout.strip())
            found = run("rev-parse", "--verify", wanted + "^{commit}")
            if found.returncode:
                fail('"commit" is %s, which is not in %s.' % (wanted, self.root))
            self.commit = found.stdout.strip()
            self.names = set(run("ls-tree", "-r", "--name-only", "-z", self.commit).stdout.split("\0")) - {""}
        else:
            skip = {"node_modules", "target", "venv", "__pycache__"}
            self.names = {str(p.relative_to(self.root)) for p in self.root.rglob("*")
                          if p.is_file() and not any(x.startswith(".") or x in skip for x in p.relative_to(self.root).parts)}

    def text(self, path):
        with self.lock:                                                    # the second tree reads from many threads
            return self._text(path)

    def _text(self, path):
        if path not in self.cache:
            data = b""
            if path in self.names and not self.commit:
                data = (self.root / path).read_bytes()
            elif path in self.names:
                if self.git is None:
                    self.git = subprocess.Popen(["git", "-C", str(self.root), "cat-file", "--batch"], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
                self.git.stdin.write(("%s:%s\n" % (self.commit, path)).encode())
                self.git.stdin.flush()
                head = self.git.stdout.readline().split()
                if len(head) == 3:
                    data = self.git.stdout.read(int(head[2]) + 1)[:-1]
            self.cache[path] = "" if b"\0" in data[:8000] else data.decode("utf-8", "replace").replace("\r\n", "\n")
        return self.cache[path]

    def lines(self, path):
        if path not in self.split:
            self.split[path] = self.text(path).split("\n")
        return self.split[path]

    def close(self):
        """Close the git cat-file process, if this code reader started one."""
        if self.git is not None:
            process, self.git = self.git, None
            for stream in (process.stdin, process.stdout):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass
            process.wait()

    def mismatches(self, points):
        """The share of definitions whose name isn't on the line the index gives. High means the wrong commit."""
        named = [(p, name_of(s)[1]) for s, p in sorted(points.items()) if re.search(r"(\(\+?\w*\)\.|#)$", s)]
        named = [(p, n) for p, n in named if re.fullmatch(r"\w{3,}", n)]
        named = named[::max(1, len(named) // 2000)]
        at = lambda p: (self.lines(p["file"])[p["line"] - 1:p["line"]] or [""])[0]
        return sum(n not in at(p) for p, n in named) / max(1, len(named))


# ---------------------------------------------------------------- the graph

PART = re.compile(r"(`(?:[^`]|``)+`|[\w$+\-]+)(\(\+?\w*\)\.|[/#.:!])|\[((?:`[^`]*`|[^\]])*)\]|\((`[^`]*`|[^)]*)\)")


def name_of(symbol):
    """-> (the type it belongs to or "", its name, the symbol's ending). SCIP symbols spell out the whole path."""
    owner, name, end = "", "", ""
    for m in PART.finditer(symbol.split(" ", 4)[-1]):
        if m.group(1):
            if end == "#" and name != "impl":
                owner = name
            elif end == "/":
                owner = ""
            name, end = m.group(1).strip("`"), m.group(2)
        elif m.group(3) is not None and name == "impl" and not owner:        # Rust: impl#[Type][Trait]method().
            owner = re.split(r"[<\s]", m.group(3).strip("`"))[0].split("::")[-1]
        elif m.group(4) is not None:                                         # a parameter: save().(order)
            owner, name, end = name, m.group(4).strip("`"), ")"
    return owner, name, re.sub(r"\(\+?\w*\)", "()", end)


class Graph:
    def __init__(self, review, code, tests):
        path = review.path("graph.json" if "graph" not in review.settings else os.path.expanduser(review.settings["graph"]))
        g = json.loads(path.read_text())
        self.points, self.spots, self.code = g["points"], g.get("spots", {}), code
        if ("commit" in g and g["commit"] != code.commit) or code.mismatches(self.points) > .05:
            fail("%s doesn't match commit %s. Make the index again from a clean checkout of it, then run graph.py." % (path.name, code.commit[:12]))
        self.uses = collections.defaultdict(collections.Counter)            # what a definition refers to
        self.ties = collections.defaultdict(collections.Counter)            # the same links, both ways
        near = collections.defaultdict(set)
        for a, b, n in g["links"]:
            near[a].add(b)
            near[b].add(a)
            a, b = self.whole(a), self.whole(b)                               # the type of a parameter is a link of its function
            if a != b:
                self.uses[a][b] += n
                self.ties[a][b] += n
                self.ties[b][a] += n
        self.hubs = {s for s, some in near.items() if len(some) > HUB}         # by its own links, not those of its fields
        self.in_file = collections.defaultdict(list)
        for s in sorted(self.points, key=lambda s: (self.points[s]["file"], self.points[s]["start"], s)):
            self.in_file[self.points[s]["file"]].append(s)
        self.test_paths = tests
        self.test_blocks = {}                                              # file -> test modules written inside it
        for s, p in self.points.items():
            if re.search(r"(^|[/ ])tests?/$", s) and p["end"] > p["start"]:
                self.test_blocks.setdefault(p["file"], []).append((p["start"], p["end"]))

    def is_test(self, s):
        p = self.points[s]
        return self.test_paths(p["file"]) or any(a <= p["start"] <= b for a, b in self.test_blocks.get(p["file"], []))

    def is_function(self, s):
        p, (_, _, end) = self.points[s], name_of(s)
        if end == "().":
            return s.endswith(").")                                        # not one of its type parameters, foo().[T]
        if end != "." or "#" in s.split(" ", 4)[-1]:
            return False
        head = " ".join(self.code.lines(p["file"])[p["start"] - 1:min(p["end"], p["start"] + 5)])     # const save = (order) => ...
        return bool(re.search(r"=\s*(async\s*)?(\([^=]*\)|\w+)\s*(:[^=]+)?=>|=\s*(async\s+)?function\b|=\s*[\w.]*(memo|forwardRef|useCallback)\b", head))

    def hub(self, s):
        return s in self.hubs

    def whole(self, s):
        """A field counts as the type that declares it, and a parameter, or anything else inside a function's first lines, as
        the function."""
        m = None if s.endswith("().") else re.match(r"(?s)(.*\(\+?\w*\)\.).+$", s) or re.match(r"(?s)(.*#)[^#()]+\.$", s)
        return m.group(1) if m and m.group(1) in self.points else s

    def spans(self, s, inner):
        """The lines to show for a definition."""
        p = self.points[s]
        if s in self.spots:                                                # a test file: the tests that touch this code
            rows = sorted({n for t, found in self.spots[s].items() if self.whole(t) in inner for n in found})
            return test_blocks(self.code.lines(p["file"]), rows)[:6]
        if self.hub(s) or p["end"] - p["start"] >= LONG_BODY:
            return [(p["line"], p["line"])]
        return [(p["start"], p["end"])]

    def size(self, s):
        p = self.points[s]
        if s in self.spots:
            return 400
        if self.hub(s) or p["end"] - p["start"] >= LONG_BODY:
            return 40
        return tokens("\n".join(self.code.lines(p["file"])[p["start"] - 1:p["end"]])) + 10

    def rings(self, core, limits, near):
        """The code one link and two links from `core`, the most useful first, each ring within its limit."""
        seen, front, out = set(core), sorted(core), []
        for limit in limits:
            ties, called = collections.Counter(), set()
            for s in front:
                if s not in core and self.hub(s):
                    continue
                for o, n in self.ties[s].items():
                    if o in seen or o not in self.points or o.endswith("/"):
                        continue
                    if o in self.uses[s]:
                        called.add(o)
                    ties[o] += n * (2 if near(self.points[o]["file"]) else 1)

            def rank(o):                                                   # what the code calls decides most questions
                test, close = self.is_test(o), near(self.points[o]["file"])
                kind = (0 if self.is_function(o) else 1) if o in called and not test else (3 if test else 2) if close else (5 if test else 4)
                return kind, -ties[o], self.points[o]["file"], self.points[o]["start"], o

            picked, used = [], 0
            for o in sorted(ties, key=rank):
                size = self.size(o)
                if used + size <= limit:
                    picked.append(o)
                    used += size
            seen |= set(ties)                                              # what didn't fit isn't let in by a later ring
            out.append(picked)
            front = picked
        return out

    def show(self, picked, inner):
        """Definitions as text, by file, with overlapping lines joined."""
        by_file = collections.defaultdict(list)
        for s in picked:
            by_file[self.points[s]["file"]] += self.spans(s, inner)
        parts = []
        for file in sorted(by_file):
            lines, joined = self.code.lines(file), []
            for a, b in sorted(by_file[file]):
                if joined and a <= joined[-1][1] + 1:
                    joined[-1][1] = max(joined[-1][1], b)
                else:
                    joined.append([a, b])
            parts.append("\n=== %s ===\n" % file + "".join("--- lines %d to %d\n%s\n" % (a, b, "\n".join(lines[a - 1:b])) for a, b in joined))
        return "".join(parts)


def test_blocks(lines, rows):
    """The it() or test() blocks that hold these lines, or a few lines around each one."""
    out = []
    for row in rows:
        k = row - 1
        while k >= 0 and not re.match(r"\s*(it|test|describe)(\.\w+)*\s*\(", lines[k] if k < len(lines) else ""):
            k -= 1
        if k >= 0:
            depth, end = 0, k
            for end in range(k, min(len(lines), k + LONG_BODY)):
                depth += lines[end].count("(") - lines[end].count(")")
                if depth <= 0:
                    break
            if depth <= 0 and end >= row - 1:
                out.append((k + 1, end + 1))
                continue
        if row <= len(lines) and not re.match(r"\s*(import|from)\b", lines[row - 1]):
            out.append((max(1, row - 3), min(len(lines), row + 3)))
    return sorted(set(out))


# ---------------------------------------------------------------- the questions

def read_questions(path):
    """questions.md -> (how to answer, which goes at the end of every question, and the kinds of question)"""
    if not path.exists():
        fail("there is no %s." % path)
    closing, kinds = [], []
    text = re.sub(r"<!--.*?-->", lambda m: "\n" * m.group().count("\n"), path.read_text(), flags=re.S)         # notes to yourself
    for number, line in enumerate(text.split("\n"), 1):
        setting, wording = re.match(r"(Ask|When|Files):\s*(.+?)\s*$", line), re.match(r"\d+\.\s+(.+?)\s*$", line)
        if line.startswith("## "):
            kinds.append({"kind": line[3:].strip(), "ask": "each function", "when": "", "files": "", "wordings": []})
        elif not kinds:
            if not line.startswith("# "):
                closing.append(line)
        elif setting:
            kinds[-1][setting.group(1).lower()] = setting.group(2)
        elif wording:
            kinds[-1]["wordings"].append(wording.group(1))
        elif line.strip() and kinds[-1]["wordings"]:
            kinds[-1]["wordings"][-1] += " " + line.strip()
        elif line.strip():
            fail("%s, line %d: expected Ask:, When:, Files: or a numbered wording." % (path.name, number))
    for k in kinds:
        if k["ask"] not in ("each function", "each file"):
            fail('%s, "%s": Ask must be "each function" or "each file".' % (path.name, k["kind"]))
        if not k["wordings"]:
            fail('%s, "%s" has no wordings.' % (path.name, k["kind"]))
        if k["ask"] == "each file" and any("{name}" in x or "{start}" in x for x in k["wordings"]):
            fail('%s, "%s": {name} and {start} only work with "Ask: each function".' % (path.name, k["kind"]))
    if not kinds:
        fail("%s has no questions. Each kind starts with a ## heading." % path.name)
    return "\n".join(closing).strip(), kinds


# ---------------------------------------------------------------- the tree

class Builder:
    def __init__(self, review):
        s = self.settings = review.settings
        self.review, self.code = review, Code(review)
        self.limits = dict(LIMITS, **s.get("limits", {}))
        self.closing, self.kinds = read_questions(review.path(s.get("questions", "questions.md")))
        own = s.get("tests")
        self.is_test_path = (lambda p: matches(p, own)) if own is not None else (lambda p: bool(TEST_FILE.search(p)))
        has_graph = "graph" in s or review.path("graph.json").exists()
        self.graph = Graph(review, self.code, self.is_test_path) if has_graph else None
        self.out, self.count, self.steps, self.asked = None, 0, [], 0
        self.short, self.kind_files = 0, collections.defaultdict(set)               # functions too short to ask about, and the files each kind applies to
        self.down, self.reads, self.sends = {}, 0, 0                         # tokens down to each node, read in the whole walk, and sent in all the prompts

    def judged(self):
        """The files to ask about: the ones named in the settings, or every file in the graph that isn't a test."""
        s = self.settings
        names = [n for n in self.code.names if matches(n, s["files"])] if s.get("files") else list(self.graph.in_file) if self.graph else None
        if names is None:
            fail('there is no graph.json, so review.jsonc needs "files": which files to review.')
        return sorted(n for n in names if not matches(n, s.get("skip")) and not self.is_test_path(n) and self.code.text(n).strip())

    def read(self, names):
        """Documents for the top of a prompt. The review's own files go in as they are. The repository's get a heading."""
        parts, limit = [], self.limits["read"] * CHARS_PER_TOKEN
        for name in [names] if isinstance(names, str) else names or []:
            own = self.review.folder / os.path.expanduser(name)
            if own.is_file():
                parts.append(own.read_text())
            elif name in self.code.names:
                parts.append("=== %s ===\n%s" % (name, self.code.text(name)))
            else:
                fail('"read" names %s, which is not in the review folder or the repository.' % name)
        text = "\n\n".join(p.strip("\n") for p in parts)
        if limit and len(text) > limit:
            print("  cut to %s tokens: %s" % ("{:,}".format(self.limits["read"]), ", ".join(names)))
            text = text[:int(limit)] + "\n(The rest is left out for length.)"
        return text + "\n" if text else ""

    def add(self, parent, name, text, questions=(), **more):
        """Write one node. Every piece ends with a line break, so the next one never changes how it is read."""
        node = dict(id=self.count, parent=parent, name=name, text=text if text.endswith("\n") else text + "\n", **more)
        if questions:
            node["questions"] = list(questions)
        self.out.write(json.dumps(node, ensure_ascii=False) + "\n")
        self.count += 1
        self.asked += len(questions)
        own = sum(tokens(q["ask"]) for q in questions)
        self.down[node["id"]] = self.down.get(parent, 0) + tokens(node["text"])
        self.reads += tokens(node["text"]) + own
        self.sends += len(questions) * self.down[node["id"]] + own
        return node["id"]

    def grow(self, area, files, parent, above, names):
        """One area: its documents, then the areas inside it, then the files that are left."""
        text = self.read(area.get("read"))
        if text or parent is None:
            parent = self.add(parent, names[-1] if names else "the brief and rules", ("\n" if above else "") + text, areas=names)
            above += tokens(text)
        left = list(files)
        for inner in area.get("areas", []):
            if not inner.get("name") or not inner.get("files"):
                fail('every area needs a "name" and "files".')
            mine = [f for f in left if matches(f, inner["files"])]
            left = [f for f in left if f not in set(mine)]
            if mine:
                self.grow(inner, mine, parent, above, names + [inner["name"]])
            else:
                print('  the area "%s" has no files to review' % inner["name"])
        for file in left:
            place = file.split("/")[:2]
            self.step(file, parent, above, names, lambda f: matches(f, area["files"]) if names else f.split("/")[:2] == place)

    def step(self, file, parent, above, names, near):
        """One file: its code, then its two rings, with a pass of questions at each."""
        lines, blocks = self.code.lines(file), sorted(self.graph.test_blocks.get(file, [])) if self.graph else []
        spans = split(lines, self.limits["code"] * CHARS_PER_TOKEN)
        for part, (first, last) in enumerate(spans, 1):
            title = file if len(spans) == 1 else "%s (part %d of %d)" % (file, part, len(spans))
            shown, k = [], first
            while k <= last:
                block = next((b for b in blocks if b[0] <= k <= b[1]), None)
                shown.append("(test code left out)" if block else lines[k - 1])
                k = block[1] + 1 if block else k + 1
            code = "\n".join(shown)
            if not code.replace("(test code left out)", "").strip():
                continue
            here = [s for s in self.graph.in_file.get(file, []) if first <= self.graph.points[s]["start"] <= last and not self.graph.is_test(s)] if self.graph else []
            levels = [(title, "\n# The code under review\n\nEvery question is about this code only.\n\n=== %s ===\n%s" % (title, code))]
            if here:
                rings = self.graph.rings(set(here), (self.limits["ring1"], self.limits["ring2"]), near)
                inner = set(here)
                for n, (ring, words) in enumerate(zip(rings, ("what that code uses, what uses it, and their tests", "one link further out")), 1):
                    if ring:
                        levels.append((title + ", ring %d" % n, "\n# Ring %d: %s\n\nFor reference only. Do not review it. Long bodies and very widely used "
                                       "definitions show only their first line.\n%s" % (n, words, self.graph.show(ring, inner))))
                        inner |= set(ring)
            passes = self.questions(file, title, code, here)
            above_here, at = above, parent
            for n, (name, text) in enumerate(levels):
                ask = passes.get(n, []) if n < len(levels) - 1 else [q for p in sorted(passes) if p >= n for q in passes[p]]
                at = self.add(at, name, text, ask, file=file, areas=names)
                above_here += tokens(text)
            self.steps.append((above, above_here, sum(len(v) for v in passes.values())))

    def questions(self, file, title, code, here):
        """-> {level: its questions}. The first wording goes with the code, the second with ring 1, the third with ring 2."""
        out = collections.defaultdict(list)
        for k in self.kinds:
            if k["files"] and not matches(file, [p.strip() for p in k["files"].split(",")]) or k["when"] and not re.search(k["when"], code):
                continue
            if k["ask"] == "each file":
                targets = [("", "")]
            else:
                targets, seen = [], set()
                for s in here:
                    p = self.graph.points[s]
                    if self.graph.is_function(s) and p["end"] - p["line"] + 1 < self.limits["shortest_function"]:
                        self.short += k is self.kinds[0]
                    elif self.graph.is_function(s):
                        owner, name, _ = name_of(s)
                        name = owner + ("::" if file.endswith(".rs") else ".") + name if owner else name
                        start = self.code.lines(file)[p["line"] - 1].strip().replace("`", "'")[:160]
                        if (name, start) not in seen:
                            seen.add((name, start))
                            targets.append((name, start))
            if targets:
                self.kind_files[k["kind"]].add(file)
            for name, start in targets:
                for n, words in enumerate(k["wordings"]):
                    ask = words.replace("{file}", title).replace("{name}", name).replace("{start}", start)
                    out[min(n, 2)].append({"kind": k["kind"].lower(), "file": file, "about": name, "pass": n + 1,
                                           "ask": "Question (%s): %s\n\n%s" % (k["kind"].lower(), ask, self.closing)})
        return out

    def build(self):
        try:
            return self._build()
        finally:
            self.code.close()

    def _build(self):
        files = self.judged()
        if not files:
            fail("there are no files to review.")
        unknown = [f for f in files if not self.graph.in_file.get(f)] if self.graph else []
        if unknown and any(k["ask"] == "each function" for k in self.kinds):
            print("  %d file%s in the graph, so nothing is asked about %s functions: %s%s" % (
                len(unknown), " isn't" if len(unknown) == 1 else "s aren't", "its" if len(unknown) == 1 else "their", ", ".join(unknown[:4]), ", ..." if len(unknown) > 4 else ""))
        path, fresh = self.review.path("tree.jsonl"), self.review.path("tree.jsonl.new")
        with open(fresh, "w") as body:
            self.out = body
            self.grow(self.settings, files, None, 0, [])
        head = {"tree": 1, "commit": self.code.commit, "files": len(files), "steps": len(self.steps), "questions": self.asked}
        with open(path, "w") as out, open(fresh) as body:
            out.write(json.dumps(head) + "\n")
            for line in body:
                out.write(line)
        fresh.unlink()
        self.describe(head)

    def describe(self, head):
        if not self.steps or not self.asked:
            fail("the tree has no questions. Check questions.md against the code.")
        middle = lambda v: sorted(v)[len(v) // 2]
        new, whole = [b - a for a, b, _ in self.steps], [b for _, b, _ in self.steps]
        n = "{:,}".format
        print("tree.jsonl: %s files, %s steps, %s questions%s" % (n(head["files"]), n(head["steps"]), n(head["questions"]), " at " + self.code.commit[:12] if self.code.commit else ""))
        print("  Asked about: %s." % ", ".join("%s in %s" % (k["kind"].lower(), plural(len(self.kind_files[k["kind"]]), "file") if self.kind_files[k["kind"]] else "NO FILES (see its When: and Files:)") for k in self.kinds))
        if self.short:
            print("  %s under %d lines get no question of their own. That is \"shortest_function\" in the limits." % (plural(self.short, "function"), self.limits["shortest_function"]))
        print("  A step reads about %s tokens, and %.0f%% of each prompt carries over from the step before." % (n(middle(new)), 100 * middle([a / b for a, b, _ in self.steps])))
        print("  Prompts are about %s tokens; the longest is about %s. The engine needs room for that and an answer." % (n(middle(whole)), n(max(whole))))
        print("  If every piece is read once, the walk reads about %s tokens and reuses %.1f%% of the prompt text." % (n(self.reads), 100 * (1 - self.reads / self.sends)))


def split(lines, limit):
    """Line spans of a file, each within the limit, cut where something new starts at the left edge."""
    spans, first, size, cut = [], 1, 0, None
    for k, line in enumerate(lines, 1):
        if size and re.match(r"[^\s)\]}]", line) and (k < 2 or not lines[k - 2].strip()):
            cut = k
        if size + len(line) + 1 > limit and size:
            at = cut if cut and cut > first else k
            spans.append((first, at - 1))
            first, cut = at, None
            size = sum(len(x) + 1 for x in lines[at - 1:k - 1])
        size += len(line) + 1
    return spans + [(first, len(lines))]


def show(review, path):
    """One whole prompt: the last question about this file, with everything the model will have in front of it."""
    found = None
    for node in review.nodes():
        if node.questions and node.file and (node.file == path or node.file.endswith("/" + path)):
            found = node
        elif found:
            break
    if not found:
        fail("there are no questions about %s in the tree." % path)
    print("".join(found.pieces) + "\n" + found.questions[-1]["ask"])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder")
    ap.add_argument("--show", metavar="PATH")
    a = ap.parse_args()
    show(Review(a.folder), a.show) if a.show else Builder(Review(a.folder)).build()


if __name__ == "__main__":
    main()
