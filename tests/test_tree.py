"""The graph, the tree, the engine test and the ranked list, on a small made-up project.   python3 -m unittest discover tests"""
import collections
import contextlib
import io
import json
import pathlib
import random
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
SCRIPTS = HERE.parent / "skills/gatlingtree/scripts"
sys.path[:0] = [str(SCRIPTS), str(HERE)]
import collect  # noqa: E402
import engine as engines  # noqa: E402
import graph as graphs  # noqa: E402
import tree  # noqa: E402
from fake_engine import FakeEngine, verdict  # noqa: E402
from review import Review  # noqa: E402

SAVE = '''"""Saving orders."""
from store import write_row


def save_order(order):
    """Save the order and return its total."""
    total = apply_discount(order)
    write_row("orders", order.id, total)
    return total


def apply_discount(order):
    """Take the discount off. The total is never below zero."""
    total = order.total
    total -= order.discount
    return total


def tiny(x):
    return x
'''
STORE = '''"""Writing rows."""


def write_row(table, key, value):
    """Write one row."""
    connection = open_table(table)
    connection.put(key, value)
    connection.close()


def open_table(name):
    """Open a table by its name."""
    path = "data/" + name
    handle = make_handle(path)
    return handle


def make_handle(path):
    """The lowest level."""
    handle = object()
    print(path)
    return handle
'''
CHECKOUT = '''"""Paying."""


def checkout(cart):
    """Turn a cart into a saved order."""
    order = cart.to_order()
    total = save_order(order)
    return total
'''
TESTS = '''def test_discount():
    order = Order(10, 3)
    assert apply_discount(order) == 7
'''
FILES = {"src/orders/save.py": SAVE, "src/orders/checkout.py": CHECKOUT, "src/store/store.py": STORE, "tests/test_save.py": TESTS,
         "docs/orders.md": "# Orders\n\nA total is never below zero.\n", "docs/rules.md": "# Rules\n\nR-1: Close what you open.\n"}
QUESTIONS = """Answer with one JSON object.

## Correctness
Ask: each function

1. Is `{name}` in `{file}` right for every input? It starts `{start}`.
2. Can `{name}` lose anything?
3. What do the callers of `{name}` need?

## Waste
Ask: each file
When: total

1. Does `{file}` do anything twice?
"""
LINKS = [("save_order", "apply_discount"), ("save_order", "write_row"), ("write_row", "open_table"), ("open_table", "make_handle"), ("checkout", "save_order"), ("test_discount", "apply_discount")]


# ---------------------------------------------------------------- a SCIP file, written by hand

def varint(n):
    out = b""
    while True:
        n, low = n >> 7, n & 127
        out += bytes([low | (128 if n else 0)])
        if not n:
            return out


def field(number, value):
    if isinstance(value, int):
        return varint(number << 3) + varint(value)
    value = value.encode() if isinstance(value, str) else value
    return varint(number << 3 | 2) + varint(len(value)) + value


def symbol(file, name):
    return "scip-test pip shop 1.0 %s/%s()." % (file.replace("/", "."), name)


def scip(files, bodies=True):
    """An index of these files, with every def and every use of one."""
    where = {}
    for f, text in files.items():
        if f.endswith(".py"):
            for n, line in enumerate(text.split("\n")):
                if line.startswith("def "):
                    where[line[4:].split("(")[0]] = (f, n)
    index = b""
    for f, text in files.items():
        if not f.endswith(".py"):
            continue
        lines, doc = text.split("\n"), field(1, f)
        for name, (file, n) in where.items():
            if file == f:
                end = n
                while end + 1 < len(lines) and (lines[end + 1].startswith(" ") or not lines[end + 1].strip()):
                    end += 1
                while not lines[end].strip():
                    end -= 1
                occ = field(1, b"".join(map(varint, (n, 4, 4 + len(name))))) + field(2, symbol(f, name)) + field(3, 1)
                doc += field(2, occ + (field(7, b"".join(map(varint, (n, 0, end, 0)))) if bodies else b""))
        for n, line in enumerate(lines):
            for name, (file, _) in where.items():
                if name + "(" in line and not line.startswith("def "):
                    doc += field(2, field(1, b"".join(map(varint, (n, 0, 3)))) + field(2, symbol(file, name)))
        index += field(2, doc)
    return index


class Shop(unittest.TestCase):
    def setUp(self):
        self.root = pathlib.Path(tempfile.mkdtemp())
        self.folder = self.root / "review"
        self.folder.mkdir()
        for name, text in FILES.items():
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text(text)
        (self.folder / "brief.md").write_text("Be careful.\n")
        (self.folder / "questions.md").write_text(QUESTIONS)
        self.git("init", "-q")
        self.commit("first")
        self.settings()

    def tearDown(self):
        shutil.rmtree(self.root)

    def git(self, *a):
        return subprocess.run(["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@t", *a], check=True, capture_output=True, text=True).stdout

    def commit(self, words):
        self.git("add", "-A")
        self.git("commit", "-qm", words)

    def settings(self, **more):
        s = {"repo": "..", "read": ["brief.md", "docs/rules.md"], "areas": [{"name": "orders", "files": "src/orders/*", "read": "docs/orders.md"}], "limits": {"shortest_function": 3}}
        (self.folder / "review.jsonc").write_text(json.dumps(dict(s, **more)))

    def run_script(self, name, *args, expect=0):
        r = subprocess.run([sys.executable, str(SCRIPTS / name), str(self.folder), *map(str, args)], capture_output=True, text=True)
        self.assertEqual(r.returncode, expect, r.stdout + r.stderr)
        return r.stdout + r.stderr

    def index(self, bodies=True, files=None):
        path = self.root / "index.scip"
        path.write_bytes(scip(files or FILES, bodies))
        return self.run_script("graph.py", path)

    def nodes(self):
        self.run_script("tree.py")
        return {n.name: n for n in Review(self.folder).nodes()}


class Graphs(Shop):
    def test_links_run_from_a_body_to_what_it_uses(self):
        self.index()
        g = json.loads((self.folder / "graph.json").read_text())
        short = lambda s: tree.name_of(s)[1]
        self.assertEqual({(short(a), short(b)) for a, b, _ in g["links"]}, set(LINKS))

    def test_bodies_are_worked_out_when_the_index_does_not_give_them(self):
        self.index()
        full = json.loads((self.folder / "graph.json").read_text())
        self.assertIn("worked out", self.index(bodies=False))
        guessed = json.loads((self.folder / "graph.json").read_text())
        self.assertEqual(full["points"], guessed["points"])
        self.assertEqual(full["links"], guessed["links"])

    def ties(self, file, text, seen):
        """A graph of one made-up file, from what an index would say about it: (line, column, symbol, is it a definition, body)."""
        (self.root / file).parent.mkdir(parents=True, exist_ok=True)
        (self.root / file).write_text(text)
        self.commit("more")
        s = lambda name: "scip-typescript npm web 1.0 src/`x.tsx`/" + name
        rows = [{"span": [line - 1, 0, 5], "symbol": s(name), "roles": int(kind), "body": body} for line, name, kind, body in seen]
        real, graphs.documents = graphs.documents, lambda path: [(file, rows)]
        try:
            code = tree.Code(Review(self.folder))
            self.addCleanup(code.close)
            points, links, spots, _ = graphs.build([str(self.root)], code)
        finally:
            graphs.documents = real
        (self.folder / "graph.json").write_text(json.dumps({"points": points, "links": links, "spots": spots}))
        g = tree.Graph(Review(self.folder), code, lambda p: False)
        return {tree.name_of(a)[1]: {tree.name_of(b)[1] for b in some} for a, some in g.uses.items()}, g

    def test_what_a_signature_mentions_belongs_to_the_function(self):
        """In TypeScript, a third of the links were lost this way: the index gives them to a parameter, or to a part of it."""
        text = "type GridRow = {\n  id: Id\n}\ntype Id = string\nexport function Pie({\n  row,\n}: {\n  readonly row: GridRow\n}) {\n  return use(row)\n}\nfunction use(row: GridRow) {\n  return 1\n}\n"
        inner = "Pie().(`{\n  row,\n}`)typeLiteral2:row."
        uses, g = self.ties("src/x.tsx", text, [
            (1, "GridRow#", 1, [0, 0, 2, 1]), (2, "GridRow#id.", 1, []), (2, "Id#", 0, []), (4, "Id#", 1, []),
            (5, "Pie().", 1, [4, 0, 10, 1]), (5, "Pie().[T]", 1, []), (8, inner, 1, []), (8, "GridRow#", 0, []), (10, "use().", 0, []),
            (12, "use().", 1, [11, 0, 13, 1]), (12, "use().(row)", 1, []), (12, "GridRow#", 0, [])])
        self.assertEqual(uses["Pie"], {"GridRow", "use"})
        self.assertEqual(uses["use"], {"GridRow"})
        self.assertEqual(uses["GridRow"], {"Id"})                                            # and the type of a field belongs to its type
        pie = next(s for s in g.points if s.endswith("Pie()."))
        self.assertEqual([tree.name_of(d)[1] for ring in g.rings({pie}, (4000, 4000), lambda f: True) for d in ring], ["use", "GridRow", "Id"])
        self.assertEqual(sorted(tree.name_of(s)[1] for s in g.points if g.is_function(s)), ["Pie", "use"])        # not its type parameter as well

    def test_a_constant_owns_everything_down_to_its_closing_bracket(self):
        text = "const panels = {\n  first: Pie,\n  second: colour('red'),\n}\nconst one = 1\nfunction Pie() {\n  return 1\n}\nfunction colour(x) {\n  return x\n}\n"
        uses, g = self.ties("src/x.tsx", text, [
            (1, "panels.", 1, []), (2, "first0:", 1, []), (2, "Pie().", 0, []), (3, "second0:", 1, []), (3, "colour().", 0, []), (5, "one.", 1, []),
            (6, "Pie().", 1, [5, 0, 7, 1]), (9, "colour().", 1, [8, 0, 10, 1])])
        self.assertEqual(uses, {"panels": {"Pie", "colour"}})                                 # the names of its properties take nothing away
        self.assertEqual({tree.name_of(s)[1]: p["end"] for s, p in g.points.items()}["one"], 5)

    def test_an_index_of_other_code_is_refused(self):
        moved = dict(FILES, **{f: "\n\n\n" + t for f, t in FILES.items()})
        (self.root / "index.scip").write_bytes(scip(moved))
        self.assertIn("clean checkout", self.run_script("graph.py", self.root / "index.scip", expect=1))

    def test_a_graph_that_no_longer_fits_the_commit_is_refused(self):
        self.index()
        for f in FILES:
            (self.root / f).write_text("# moved\n# moved\n" + FILES[f])
        self.commit("moved")
        self.assertIn("doesn't match commit", self.run_script("tree.py", expect=1))

    def test_a_body_only_commit_still_invalidates_the_graph(self):
        self.index()
        changed = SAVE.replace("total -= order.discount", "total = order.total - order.discount")
        (self.root / "src/orders/save.py").write_text(changed)
        self.commit("body only")
        self.assertIn("doesn't match commit", self.run_script("tree.py", expect=1))

    def test_a_zero_link_index_is_allowed(self):
        source = {"src/lonely.py": "def lonely(x):\n    return x\n"}
        (self.root / "src/lonely.py").write_text(source["src/lonely.py"])
        self.commit("lonely")
        self.index(files=source)
        saved = json.loads((self.folder / "graph.json").read_text())
        self.assertEqual(saved["links"], [])
        self.assertTrue(saved["points"])

    def test_a_custom_graph_output_path_is_used(self):
        self.settings(graph="indexes/custom.json")
        self.index()
        self.assertTrue((self.folder / "indexes/custom.json").exists())
        self.run_script("tree.py")

    def test_names(self):
        for s, want in (("rust-analyzer cargo shop 0.1.0 orders/save/impl#[Order][Save]save().", ("Order", "save", "().")),
                        ("rust-analyzer cargo shop 0.1.0 orders/impl#[`Row<T>`]write().", ("Row", "write", "().")),
                        ("rust-analyzer cargo shop 0.1.0 orders/Order#total.", ("Order", "total", ".")),
                        ("scip-typescript npm shop 1.0.0 src/`save.ts`/saveOrder().", ("", "saveOrder", "().")),
                        ("scip-typescript npm shop 1.0.0 src/`save.ts`/Order#save().", ("Order", "save", "().")),
                        ("scip-python python shop 1.0 `shop.save`/save_order().(order)", ("save_order", "order", ")")),
                        ("rust-analyzer cargo shop 0.1.0 orders/tests/", ("", "tests", "/"))):
            self.assertEqual(tree.name_of(s), want)

    def test_test_files(self):
        for path in ("tests/a.rs", "src/x/tests.rs", "src/a.test.tsx", "pkg/a_test.go", "tests/it/a.rs", "src/__tests__/a.js", "test_a.py", "spec/a_spec.rb", "src/test_support/a.rs", "a/OrderTests.cs"):
            self.assertTrue(graphs.TEST_FILE.search(path), path)
        for path in ("src/test-editor/gate.tsx", "src/proving/test_cases.rs", "src/contest.py", "crates/platform-testing/src/lib.rs", "docs/specs/orders.md", "src/latest.ts"):
            self.assertFalse(graphs.TEST_FILE.search(path), path)


class Trees(Shop):
    def test_each_level_holds_what_it_should(self):
        self.index()
        n = self.nodes()
        core, ring1, ring2 = (n["src/orders/save.py" + s] for s in ("", ", ring 1", ", ring 2"))
        self.assertIn("def save_order", core.text)
        self.assertNotIn("write_row(table", "".join(core.pieces))
        self.assertIn("def write_row(table", ring1.text)                      # what it calls
        self.assertIn("def checkout(cart)", ring1.text)                      # what calls it
        self.assertIn("def test_discount", ring1.text)                       # its tests
        self.assertIn("def open_table(name)", ring2.text)
        self.assertNotIn("def open_table(name)", ring1.text)
        self.assertNotIn("make_handle(path):", "".join(ring2.pieces))          # three links away
        self.assertEqual(ring2.pieces[:3], [n["the brief and rules"].text, n["orders"].text, core.text])
        self.assertIn("R-1: Close what you open", ring2.pieces[0])
        self.assertTrue(ring2.pieces[0].startswith("Be careful."))
        self.assertIn("never below zero", ring2.pieces[1])

    def test_each_pass_goes_one_level_deeper(self):
        self.index()
        n = self.nodes()
        passes = lambda name: {q["pass"] for q in n[name].questions if q["kind"] == "correctness"}
        self.assertEqual([passes("src/orders/save.py" + s) for s in ("", ", ring 1", ", ring 2")], [{1}, {2}, {3}])

    def test_functions_are_asked_about_and_tests_are_not(self):
        self.index()
        about = {(q["file"], q["about"]) for n in self.nodes().values() for q in n.questions if q["about"]}
        self.assertEqual(about, {("src/orders/save.py", "save_order"), ("src/orders/save.py", "apply_discount"), ("src/orders/checkout.py", "checkout"),
                                 ("src/store/store.py", "write_row"), ("src/store/store.py", "open_table"), ("src/store/store.py", "make_handle")})

    def test_a_question_reads_well(self):
        self.index()
        q = next(q for q in self.nodes()["src/orders/save.py"].questions if q["about"] == "save_order")
        self.assertEqual(q["ask"], "Question (correctness): Is `save_order` in `src/orders/save.py` right for every input? It starts `def save_order(order):`.\n\nAnswer with one JSON object.")

    def test_when_picks_the_files_a_question_suits(self):
        self.index()
        files = {q["file"] for n in self.nodes().values() for q in n.questions if q["kind"] == "waste"}
        self.assertEqual(files, {"src/orders/save.py", "src/orders/checkout.py"})

    def test_the_same_code_gives_the_same_tree(self):
        self.index()
        self.run_script("tree.py")
        first = (self.folder / "tree.jsonl").read_bytes()
        self.run_script("tree.py")
        self.assertEqual(first, (self.folder / "tree.jsonl").read_bytes())

    def test_the_working_copy_is_never_read(self):
        self.index()
        (self.root / "src/orders/save.py").write_text("half an edit")
        self.assertIn("def save_order", self.nodes()["src/orders/save.py"].text)

    def test_an_edit_changes_only_the_prompts_that_show_it(self):
        self.index()
        keys = lambda: {(q["file"], q["about"], q["kind"], q["pass"]): r.key(n, q) for r in [Review(self.folder)] for n in r.nodes() for q in n.questions}
        self.run_script("tree.py")
        before = keys()
        changed = dict(FILES, **{"src/store/store.py": STORE.replace('path = "data/" + name', 'path = "rows/" + name')})
        (self.root / "src/store/store.py").write_text(changed["src/store/store.py"])
        self.commit("edit open_table")
        self.index(files=changed)
        self.run_script("tree.py")
        after = keys()
        differ = {k[0::3] for k in before if before[k] != after[k]}
        self.assertEqual({f for f, _ in differ}, {"src/store/store.py", "src/orders/save.py"})
        self.assertEqual({p for f, p in differ if f == "src/orders/save.py"}, {3})      # open_table is two links from save_order

    def test_widely_used_and_long_code_shows_only_its_first_line(self):
        self.index()
        old = tree.LONG_BODY
        try:
            tree.LONG_BODY = 4
            with contextlib.redirect_stdout(io.StringIO()):
                tree.Builder(Review(self.folder)).build()
        finally:
            tree.LONG_BODY = old
        ring = {n.name: n for n in Review(self.folder).nodes()}["src/orders/save.py, ring 1"].text
        self.assertIn("def write_row(table, key, value):", ring)
        self.assertNotIn("connection.put", ring)

    def test_ring_limits_keep_what_the_code_calls(self):
        self.index()
        self.settings(limits={"shortest_function": 3, "ring1": 60, "ring2": 0})
        n = self.nodes()
        self.assertIn("def write_row", n["src/orders/save.py, ring 1"].text)
        self.assertNotIn("def checkout", n["src/orders/save.py, ring 1"].text)
        self.assertNotIn("src/orders/save.py, ring 2", n)
        self.assertEqual({q["pass"] for q in n["src/orders/save.py, ring 1"].questions if q["about"]}, {2, 3})      # nothing is lost when a ring is empty

    def test_nothing_is_shown_twice_or_let_in_late(self):
        """a uses b, c and d, which all use each other. All three are one link away, so ring 2 is only e."""
        g = tree.Graph.__new__(tree.Graph)
        at = lambda n: "scip-test pip shop 1.0 m/%s()." % n
        g.points = {at(n): {"file": "m.py", "line": k, "start": k, "end": k} for k, n in enumerate("abcde", 1)}
        g.uses, g.ties = tree.collections.defaultdict(tree.collections.Counter), tree.collections.defaultdict(tree.collections.Counter)
        for x, y in ("ab", "ac", "ad", "bc", "cd", "db", "de"):
            g.uses[at(x)][at(y)] += 1
            g.ties[at(x)][at(y)] += 1
            g.ties[at(y)][at(x)] += 1
        g.is_test, g.is_function, g.size, g.hub = lambda s: False, lambda s: True, lambda s: 10, lambda s: False
        names = lambda limits: ["".join(sorted(tree.name_of(s)[1] for s in ring)) for ring in g.rings({at("a")}, limits, lambda f: True)]
        self.assertEqual(names((100, 100)), ["bcd", "e"])
        self.assertEqual(names((20, 100))[1].strip("e"), "")                  # what didn't fit in ring 1 isn't let in by ring 2

    def test_areas_can_hold_areas(self):
        self.index()
        self.settings(areas=[{"name": "python", "files": "*.py", "read": "docs/rules.md", "areas": [{"name": "orders", "files": "src/orders/*", "read": "docs/orders.md"}]}], read=["brief.md"])
        n = self.nodes()
        self.assertEqual(n["src/orders/save.py"].areas, ["python", "orders"])
        self.assertEqual(n["src/store/store.py"].areas, ["python"])
        self.assertEqual(len(n["src/orders/save.py"].pieces), 4)

    def test_documents_need_no_graph(self):
        self.settings(files="docs/*.md", read="brief.md", areas=[])
        (self.folder / "questions.md").write_text("Answer in JSON.\n\n## Coherence\nAsk: each file\n\n1. Does `{file}` contradict itself?\n2. Is `{file}` clear?\n")
        n = self.nodes()
        self.assertEqual([len(x.questions) for x in n.values()], [0, 2, 2])

    def test_a_file_missing_from_the_graph_is_reported(self):
        self.index(files={f: t for f, t in FILES.items() if "store" not in f})
        self.settings(files="src/*.py")
        self.assertIn("1 file isn't in the graph", self.run_script("tree.py"))

    def test_mistakes_in_the_settings_are_explained(self):
        self.index()
        self.settings(read=["brief.md", "docs/nope.md"])
        self.assertIn("docs/nope.md", self.run_script("tree.py", expect=1))
        self.settings(commit="nowhere")
        self.assertIn("nowhere", self.run_script("tree.py", expect=1))
        (self.folder / "review.jsonc").write_text('{\n// fine\n"repo": ".."\n"read": 1}')
        self.assertIn("line 4", self.run_script("tree.py", expect=1))

    def test_long_files_are_split_between_functions(self):
        rnd = random.Random(1)
        lines = []
        for k in range(40):
            lines += ["def f%d():" % k] + ["    x = %d" % rnd.random() for _ in range(rnd.randrange(2, 9))] + [""]
        spans = tree.split(lines, 600)
        self.assertGreater(len(spans), 3)
        self.assertEqual([a for a, _ in spans[1:]], [b + 1 for _, b in spans[:-1]])          # nothing lost, nothing twice
        self.assertEqual((spans[0][0], spans[-1][1]), (1, len(lines)))
        self.assertTrue(all(lines[a - 1].startswith("def ") for a, _ in spans))
        self.assertTrue(all(sum(len(x) + 1 for x in lines[a - 1:b]) <= 600 for a, b in spans))


class Engines(unittest.TestCase):
    def check(self, saves, read_speed=2e6, **k):
        fake = FakeEngine(saves=saves, slots=8, answer_time=lambda ask: 2.5 if "sixty" in ask else .03, read_speed=read_speed, **k)
        try:
            e = engines.Engine({"url": fake.url, "model": "m"})
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                good = engines.test(e, 4000, [1, 4, 8])
            return good, e.layout, out.getvalue()
        finally:
            fake.close()

    def test_it_finds_the_layout_that_suits_the_engine(self):
        self.assertEqual(self.check("system")[:2], (True, "system"))
        self.assertEqual(self.check("blocks")[:2], (True, "system"))
        self.assertEqual(self.check("turns")[:2], (True, "turns"))

    def test_it_fails_an_engine_that_reuses_nothing(self):
        good, _, out = self.check("nothing")
        self.assertFalse(good)
        self.assertIn("FAILED", out)

    def test_it_notices_when_requests_do_not_share_the_prompt(self):
        good, _, out = self.check("system", shares=1)
        self.assertFalse(good)
        self.assertIn("don't share one copy", out)
        good, _, out = self.check("system", shares=4)
        self.assertTrue(good)
        self.assertIn('"slots": 4', out)

    def test_it_judges_by_time_when_reuse_is_not_reported(self):
        self.assertTrue(self.check("system", reports=False, read_speed=5e4)[0])
        self.assertFalse(self.check("nothing", reports=False, read_speed=5e4)[0])

    def test_it_finds_out_when_loads_have_to_come_in_pairs(self):
        good, layout, out = self.check("taken")
        self.assertTrue(good, out)
        self.assertRegex(out, r"Lasts +1 of 4 questions read it again")
        self.assertRegex(out, r"in pairs +0 of 4 questions read it again +OK")
        self.assertIn('"pair": true', out)
        self.assertNotIn('"pair"', self.check("system")[2])

    def test_it_says_what_went_wrong_when_requests_fail(self):
        good, _, out = self.check("system", refuses_above=4)
        self.assertTrue(good)
        self.assertIn('"slots": 4', out)
        self.assertRegex(out, r"\d of 8 failed, so this is as far as it goes: HTTP 503")
        self.assertNotIn("don't share", out)

    def test_it_suggests_the_level_where_output_stops_rising(self):
        self.assertIn('"slots": 8', self.check("system")[2])

    def test_pair_load_captures_worker_exceptions(self):
        e = engines.Engine.__new__(engines.Engine)
        e.pair = True
        def send(*args, **kwargs):
            raise RuntimeError("worker failed")
        e.send = send
        with self.assertRaisesRegex(RuntimeError, "worker failed"):
            e.load(["prompt"])

    def test_lasts_captures_worker_exceptions(self):
        class Broken:
            def load(self, pieces):
                reply = engines.Reply()
                reply.prompt = reply.size = 1
                return reply
            def send(self, *args, **kwargs):
                raise RuntimeError("worker failed")
        with self.assertRaisesRegex(RuntimeError, "worker failed"):
            engines.lasts(Broken(), 10, random.Random(1))


class Collecting(Shop):
    def review(self, answer):
        """Walk the shop with made-up answers and collect them."""
        fake = FakeEngine(answer=answer)
        try:
            self.index()
            self.settings(engine={"url": fake.url, "model": "m", "slots": 8})
            self.run_script("tree.py")
            self.run_script("walk.py")
            self.run_script("collect.py")
        finally:
            fake.close()
        return json.loads((self.folder / "findings.json").read_text())["findings"], (self.folder / "findings.md").read_text()

    def test_the_ranked_list(self):
        def answer(ask, body):
            bug = dict(severity="major", location="src/orders/save.py, apply_discount", evidence="total -= order.discount", explanation="A big discount makes the total negative.")
            if "`apply_discount`" in ask and "right for every" in ask or "`apply_discount`" in ask and "lose" in ask:
                return verdict("issue", **bug), "stop"
            if "`save_order`" in ask and "callers" in ask:                     # the fault it finds is in a helper
                return verdict("issue", **bug), "stop"
            if "`checkout`" in ask and "lose" in ask:
                return verdict("issue", severity="major", location="src/orders/checkout.py, checkout", evidence="this line was never there", explanation="Made up."), "stop"
            if "`write_row`" in ask and "lose" in ask:
                return verdict("issue", severity="minor", location="src/store/store.py, write_row", evidence="connection.close()", explanation="Not closed on an error."), "stop"
            if "`open_table`" in ask and "callers" in ask or "`make_handle`" in ask and "right for every" in ask:
                return verdict("unsure", explanation="I would need to see make_handle."), "stop"
            if "`make_handle`" in ask and "lose" in ask:
                return verdict("clean", other_issues=[{"file": "src/store/store.py", "function": "write_row", "severity": "minor", "evidence": "connection.close()", "description": "Leaks."}]), "stop"
            return verdict("clean"), "stop"
        found, text = self.review(answer)
        got = [(f["severity"], f["group"], f["about"], f["flagged"], f["mentions"]) for f in found]
        self.assertEqual(got, [("major", "agreed", "apply_discount", 3, 0), ("major", "dropped", "checkout", 1, 0), ("minor", "agreed", "write_row", 1, 1), ("unknown", "uncertain", "open_table", 0, 0)])
        self.assertIn("Nothing here has been checked yet", text)
        self.assertIn("total -= order.discount", text)

    def test_a_serious_problem_is_not_hidden_by_what_else_is_in_its_file(self):
        """In our first full review, 133 problems that a pass had called serious were filed as minor and never checked."""
        self.settings()
        (self.folder / "questions.md").write_text(QUESTIONS.replace("1. Does `{file}` do anything twice?", "1. Does `{file}` do anything twice?\n2. Is `{file}` wasteful?\n3. What does `{file}` waste?"))
        minor = dict(severity="minor", location="src/orders/save.py", evidence='write_row("orders", order.id, total)', explanation="It writes one row at a time.")

        def answer(ask, body):
            if "`src/orders/save.py`" in ask and "anything twice" in ask:
                return verdict("issue", severity="major", location="src/orders/save.py, save_order", evidence="total = apply_discount(order)", explanation="It works out the discount twice."), "stop"
            if "`src/orders/save.py`" in ask and ("wasteful" in ask or "waste?" in ask):
                return verdict("issue", **minor), "stop"
            return verdict("clean"), "stop"
        found, text = self.review(answer)
        self.assertEqual([(f["severity"], f["group"], f["flagged"], f["asked"], f["reports"][0]["evidence"]) for f in found],
                         [("major", "uncertain", 1, 3, "total = apply_discount(order)"), ("minor", "agreed", 2, 3, 'write_row("orders", order.id, total)')])
        self.assertIn("reported by 1 of 3 passes", text)

    def test_one_pass_is_enough_to_make_a_problem_serious(self):
        def answer(ask, body):
            if "`apply_discount`" in ask:
                return verdict("issue", severity="major" if "callers" in ask else "minor", location="src/orders/save.py, apply_discount", evidence="total -= order.discount", explanation="It can go negative."), "stop"
            return verdict("clean"), "stop"
        found, _ = self.review(answer)
        self.assertEqual([(f["severity"], f["flagged"]) for f in found], [("major", 3)])

    def test_a_serious_remark_is_not_buried_in_a_minor_problem(self):
        """Seen on a real run: the judge settled the minor problem and said that the other was not what it had been asked."""
        line = "total -= order.discount"

        def answer(ask, body):
            if "`apply_discount`" in ask and "right for every" in ask:
                return verdict("issue", severity="minor", location="src/orders/save.py, apply_discount", evidence=line, explanation="It repeats what another function does."), "stop"
            if "`save_order`" in ask:
                return verdict("clean", other_issues=[{"file": "src/orders/save.py", "function": "apply_discount", "severity": severity, "evidence": line, "description": words}
                                                      for severity, words in (("major", "The total can go negative."), ("minor", "The same thing is done elsewhere."))]), "stop"
            return verdict("clean"), "stop"
        found, _ = self.review(answer)
        self.assertEqual([(f["severity"], f["kind"], f["flagged"], f["mentions"], f["reports"][0]["explanation"]) for f in found],
                         [("major", "other", 0, 3, "The total can go negative."), ("minor", "correctness", 1, 3, "It repeats what another function does.")])

    def test_telling_problems_apart(self):
        r = lambda evidence, how="flagged": {"evidence": evidence, "how": how}
        apart = lambda reports, one_function=True: [[x["evidence"] for x in g] for g in collect.problems(reports, one_function)]
        long = "WHERE course IS NOT DISTINCT FROM $1 AND moment >= $2"
        self.assertEqual(len(apart([r(long + " \\"), r(long)])), 1)                             # cut in a different place
        self.assertEqual(len(apart([r("let zone = clone(zone);\nlet out = start(zone);"), r("let zone = clone(zone); let out = start(zone);")])), 1)    # run together
        self.assertEqual(len(apart([r("total -= order.discount"), r("connection.close()")])), 2)
        self.assertEqual(len(apart([r("total -= order.discount"), r("connection.close()"), r("total -= order.discount\nconnection.close()")])), 1)      # the third one joins them
        self.assertEqual(len(apart([r("} else {\n    first_thing(order)"), r("} else {\n    second_thing(order)")])), 2)       # a line that could be from anywhere joins nothing
        self.assertEqual(apart([r("total -= order.discount"), r("x = 1")]), [["total -= order.discount", "x = 1"]])            # the same function
        self.assertEqual(len(apart([r("total -= order.discount"), r("x = 1")], one_function=False)), 2)                        # only the same file
        self.assertEqual(len(apart([r("", "open"), r("", "open"), r("total -= order.discount")], one_function=False)), 2)       # one open question about the file

    def test_functions_that_share_a_short_name_stay_apart(self):
        flagged = lambda quote, where: {"from": "pass 1", "how": "flagged", "severity": "major", "location": where, "rule": "", "evidence": quote, "explanation": "", "quoted": True, "answer": "k"}
        functions = {"src/errors.rs": {"ReadError::into_port", "SaveError::into_port", "Store::open"}, "src/deep/store.rs": {"Disk::open"}}
        said = [(("src/errors.rs", "ReadError::into_port", "correctness"), ("src/errors.rs", "into_port"), flagged("Self::Read(_) => Domain,", "")),
                (("src/errors.rs", "SaveError::into_port", "correctness"), ("src/errors.rs", "SaveError::into_port"), flagged("Self::Save(_) => Domain,", "")),
                (("src/errors.rs", "Store::open", "correctness"), ("deep/store.rs", "open(path)"), flagged("let handle = make(path);", "")),            # it blames a helper elsewhere, loosely
                (("src/errors.rs", "Store::open", "correctness"), ("src/errors.rs", "lines 10 to 20"), flagged("let name = root.join(name);", "")),        # not a function
                (("src/errors.rs", "Store::open", "efficiency"), ("src/errors.rs", "SaveError.into_port()"), flagged("Self::Save(_) => Domain,", "")),
                (("src/errors.rs", "Store::open", "security"), ("src/errors.rs", "into_port"), flagged("Self::Other(_) => Domain,", ""))]                 # it could be either one
        found = collect.sort_out(said, functions, collections.Counter())
        self.assertEqual(sorted((f["file"], f["about"], f["kind"]) for f in found), [
            ("src/deep/store.rs", "Disk::open", "correctness"), ("src/errors.rs", "ReadError::into_port", "correctness"), ("src/errors.rs", "SaveError::into_port", "correctness"),
            ("src/errors.rs", "SaveError::into_port", "efficiency"), ("src/errors.rs", "Store::open", "correctness"), ("src/errors.rs", "into_port", "security")])

    def test_places(self):
        self.assertEqual(collect.place("crates/a/src/b.rs, Order::save", "x"), ("crates/a/src/b.rs", "Order::save"))
        self.assertEqual(collect.place("src/a.py:12 save_order", "x"), ("src/a.py", "save_order"))
        self.assertEqual(collect.place("save_order", "x.py"), ("x.py", "save_order"))
        self.assertEqual(collect.last_name("Order::save(order)"), "save")


if __name__ == "__main__":
    unittest.main()
