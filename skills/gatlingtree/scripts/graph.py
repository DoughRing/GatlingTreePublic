#!/usr/bin/env python3
"""Map how the code connects, from the index files of a real indexer.

    python3 graph.py REVIEW_FOLDER INDEX.scip [web/index.scip=web/ ...]

An index is a SCIP file. Most languages have an indexer that writes one:

    Rust                     rust-analyzer scip .
    TypeScript, JavaScript   scip-typescript index
    Python                   scip-python index . --project-name NAME
    Go                       scip-go
    Java, Kotlin, Scala      scip-java index

Make the index from a clean checkout of the commit being reviewed, or the line numbers won't match the code. If an index
was made inside a folder of the repository, add =FOLDER/ so its paths start at the top.

Writes graph.json. Each point is a definition (a function, type, constant or field) with the lines of its body. Each link
says that one body refers to another definition: a call, a type, or a function passed along.
"""
import argparse
import collections
import json
import os
import pathlib
import re

from review import Review, fail

# Folders and files that hold tests, by the usual names. "tests" in review.jsonc replaces this.
TEST_FILE = re.compile(r"(^|/)(tests?|__tests__|test_(support|utils|helpers))(/|\.\w+$)|(^|/)spec/.*\.(rb|js|ts)$|(^|/)(test_[^/]*|conftest)\.py$"
                       r"|[._-](tests?|spec)\.\w+$|[a-z0-9](Tests?|Spec)\.(java|kt|cs|scala|swift|php)$")


# ---------------------------------------------------------------- a small reader for SCIP's protobuf

def varint(b, i):
    value = shift = 0
    while True:
        c = b[i]
        i += 1
        value |= (c & 0x7F) << shift
        if c < 0x80:
            return value, i
        shift += 7


def fields(b):
    i, n = 0, len(b)
    while i < n:
        key, i = varint(b, i)
        number, kind = key >> 3, key & 7
        if kind == 0:
            v, i = varint(b, i)
        elif kind == 2:
            size, i = varint(b, i)
            v, i = b[i:i + size], i + size
        elif kind in (1, 5):
            size = 8 if kind == 1 else 4
            v, i = b[i:i + size], i + size
        else:
            raise ValueError("this is not a SCIP file")
        yield number, kind, v


def numbers(v, kind):
    if kind == 0:
        return [v]
    out, i = [], 0
    while i < len(v):
        x, i = varint(v, i)
        out.append(x)
    return out


def lines_of(span):
    """SCIP spans are [line, char, line, char] or [line, char, char], counting from 0."""
    return (span[0], span[2]) if len(span) == 4 else (span[0], span[0])


def documents(path):
    for number, _, v in fields(pathlib.Path(path).read_bytes()):
        if number != 2:
            continue
        name, seen = "", []
        for n, _, w in fields(v):
            if n == 1:
                name = w.decode()
            elif n == 2:
                o = {"span": [], "symbol": "", "roles": 0, "body": []}
                for m, kind, x in fields(w):
                    if m == 1:
                        o["span"] += numbers(x, kind)
                    elif m == 2:
                        o["symbol"] = x.decode()
                    elif m == 3:
                        o["roles"] = x
                    elif m == 7:
                        o["body"] += numbers(x, kind)
                if o["span"] and o["symbol"] and not o["symbol"].startswith("local "):
                    seen.append(o)
        yield name, seen


# ---------------------------------------------------------------- bodies, for indexers that don't give them

def body_end(lines, start):
    """The last line of the definition that starts on this line (both from 0), judged by its layout."""
    first = lines[start] if start < len(lines) else ""
    indent = len(first) - len(first.lstrip())
    end = start
    for k in range(start + 1, len(lines)):
        line = lines[k]
        if not line.strip():
            continue
        depth = len(line) - len(line.lstrip())
        if depth > indent:
            end = k
        elif depth == indent and re.match(r"\s*[)\]}]", line):                # a closing bracket, or the end of a long signature
            end = k
            if not re.search(r"[({\[:]\s*$", line):
                break
        elif end == start and re.match(r"\s*\{\s*$", line):
            end = k
        else:
            break
    return end


# ---------------------------------------------------------------- the graph

def build(indexes, code):
    """-> points, links, and for test code that sits outside every definition, the lines where it refers to something"""
    points, links, spots = {}, collections.Counter(), collections.defaultdict(lambda: collections.defaultdict(list))
    guessed = 0
    for spec in indexes:
        path, _, prefix = spec.partition("=")
        if not pathlib.Path(path).exists():
            fail("%s doesn't exist." % path)
        for name, seen in documents(path):
            file, inside = prefix + name, []
            seen = [o for o in seen if not o["symbol"].endswith(":")]          # {colour: red()} would make a definition of "colour", and take red
            for o in seen:
                if o["roles"] & 1:                                         # a definition
                    line = lines_of(o["span"])[0]
                    if o["body"]:
                        first, last = lines_of(o["body"])
                    else:
                        first = last = line
                        inner = o["symbol"].split(" ", 4)[-1]
                        if re.search(r"(\(\+?\w*\)\.|#)$", inner) or re.search(r"\w`?\.$", inner) and not re.search(r"#|\(\+?\w*\)\.", inner):
                            last = body_end(code.lines(file), line)            # a function, a type or a constant without its body
                            guessed += last > line
                    points.setdefault(o["symbol"], {"file": file, "line": line + 1, "start": first + 1, "end": last + 1})
                    inside.append((first, last, o["symbol"]))
            for o in seen:
                if o["roles"] & 1:
                    continue
                line = lines_of(o["span"])[0]
                around = [d for d in inside if d[0] <= line <= d[1]]
                owner = min(around, key=lambda d: d[1] - d[0])[2] if around else None
                if TEST_FILE.search(file) and (owner is None or owner.endswith("/")):    # a test written as a callback
                    owner = "test-file " + file
                    points.setdefault(owner, {"file": file, "line": 1, "start": 1, "end": 1})
                    spots[owner][o["symbol"]].append(line + 1)
                if owner and owner != o["symbol"]:
                    links[(owner, o["symbol"])] += 1
    links = [[a, b, n] for (a, b), n in sorted(links.items()) if a in points and b in points]
    return points, links, spots, guessed


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder")
    ap.add_argument("index", nargs="+")
    a = ap.parse_args()
    from tree import Code
    review = Review(a.folder)
    code = Code(review)
    try:
        points, links, spots, guessed = build(a.index, code)
        if not points:
            fail("no definitions were found. Check that the index covers this code.")
        wrong = code.mismatches(points)
        if wrong > .05:
            fail("%.0f%% of the definitions aren't where the index says. Make the index from a clean checkout of %s." % (100 * wrong, code.commit))
        path = review.path(os.path.expanduser(review.settings.get("graph", "graph.json")))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"commit": code.commit, "points": points, "links": links, "spots": spots}))
        print("{}: {:,} definitions in {:,} files, {:,} links".format(path.name, len(points), len({p["file"] for p in points.values()}), len(links)))
        if guessed:
            print("{:,} bodies were worked out from the layout, because the index doesn't give them.".format(guessed))
    finally:
        code.close()


if __name__ == "__main__":
    main()
