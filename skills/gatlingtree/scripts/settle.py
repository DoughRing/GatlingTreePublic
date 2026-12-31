#!/usr/bin/env python3
"""Walk the second tree: is each reported problem real, and how serious is it?

    python3 settle.py REVIEW_FOLDER [--minor] [--only PATH ...] [--steps N]

Collects the first tree's answers, then gives a judge every problem that any pass called serious, however little support
it had, and every question that got no clear answer. They are grouped by the code they concern, so the judge's prompts
share their beginnings too. For each one it sees the code and what every reviewer said about it, and it has tools to
search and read the repository at the same commit.

Every problem gets two checks, made apart from each other. If they disagree on whether it is real, or on how serious it
is, a third decides.

Use the biggest model you can run. Give it its own "judge" section in review.jsonc, like the one called "engine", and
try it with  engine.py REVIEW_FOLDER --judge.  Without one, the first tree's engine is used.

    --minor     check the minor problems too

Every check is saved to verdicts.jsonl as it is made. Stop it and carry on as you would with walk.py. It ends by writing
report.md: what is real, worst first, with the code that decided each one.
"""
import collections
import json
import os
import pickle
import re
import subprocess
import sys
import tempfile
import threading
import time
import uuid

from collect import collect, fenced, has_run, last_name, lines, place, plain, write
from engine import Engine, Rejected
from review import Review, fail, json_objects, plural
from tree import Code, matches
from walk import Walk, options, say

LOOKS = 40               # how many times a check may go and look something up
WARN = (10, 3)           # and with how many left it is told so
SHOW_LINES, SHOW_HITS, SHOW_CHARS = 300, 50, 16000
SEARCH_SECONDS, BIG_FILE = 30, 2000000
DECIDE = "\n\nThat was your last look. Call `verdict` now, with what you know."
ORDER = {"major": 0, "minor": 1, "none": 2}

TOOLS = [{"type": "function", "function": {"name": name, "description": words, "parameters": {"type": "object", "properties": fields, "required": needed}}} for name, words, fields, needed in (
    ("search", "Search the repository with a regular expression, one line at a time. Shows up to %d matches as path:line: text. Use it to find where something is defined, who calls it, its tests, or a rule." % SHOW_HITS,
     {"pattern": {"type": "string"}, "path": {"type": "string", "description": "only under this folder, or only files like this, such as *.py"}}, ["pattern"]),
    ("read", "Read a file, with line numbers. Shows up to %d lines from `start`." % SHOW_LINES,
     {"path": {"type": "string"}, "start": {"type": "integer", "description": "the first line to show; 1 if left out"}}, ["path"]),
    ("list", "List what is in a folder.", {"path": {"type": "string", "description": "the folder; the top of the repository if left out"}}, []),
    ("verdict", "Give your verdict. Call this once, when you have read the code that decides it.",
     {"holds": {"type": "string", "enum": ["real", "not_real", "unsure"]}, "severity": {"type": "string", "enum": ["major", "minor", "none"]},
      "title": {"type": "string", "description": "what goes wrong, in plain words, in under 15 words"},
      "reason": {"type": "string", "description": "two to four plain sentences: what happens and when, and what in the code settles it"},
      "deciding": {"type": "string", "description": "path:line of the code that decides it, then the lines themselves, copied exactly"}}, ["holds", "severity", "title", "reason", "deciding"]))]


# ---------------------------------------------------------------- the judge's tools

class Desk:
    """The repository at the reviewed commit, and nothing else."""

    def __init__(self, code):
        self.code, self.names, self.shelf = code, sorted(code.names), None
        self.lock, self.searches = threading.Lock(), threading.Semaphore(max(2, (os.cpu_count() or 4) // 2))

    def use(self, name, arguments):
        tool = {"search": self.search, "read": self.read, "list": self.list}.get(name)
        if not tool:
            return "There is no tool called %s." % name
        fields = next(t["function"]["parameters"]["properties"] for t in TOOLS if t["function"]["name"] == name)
        try:
            given = json.loads(arguments or "{}", strict=False)
            words = tool(**{k: v for k, v in dict(given).items() if k in fields})          # models sometimes make up an extra one
        except (ValueError, TypeError) as e:
            return "That didn't work: %s" % e
        return words if len(words) <= SHOW_CHARS else words[:SHOW_CHARS] + "\n(cut here; narrow it down)"

    def search(self, pattern, path=""):
        try:
            re.compile(pattern)
        except re.error as e:
            return "That pattern doesn't work: %s" % e
        with self.lock:
            if self.shelf is None:                                         # all of the text in one file, which a search can read quickly
                self.shelf = tempfile.NamedTemporaryFile(prefix="gatlingtree-")
                texts = ((n, self.code.text(n)) for n in self.names)
                pickle.dump({n: t for n, t in texts if t and len(t) <= BIG_FILE}, self.shelf)
                self.shelf.flush()
        with self.searches:
            try:                                                           # some patterns never finish, and only a separate process can be stopped
                done = subprocess.run([sys.executable, __file__, "--find", self.shelf.name, pattern, str(path or "")], capture_output=True, encoding="utf-8", errors="replace", timeout=SEARCH_SECONDS)
            except subprocess.TimeoutExpired:
                return "That search took too long, so it was stopped. Try a simpler pattern."
        return done.stdout.rstrip("\n") if done.returncode == 0 else "That search didn't work: %s" % done.stderr.strip()[-200:]

    def read(self, path, start=1):
        path = str(path).strip().lstrip("/")
        if path not in self.code.names:
            near = [n for n in self.names if n.endswith("/" + path) or n.split("/")[-1] == path.split("/")[-1]]
            if len(near) != 1:
                return "There is no file %s.%s" % (path, " Did you mean one of these? " + ", ".join(near[:8]) if near else "")
            path = near[0]
        text = self.code.lines(path)
        text = text[:-1] if len(text) > 1 and not text[-1] else text                # the line break at the end isn't one more line
        first = min(max(1, int(start or 1)), len(text))
        last = min(len(text), first + SHOW_LINES - 1)
        return "%s, lines %d to %d of %d\n%s" % (path, first, last, len(text), "\n".join("%5d  %s" % (n, text[n - 1]) for n in range(first, last + 1)))

    def list(self, path=""):
        path = str(path or "").strip().strip("/")
        path = "" if path == "." else path
        inside = {n[len(path) + 1 if path else 0:] for n in self.names if not path or n.startswith(path + "/")}
        return "\n".join(sorted({n.split("/")[0] + ("/" if "/" in n else "") for n in inside})) or "There is no folder %s." % path

    def close(self):
        if self.shelf:
            self.shelf.close()
        self.code.close()


def find(shelf, pattern, path):
    """One search, over the text that was put on the shelf. It runs in a process of its own."""
    with open(shelf, "rb") as f:
        texts = pickle.load(f)
    path = path.strip().strip("/")
    names = [n for n in sorted(texts) if path in ("", ".") or n == path or n.startswith(path + "/") or matches(n, path) or matches(n.split("/")[-1], path)]
    plainly = re.sub(r"\\.|.([?*]|\{[^}]*\})", " ", pattern)                    # a word that has to be there lets most files be skipped
    word = "" if re.search(r"[|(\[]", plainly) or "(?" in pattern else max(re.findall(r"\w+", plainly) or [""], key=len)
    look, hits, count = re.compile(pattern), [], collections.Counter()
    for name in names:
        if word in texts[name]:
            for number, line in enumerate(texts[name].split("\n"), 1):
                if look.search(line):
                    count[name.split("/")[0]] += 1
                    if len(hits) < SHOW_HITS:
                        hits.append("%s:%d: %s" % (name, number, line.strip()[:240]))
    if sum(count.values()) > len(hits):
        hits.append("(These are the first %d of %d matches: %s. Use `path` to narrow it down.)" % (len(hits), sum(count.values()), ", ".join("%d in %s" % (n, top) for top, n in count.most_common(8))))
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print("\n".join(hits) or ("No matches." if names else "There are no files under %s." % path))


# ---------------------------------------------------------------- the second tree

def wording(p):
    """What the judge is asked about one problem."""
    said = [r for r in p["reports"] if r["how"] != "open"]
    first = p["reports"][0]
    where = p["about"] or place(first["location"], p["file"])[1]
    out = ["Settle this report." if said else "Settle this open question.", "", "Kind: %s" % p["kind"], "Where: %s%s" % (p["file"], ", %s" % where if where else "")]
    if p["rule"]:
        out.append("Rule: %s" % p["rule"])
    if said and first["evidence"]:
        out.append("Quoted code:\n%s" % str(first["evidence"]).strip("\n"))
    if not said:
        out.append("What was asked: %s" % first["question"])
    out += ["", "What the reviewers said:"] + ["- %s: %s" % (r["from"].capitalize(), plain(r["explanation"]) or "(no explanation)") for r in p["reports"][:6]]
    quiet = p["asked"] - p["flagged"] - p["unsure"]
    if said and quiet > 0:
        out.append("- %d of %d passes on this question didn't report it." % (quiet, p["asked"]))
    return "\n".join(out + ["", "Check it yourself with the tools, following what it depends on wherever that is. Then call `verdict`." if said else
                            "Answer it yourself, with the tools. Then call `verdict`: `real` if there is a problem, `not_real` if there isn't."])


def plant(first, review, minor):
    """Write second.jsonl from the first tree and its answers. -> how many problems there are to settle"""
    found, count = collect(first)
    if not count["covered"] and not has_run(first):
        fail("none of the tree's questions have answers yet. Run walk.py first.")
    write(first, found, count)
    if not review.path("judge.md").exists():
        fail("there is no judge.md. Copy it from the skill's review folder.")
    todo = collections.defaultdict(list)
    for p in found:                                                            # they come ranked, so each file's worst comes first
        if minor or p["severity"] != "minor":
            todo[p["file"]].append(p)
    steps, top = collections.defaultdict(list), None                        # the first tree, step by step
    for node in first.nodes():
        top = top or node
        if node.step == node.id:
            steps[node.file].append([node])
        elif node.step is not None:
            steps[node.file][-1].append(node)
    source_parts = {}                                                       # question fingerprint -> part in the first tree
    for file, parts in steps.items():
        for k, levels in enumerate(parts):
            for node in levels:
                for q in node.questions:
                    source_parts[file, first.key(node, q)] = k
    out, ids, total = [], {}, 0

    def add(parent, name, text, **more):
        out.append(dict(id=len(out), parent=parent, name=name, text=text, **more))
        return len(out) - 1

    root = add(None, "the judge's brief and the rules", review.path("judge.md").read_text().rstrip("\n") + "\n\n# The Reviewers' Brief\n\nThis is what the reviewers worked from. "
               "What it says about kinds of problem and severity applies to you. Its answer format does not.\n\n" + top.text)

    def branch(node):
        """The areas above a step, copied from the first tree."""
        if node is None or node.id == top.id:
            return root
        if node.id not in ids:
            ids[node.id] = add(branch(node.parent), node.name, node.text, areas=node.areas)
        return ids[node.id]

    def ask(parent, name, text, some, **more):
        nonlocal total
        questions = []
        for p in some:
            about = {"kind": p["kind"], "file": p["file"], "about": p["about"], "rule": p["rule"], "rated": p["severity"], "group": p["group"],
                     "claim": plain(p["reports"][0]["explanation"]), "problem": total, "ask": wording(p)}
            questions += [dict(about, check=n) for n in (1, 2, 3)]
            total += 1
        add(parent, name, text, questions=questions, **more)

    order = {file: n for n, file in enumerate(steps)}
    for file in sorted(todo, key=lambda f: (order.get(f, len(order)), f)):
        parts = steps.get(file)
        if not parts:                                                          # mentioned in passing, in a file nobody was asked about
            ask(root, file, "\n# %s\n\nThis file isn't shown. Read it with the tools.\n" % file, todo[file], file=file, areas=[])
            continue
        shares = [[] for _ in parts]
        for p in todo[file]:                                                 # a long file is in parts, so find the one that is quoted
            quoted = lines(p["reports"][0]["evidence"])
            part = next((k for k, levels in enumerate(parts) if any(q in plain(levels[0].text) for q in quoted)), None)
            if part is None:                                                 # open questions have no quote; use their original fingerprint
                part = next((source_parts[file, r.get("answer")] for r in p["reports"] if (file, r.get("answer")) in source_parts), 0)
            shares[part].append(p)
        for levels, share in zip(parts, shares):
            if share:
                ask(branch(levels[0].parent), levels[0].name, "".join(x.text for x in levels), share, file=file, areas=levels[0].areas)
    with open(review.path(review.tree), "w") as f:
        f.write(json.dumps(dict(first.header(), questions=total * 2, first=count, minor_left=sum(p["severity"] == "minor" for p in found) if not minor else 0)) + "\n")
        for node in in_order(out):
            f.write(json.dumps(node, ensure_ascii=False) + "\n")
    return total


def in_order(nodes):
    """Parents before children, one branch at a time, whatever order they were added in."""
    below = collections.defaultdict(list)
    for n in nodes:
        below[n["parent"]].append(n)
    stack = list(reversed(below[None]))
    while stack:
        n = stack.pop()
        yield n
        stack += reversed(below[n["id"]])


# ---------------------------------------------------------------- the walk

def disagree(a, b):
    return a["holds"] != b["holds"] or a["holds"] == "real" and a["severity"] != b["severity"]


class Settle(Walk):
    """The same walk, with tools, and with a third check held back until the first two disagree."""

    def __init__(self, review, engine, desk, **k):
        engine.request = dict(engine.request, tools=TOOLS)                      # tools sit at the top of a prompt, so every request has the same ones
        super().__init__(review, engine, **k)
        self.desk, self.votes, self.looked = desk, {key: r["answer"] for key, r in review.answers().items()}, 0

    def due(self, node, question):
        if question["check"] < 3:
            return True
        a, b = (self.votes.get(self.review.key(node, dict(question, check=n))) for n in (1, 2))
        return bool(a and b and disagree(a, b))

    def note(self, record):
        if "answer" in record:
            self.votes[record["key"]] = record["answer"]
        return super().note(record)

    def aside(self):
        return "   " + plural(self.looked, "look-up")                             # a check takes a while, and this shows it is getting somewhere

    def more(self):
        return "%s, where the first two disagreed or gave no verdict." % plural(self.left, "more check")

    def put(self, node, question, limit, on_token):
        """One check: a conversation in which the judge looks things up until it is ready to decide."""
        named = json.loads(json.dumps(self.engine.question_request).replace("{id}", uuid.uuid4().hex[:12]))        # some engines can be told which requests belong together
        turns, added, trail, total = [], [], [], collections.Counter()
        opening, rounds, last = None, 0, LOOKS
        while True:
            try:
                reply = self.send(node.pieces, question["ask"], limit, on_token, turns=turns, extra=named)
            except Rejected:
                if not rounds or rounds >= last:
                    raise
                last, limit = rounds, max(1, limit // 2)                         # it was accepted a moment ago, so its context is full: decide now
                for t in added:
                    if t["role"] == "tool":
                        t["content"] = "(There is no room left to show this.)"
                turns[-1]["content"] += DECIDE
                continue
            opening = opening or (reply.prompt or 0, reply.cached, reply.first)
            total.update(prompt=reply.prompt or 0, cached=reply.cached or 0, made=reply.made or 0, secs=reply.secs)
            answer, shown = read_verdict(reply), []
            if answer is None:
                for c in reply.calls:
                    shown.append("Fill in every field of the verdict, and call it again." if c["name"] == "verdict" else DECIDE.strip() if rounds >= last else self.desk.use(c["name"], c["arguments"]))
                    trail.append({"tool": c["name"], "arguments": c["arguments"][:300], "shown": len(shown[-1])})
                    self.looked += 1
                added = reply.carry_on(shown) + ([] if shown else [{"role": "user", "content": "Use the tools to check, then call `verdict`."}])
                turns += added
                rounds += 1
                if rounds == last:
                    turns[-1]["content"] += DECIDE
                elif last - rounds in WARN:
                    turns[-1]["content"] += "\n\n(You can look things up %d more times. Then you have to decide.)" % (last - rounds)
            if answer is not None or rounds > last + 2:
                reply.prompt, reply.made, reply.secs, reply.first = total["prompt"], total["made"], total["secs"], opening[2]
                reply.cached, reply.more = None if opening[1] is None else total["cached"], {"looks": trail}
                if opening[1] is not None:
                    reply.opening = opening[:2]
                return reply, answer, None if answer else "no verdict after %d looks" % len(trail)

    def stop(self, *_):
        self.desk.close()
        super().stop()

    def wrap_up(self):
        self.desk.close()
        report(self.review)


def read_verdict(reply):
    """From the verdict tool, or from JSON in the text if the model wrote it out instead."""
    tries = [c["arguments"] for c in reply.calls or () if c["name"] == "verdict"]
    tries += [reply.text]
    for words in tries:
        for v in json_objects(words):
            if v.get("holds") in ("real", "not_real", "unsure") and v.get("reason"):
                v["severity"] = v.get("severity") if v.get("severity") in ("major", "minor") and v["holds"] != "not_real" else "minor" if v["holds"] == "real" else "none"
                return v
    return None


# ---------------------------------------------------------------- the report

def tally(votes):
    """-> what the checks decided, how serious, and the check that says it best"""
    top, n = collections.Counter(v["holds"] for v in votes).most_common(1)[0]
    if n * 2 <= len(votes) and len(votes) > 1:
        return "unsettled", "none", votes[-1]
    mine = [v for v in votes if v["holds"] == top]
    major = sum(v["severity"] == "major" for v in mine)
    severity = "none" if top != "real" else "major" if major * 2 > len(mine) else "minor"          # still tied: minor
    return {"unsure": "unsettled"}.get(top, top), severity, next((v for v in mine if v["severity"] == severity), mine[0])


def spot(deciding):
    """The first lines a verdict points to. -> (file, first line, last line), or None"""
    m = re.search(r"([\w./\-\[\]$@]+\.\w+)`?(?::|[^\n]{0,80}?\blines?\s+)(\d+)(?:\s*(?:-|–|to)\s*(\d+))?", str(deciding or ""))
    if not m:
        return None
    first = int(m.group(2))
    return m.group(1), first, min(max(first, int(m.group(3) or 0)), first + 10)       # a whole function is no particular place


def same_spot(a, b):
    a, b = spot(a["deciding"]), spot(b["deciding"])
    if not a or not b or not (a[0] == b[0] or a[0].endswith("/" + b[0]) or b[0].endswith("/" + a[0])):
        return False
    return a[1] <= b[2] and b[1] <= a[2]


def merge(rows):
    """One fault is often reported from several functions, and not always rated the same. If the same lines decided them,
    they are one problem, unless they break different rules. -> lists of rows, each starting with the most serious, and
    then the one that names the function at fault"""
    groups = []
    for r in rows:
        home = next((g for g in groups if any(same_spot(r, x) for x in g) and len({x["rule"] for x in g + [r] if x["rule"]}) < 2), None)
        if home:
            home.append(r)
        else:
            groups.append([r])
    return [sorted(g, key=lambda r: (ORDER[r["severity"]], not r["about"] or last_name(r["about"]) not in r["title"].lower())) for g in groups]


def vote(check):
    return check["holds"].replace("_", " ") + (" (%s)" % check["severity"] if check["holds"] == "real" else "")


def short(text, most=400):
    text = plain(text)
    return text if len(text) <= most else text[:most].rsplit(" ", 1)[0] + " ..."


def report(review):
    """report.md and verdicts.json, from the second tree and the checks made so far."""
    answers, rows, head = review.answers(), {}, review.header()
    for node in review.nodes():
        for q in node.questions:
            row = rows.setdefault(q["problem"], dict({k: q[k] for k in ("file", "about", "kind", "rule", "rated", "group", "claim", "ask")}, checks=[]))
            r = answers.get(review.key(node, q))
            if r:
                row["checks"].append(dict(r["answer"], looks=len(r.get("looks", []))))
    for r in rows.values():
        r["decided"], r["severity"], best = tally(r["checks"]) if len(r["checks"]) > 1 else ("not checked", "none", {})
        r["title"] = plain(best.get("title")).rstrip(".")[:160] or r["about"] or r["file"].split("/")[-1]
        r["reason"], r["deciding"] = str(best.get("reason", "")).strip(), str(best.get("deciding", "")).strip("\n")
        r["against"] = ["**One check said %s:** %s" % (vote(c), short(c["reason"])) for c in r["checks"] if best and disagree(best, c)]
    rows = sorted(rows.values(), key=lambda r: (ORDER[r["severity"]], -sum(c["holds"] == "real" for c in r["checks"]) / max(1, len(r["checks"])), r["file"], r["about"]))

    pick = lambda decided, severity=None: [r for r in rows if r["decided"] == decided and severity in (None, r["severity"])]
    where = lambda r: "`%s`%s" % (r["file"], ", `%s`" % r["about"] if r["about"] else "")
    votes = lambda r: ", ".join(map(vote, r["checks"]))
    real, no, unsettled, unchecked = merge(pick("real")), pick("not_real"), pick("unsettled"), pick("not checked")
    major, small = [g for g in real if g[0]["severity"] == "major"], [g for g in real if g[0]["severity"] == "minor"]
    out = ["# Review%s" % (" at `%s`" % head["commit"][:12] if head.get("commit") else ""), "", "## Summary", "",
           "**Real and serious: {:,}. Real but minor: {:,}.**".format(len(major), len(small)), "",
           "That comes from {} checked against the code. Not real: {:,}.{}{}".format(plural(len(rows) - len(unchecked), "report"), len(no),
               " Unsettled: {:,}.".format(len(unsettled)) if unsettled else "", " Still to check: {:,}.".format(len(unchecked)) if unchecked else ""), "",
           "| How the First Tree Supported It | Reports Checked | Real | Real and Serious |", "|---|---:|---:|---:|"]
    for g in ("agreed", "uncertain", "dropped"):
        mine = [r for r in rows if r["group"] == g and r["decided"] != "not checked"]
        if mine:
            share = lambda some: "%d (%.0f%%)" % (len(some), 100 * len(some) / len(mine))
            out.append("| %s | %d | %s | %s |" % (g.capitalize(), len(mine), share([r for r in mine if r["decided"] == "real"]), share([r for r in mine if r["severity"] == "major"])))
    number = 0
    for title, some in (("Real and Serious", major), ("Real but Minor", small)):
        if some:
            out += ["", "## %s" % title]
        for r, *others in some:
            number += 1
            for x in [r] + others:
                x["number"] = number
            out += ["", "### %d. %s" % (number, r["title"]), "", "- **Where:** %s" % where(r), "- **Kind:** %s%s" % (r["kind"], ", %s" % r["rule"] if r["rule"] else ""),
                    "- **Checks:** %s" % votes(r)]
            out += ["- **Also reported as:** %s (%s, %s). Checks: %s" % (x["title"], where(x), x["kind"], votes(x)) for x in others]
            out += ["- " + words for x in [r] + others for words in x["against"]] + ["", r["reason"]]
            if r["deciding"]:
                out += [""] + fenced(r["deciding"])
    for title, some in (("Unsettled", unsettled), ("Checked and Rejected", no)):
        if some:
            out += ["", "## %s" % title, ""]
        for r in some:
            number += 1
            r["number"], at = number, spot(r["deciding"])
            out.append("%d. **%s** (%s, %s). Checks: %s. %s%s%s" % (number, r["title"], where(r), r["kind"], votes(r), plain(r["reason"]), " Decided at `%s:%d`." % at[:2] if at else "", "".join(" " + words for words in r["against"])))
    if unchecked:
        out += ["", "## Not Checked Yet", ""] + ["- **%s** (%s, %s): %s" % (r["title"], where(r), r["kind"], short(r["claim"])) for r in unchecked]

    first = head["first"]
    waiting = first["unanswered"] - first["failed"]
    out += ["", "## Coverage", ""]
    if waiting:
        out.append("- **The first tree isn't finished.** It has answered {:,} of its {:,} questions, about {:,} of {:,} files.".format(first["asked"] - first["unanswered"], first["asked"], first["covered"], first["files"]))
    else:
        out.append("- The first tree asked %s about %s." % (plural(first["asked"], "question"), plural(first["files"], "file")))
    if first["failed"]:
        out.append("- Questions that got no usable answer there, and were settled here instead: {:,}.".format(first["failed"]))
    if head["minor_left"]:
        out.append("- Problems rated minor, and so not checked: {:,}. `findings.md` lists them, and `settle.py --minor` checks them.".format(head["minor_left"]))
    out += ["- Every check, with what it looked at, is in `verdicts.jsonl`. Written on %s." % time.strftime("%Y-%m-%d"), ""]
    review.path("report.md").write_text("\n".join(out))
    review.path("verdicts.json").write_text(json.dumps(rows, indent=1, ensure_ascii=False))
    say("report.md: {}, {:,} real but minor. {:,} not real, {:,} unsettled, {:,} not checked yet.".format(plural(len(major), "real and serious problem"), len(small), len(no), len(unsettled), len(unchecked)))


def main():
    ap = options(__doc__)
    ap.add_argument("--minor", action="store_true")
    a = ap.parse_args()
    first, review = Review(a.folder), Review(a.folder, "second.jsonl", "verdicts.jsonl", "judge")
    count = plant(first, review, a.minor)
    if not count:
        say("Nothing serious was reported, so there is nothing to settle.")
        report(review)
        return
    say("%s to settle, with two checks each." % plural(count, "problem"))
    desk = Desk(Code(review, first.header().get("commit")))
    try:
        sys.exit(Settle(review, Engine(review.engine), desk, only=a.only, steps=a.steps, tries=a.tries, every=a.every, patience=a.patience * 60, thinking=a.thinking).run())
    finally:
        desk.close()


if __name__ == "__main__":
    find(*sys.argv[2:]) if sys.argv[1:2] == ["--find"] else main()
