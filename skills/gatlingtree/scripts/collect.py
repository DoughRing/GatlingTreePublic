#!/usr/bin/env python3
"""Collect the answers into one ranked list of problems.

    python3 collect.py REVIEW_FOLDER

Each problem is listed once. Reports are about the same problem when they answer the same kind of question, about the same
file or function, and quote the same code. The serious ones come first, and one pass is enough to make a problem serious,
because the second tree rates it again. Within that, the best supported come first:

    agreed       two or more questions reported it, and the code they quote is really there
    uncertain    one question reported it, or it is still open: a pass couldn't tell, or gave no usable answer, and no later
                 pass, which sees more code, could answer it either
    dropped      the quoted code isn't there, or it was only mentioned once in passing

This is the order to check things in. It is not a verdict on what is true: in our first full review, 69% of the serious
problems in the first group were real, and so were 30% of those in the last. The second tree settles that.

Writes findings.json, with everything, and findings.md, to read.
"""
import argparse
import collections
import json
import re
import time

from review import Review, fail

GROUPS = ("agreed", "uncertain", "dropped")
LINE = 15                # a shorter line than this, such as "} else {", could have come from anywhere


def plain(text):
    return re.sub(r"\s+", " ", str(text or "")).strip()


def loosely(name):
    """Order::save, order.save and `save(...)` can all mean the same function."""
    return re.split(r"[\s(]", str(name or "").strip().strip("`"))[0].replace("::", ".").lower()


def last_name(name):
    return loosely(name).split(".")[-1]


def place(location, file):
    """Where an answer says the fault is. -> (file, function or "")"""
    m = re.match(r"\s*([\w./\-\[\]$]+\.\w+)(?::\d+)?\s*[,:]?\s*(.*)", str(location or "").replace("`", ""))
    return (m.group(1), m.group(2).strip()) if m else (file, str(location or "").strip())


def fenced(code):
    """Code as a block in a Markdown file, whatever is in it."""
    code = str(code or "").strip("\n")
    fence = "`" * max(3, 1 + max((len(m) for m in re.findall("`+", code)), default=0))
    return [fence, code, fence]


def is_quoted(evidence, prompt):
    """Is the quoted code in what the model was shown? One whole line is enough. -> True, False, or None with nothing to check"""
    parts = [plain(line) for line in str(evidence or "").split("\n")]
    parts = [p for p in parts if len(p) >= 8]
    if not parts:
        return None
    return any(p in prompt for p in parts)


# ---------------------------------------------------------------- telling problems apart

def lines(evidence):
    """The quoted lines that are long enough to recognise."""
    return [p for p in map(plain, str(evidence or "").split("\n")) if len(p) >= LINE]


def same_code(a, b):
    """Do two quotes share a line? One may be cut short, or have its lines run together."""
    return any(line in plain(b) for line in lines(a)) or any(line in plain(a) for line in lines(b))


def problems(reports, one_function):
    """Reports of different problems, told apart by the code they quote. A report that quotes nothing useful goes with the
    others about its function, or stands alone if it is about a whole file."""
    groups, rest = [], []
    for r in reports:
        if not lines(r["evidence"]):
            rest.append(r)
            continue
        mine = [g for g in groups if any(same_code(r["evidence"], x["evidence"]) for x in g)]
        groups = [g for g in groups if not any(g is m for m in mine)] + [[x for m in mine for x in m] + [r]]
    if one_function:
        if not groups:
            return [rest] if rest else []
        max(groups, key=len).extend(rest)
        return groups
    open_ = [r for r in rest if r["how"] == "open"]
    return groups + [[r] for r in rest if r["how"] != "open"] + ([open_] if open_ else [])


def rank(p):
    """One problem, with its severity, how well it is supported, and the reports that say so."""
    how, said = collections.Counter(r["how"] for r in p["reports"]), [r for r in p["reports"] if r["how"] != "open"]
    checked, rules = [r["quoted"] for r in said if r["quoted"] is not None], collections.Counter(r["rule"] for r in said if r["rule"])
    if checked and not any(checked):
        group = "dropped"
    elif len(said) >= 2:
        group = "agreed"
    elif how["flagged"] or how["open"]:
        group = "uncertain"
    else:
        group = "dropped"
    severity = "unknown" if not said else "major" if any(r["severity"] == "major" for r in said) else "minor"
    return {"severity": severity, "group": group, "file": p["file"], "about": p["about"], "kind": p["kind"], "asked": p["asked"], "flagged": how["flagged"],
            "mentions": how["mentioned"], "unsure": how["open"], "rule": rules.most_common(1)[0][0] if rules else "",
            "reports": sorted(p["reports"], key=lambda r: (r["how"] == "open", r["severity"] != "major", not r["quoted"]))}


# ---------------------------------------------------------------- the answers

def has_run(review):
    """Whether walk.py has written a sitting or any work to this journal."""
    return any({"start", "stop", "load", "failed", "answer"} & r.keys() for r in review.journal())


def collect(review):
    """-> the problems, worst first, and how much of the tree has been answered"""
    answers, failed = {}, {}
    for r in review.journal():
        if "answer" in r:
            answers[r["key"]] = r
        elif "failed" in r:
            failed[r["failed"]] = r["why"]
    said, functions, covered, asked, count = [], collections.defaultdict(set), set(), collections.Counter(), collections.Counter()
    settled = {}                                                               # the last pass that gave a clear answer to each question
    for node in review.nodes():
        prompt = None
        for q in node.questions:
            count["all"] += 1
            functions[q["file"]].add(q["about"])
            key, here, source = review.key(node, q), (q["file"], q["about"], q["kind"]), "pass %d" % q["pass"]
            record, a = answers.get(key), {}
            if record is None:
                count["unanswered"] += 1
                if key not in failed:                                          # not asked yet
                    continue
                count["failed"] += 1
            else:
                a = record["answer"]
                covered.add(q["file"])
            asked[here] += 1
            others = [o for o in a.get("other_issues") or [] if isinstance(o, dict)]
            if (a.get("verdict") == "issue" or others) and prompt is None:
                prompt = plain("".join(node.pieces))

            def report(how, severity, words, evidence="", rule="", location="", **more):
                return dict({"from": source + (", on another question" if how == "mentioned" else ""), "how": how, "severity": severity, "location": location or "", "rule": plain(rule),
                             "evidence": evidence or "", "explanation": words or "", "quoted": is_quoted(evidence, prompt), "answer": key}, **more)
            level = lambda s: "major" if s == "major" else "minor"
            if a.get("verdict") in ("issue", "clean"):
                settled[here] = max(settled.get(here, 0), q["pass"])
            if a.get("verdict") == "issue":
                said.append((here, place(a.get("location"), q["file"]), report("flagged", level(a.get("severity")), a.get("explanation"), a.get("evidence"), a.get("rule"), a.get("location"))))
            elif a.get("verdict") != "clean":
                words = "Couldn't tell. %s" % plain(a.get("explanation")) if a else "No usable answer: %s." % failed[key]
                said.append((here, None, report("open", "unknown", words.strip(), question=q["ask"].split("\n\n")[0], after=q["pass"])))
            for o in others:
                said.append((here, (o.get("file") or q["file"], o.get("function") or ""), report("mentioned", level(o.get("severity")), o.get("description"), o.get("evidence"), o.get("rule"))))
    said = [(here, where, r) for here, where, r in said if r["how"] != "open" or settled.get(here, 0) < r["after"]]
    return sort_out(said, functions, asked), {"asked": count["all"], "unanswered": count["unanswered"], "failed": count["failed"], "files": len(functions), "covered": len(covered)}


def sort_out(said, functions, asked):
    """Put every report with the others about the same problem."""
    def whole(file, near):
        """The file a path means, when it may be cut short."""
        if file in functions or near.endswith("/" + file):
            return file if file in functions else near
        ends = [f for f in functions if f.endswith("/" + file.lstrip("./"))]
        return ends[0] if len(ends) == 1 else file

    def exact(file, name):
        """The function a loose name means."""
        same = [n for n in functions.get(file, ()) if n and last_name(n) == last_name(name)]
        same = [n for n in same if loosely(n) == loosely(name)] or same
        return same[0] if len(same) == 1 else name

    places, passing = collections.defaultdict(list), []
    for (file, about, kind), blamed, report in said:
        if report["how"] == "mentioned":
            there = whole(blamed[0], file)
            passing.append((there, exact(there, blamed[1]) if blamed[1] else "", report))
            continue
        if blamed and about and re.fullmatch(r"[\w$:.<>#]+(\(.*\))?", blamed[1]):
            there = whole(blamed[0], file)
            if last_name(blamed[1]) != last_name(about) or there != file and there in functions:       # it blames another function
                file, about = there, exact(there, blamed[1])
        places[file, about, kind].append(report)

    found = collections.defaultdict(list)
    for (file, about, kind), reports in places.items():
        found[file] += [{"file": file, "about": about, "kind": kind, "asked": asked[file, about, kind], "reports": g} for g in problems(reports, bool(about))]
    for file, about, report in passing:                                       # said in passing: a problem that is already listed, or a new one
        near = [p for p in found[file] if any(same_code(report["evidence"], r["evidence"]) for r in p["reports"])
                or about and not lines(report["evidence"]) and last_name(p["about"]) == last_name(about)]
        alike = lambda what: next((p for p in near if report[what] and any(r[what] == report[what] for r in p["reports"])), None)
        home = alike("rule") or alike("severity")                             # a serious remark about the same line as a minor problem is another problem
        if home is None:
            home = {"file": file, "about": about, "kind": "other", "asked": 0, "reports": []}
            found[file].append(home)
        home["reports"].append(report)
    results = [rank(p) for some in found.values() for p in some]
    return sorted(results, key=lambda r: (r["severity"] != "major", GROUPS.index(r["group"]), -r["flagged"] - r["mentions"], r["file"], r["about"]))


# ---------------------------------------------------------------- the list

def write(review, results, count):
    head, n = review.header(), "{:,}".format
    review.path("findings.json").write_text(json.dumps(dict(count, commit=head.get("commit"), findings=results), indent=1, ensure_ascii=False))
    tally = collections.Counter((r["group"], r["severity"]) for r in results)
    out = ["# What the First Tree Reported", "",
           "%s%s questions about %s files, %s of them unanswered. Made on %s." % (
               "Commit `%s`. " % head["commit"][:12] if head.get("commit") else "", n(count["asked"]), n(count["files"]), n(count["unanswered"]), time.strftime("%Y-%m-%d")), "",
           "**Nothing here has been checked yet.** This is the order to check it in.", "",
           "| Group | Major | Minor | Open |", "|---|---:|---:|---:|"]
    out += ["| %s | %d | %d | %d |" % (g.capitalize(), tally[g, "major"], tally[g, "minor"], tally[g, "unknown"]) for g in GROUPS]
    name = lambda r: "`%s`%s" % (r["file"], ", `%s`" % r["about"] if r["about"] else "")
    support = lambda r: ", and ".join(filter(None, [
        ("reported by %d of %d passes" % (r["flagged"], r["asked"]) if r["flagged"] <= r["asked"] else "reported %d times" % r["flagged"]) if r["flagged"] else "",
        "mentioned %d time%s on other questions" % (r["mentions"], "" if r["mentions"] == 1 else "s") if r["mentions"] else ""]))
    out += ["", "## Major", ""]
    for r in [r for r in results if r["severity"] == "major" and r["group"] != "dropped"]:
        best = r["reports"][0]
        out += ["### %s: %s%s" % (r["group"].capitalize(), r["about"] or r["file"].split("/")[-1], ", %s" % r["rule"] if r["rule"] else ""), "",
                "- **Where:** %s" % name(r), "- **Kind:** %s" % r["kind"], "- **Support:** %s" % support(r), ""]
        if best["evidence"]:
            out += fenced(best["evidence"]) + [""]
        out += [str(best["explanation"]).strip(), ""]
    for title, rows in (("## Minor", [r for r in results if r["severity"] == "minor" and r["group"] != "dropped"]), ("## Open Questions", [r for r in results if r["severity"] == "unknown"]),
                        ("## Dropped", [r for r in results if r["group"] == "dropped"])):
        if rows:
            out += [title, ""] + ["- %s (%s, %s): %s" % (name(r), r["kind"], r["severity"] if title == "## Dropped" else r["group"], plain(r["reports"][0]["explanation"])[:200]) for r in rows] + [""]
    review.path("findings.md").write_text("\n".join(out))
    return tally


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder")
    review = Review(ap.parse_args().folder)
    results, count = collect(review)
    if count["covered"] == 0 and not has_run(review):
        fail("none of the tree's questions have answers yet. Run walk.py first.")
    tally = write(review, results, count)
    print("findings.md: {:,} problems from {:,} answers. Major: {} agreed, {} uncertain, {} dropped.".format(
        len(results), count["asked"] - count["unanswered"], *(tally[g, "major"] for g in GROUPS)))
    if count["unanswered"]:
        print("{:,} questions have no answer yet.".format(count["unanswered"]))


if __name__ == "__main__":
    main()
