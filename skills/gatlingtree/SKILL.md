---
name: gatlingtree
license: MIT
description: "Plan and run an unattended code or document review on a LOCAL inference engine: map the code into a relationship graph, turn it into a tree of shared cached prefixes, walk it without stopping while asking one narrow question per request at high concurrency in three passes, then check serious findings and unanswered questions in a second tree with the biggest local model and tools. Minor problems are optional. Use when the user names GatlingTree, or wants a code or document review, bug hunt, standards sweep, security, efficiency or test review run overnight or as a batch on local models. Not for cloud APIs, quick interactive reviews, or a single small diff."
---

# GatlingTree

Review a codebase with many small questions, each asked on its own against
context the engine has already cached. The run covers only the files and questions
selected for it.

Keep these points in mind when adapting it:

- Long context can cause context rot. A model given many questions at once can
  miss some. Each request asks one question with only the context it needs.
- A function cannot be judged without the code it touches, but whole files are
  mostly distraction. A graph picks the context.
- Reading fresh context for every question would take over the run. Prompts form
  a tree of shared prefixes, and each step reads only what changed.
- Local hardware can be more efficient with many requests running. Questions go
  out all at once, and the walk does not wait for each answer.

## Before you start

Check that this is the right tool:

- Local engine only. If the user has only a cloud API, say the method does
  not carry over (cached tokens are still billed, and the cache isn't theirs to
  control) and suggest an ordinary review.
- Batch work only. For a quick answer or a small diff, review it directly.

Then find out, asking only for what you can't discover yourself:

- the engine's address, the model for the first tree, and the biggest model
  that can run locally for the second;
- what to review, at which commit, and whether to do it all or one section first;
- which kinds of question to ask, and which rules or specifications apply;
- when the machine is free, and whether anything else is using it.

## Workflow

The Python runner uses only the standard library. A complete review also needs
Python 3.9 or later, Git, a local engine, and an indexer or toolchain for the
language being reviewed. The commands below use `GT` for this skill's folder and
`REPO` for the repository being reviewed. `--help` explains each script.

### Set up the review folder

Set `GT` to this skill's folder and `REPO` to the user's repository. Copy the
review folder and its `.gitignore`, then change to the repository:

```
GT=/path/to/gatlingtree
REPO=/path/to/repository
mkdir -p "$REPO/review"
cp -R "$GT/review/." "$REPO/review/"
cp "$GT/review/.gitignore" "$REPO/review/.gitignore"
cd "$REPO"
```

The review belongs in version control. Fill in these files in `"$REPO/review"`
with the user:

- `review.jsonc`: the code, the engine, the rules that apply everywhere, and the
  areas that have their own specification
- `brief.md`: what counts as a problem here, and how to rate it
- `questions.md`: delete the kinds of question that aren't wanted, and add any
  that are. Standards questions need written rules to point at.
- `judge.md`: how the second tree decides what is real. It works as it is for
  code; adapt it for documents.

For a document review, replace the code-oriented questions with one question per
requirement or section. Use the document's sections and source text as the target.
The copied `.gitignore` keeps the large files the scripts make out of version
control.

### Test the engine

```
python3 "$GT/scripts/engine.py" "$REPO/review"
python3 "$GT/scripts/engine.py" "$REPO/review" --judge
```

Put the settings it suggests into `"$REPO/review/review.jsonc"`. If it says
prompts are not being reused, stop and tell the user. Without reuse, the run
would spend its time re-reading.

`--judge` tests the second tree's model, which also has to call tools. If a
different model will do that, fill in the `"judge"` section first. You can use a
quick model for the first tree and a bigger one as the judge.

### Map the code

Make an index from a clean checkout of the commit with a real indexer for the
language. Don't use text search. The commands for each language are in
[references/method.md](references/method.md#the-graph). For Python, for example:

```
git worktree add --detach ../checkout COMMIT
(cd ../checkout && npx @sourcegraph/scip-python index . --project-name NAME)
python3 "$GT/scripts/graph.py" "$REPO/review" ../checkout/index.scip
git worktree remove --force ../checkout
```

Skip the map-the-code workflow for documents.

### Build the first tree

```
python3 "$GT/scripts/tree.py" "$REPO/review"
```

It prints the number of steps and questions, how many files each kind of question
applies to, and any files that aren't in the graph. If a kind applies to too few
files, widen its `When:` line. Then read one whole prompt as the model will see it:

```
python3 "$GT/scripts/tree.py" "$REPO/review" --show src/some/file.py
```

Fix the brief or the areas now, because a change later makes every prompt new.

### Try a short stretch

```
python3 "$GT/scripts/walk.py" "$REPO/review" --steps 10
python3 "$GT/scripts/collect.py" "$REPO/review"
```

Use `--steps 10` for a 10-step trial. If the tree has fewer than 100 steps, use
about a tenth of its total steps instead. Check that the slots stay busy, and
that the share of prompt text reused is close to what the walk says is possible.
On a small project the share can be far lower, which is fine. Read some answers,
clean ones included. Estimate the full run from the measured rate. Show the user
all of this and get their go-ahead before the full run. Offer to do it one section
at a time with `--only`.

### Walk the first tree

```
python3 "$GT/scripts/walk.py" "$REPO/review"
```

Run it in the background, and keep the machine awake. `status.json` shows how it
is going. To stop, create a file called `STOP` in the review folder. To carry on,
run the same command. Finished answers are never lost or asked twice.

After an edit to the code, make the graph and tree again and run the same
command. Only the prompts that changed are asked.

### Collect the results

```
python3 "$GT/scripts/collect.py" "$REPO/review"
```

This lists each problem once in `findings.md`, by severity, then by support:
agreed, uncertain or dropped. It sets the order of work. It does not decide what
is true. Keep every group.

### Walk the second tree

The second tree checks serious findings and unanswered questions. Minor problems
are optional and require `--minor`. Load the biggest local model first, if it is
not the same one. Then:

```
python3 "$GT/scripts/settle.py" "$REPO/review" --steps 5
python3 "$GT/scripts/settle.py" "$REPO/review"
```

A judge checks every problem that any pass called serious, and every question
that got no clear answer. It sees the material and what each reviewer said, and
it has tools to search and read the repository or source document at the reviewed
version. Each check settles one problem. Each problem gets two separate checks,
and a third if they disagree. When the same model is used for both trees, these
are separate conversations, not independent model validation.

Read the verdicts from the short stretch before letting it run, and estimate the
time from it. Each check takes longer than a question in the first tree, but
there are fewer. It stops and carries on like the first walk.

`--minor` adds the minor problems. There are usually several times as many, and
few are worth acting on. Ask the user first.

### Report

`settle.py` ends by writing `report.md`: what is real, worst first, with the code
or source text that decided each one, then what was rejected and what wasn't
covered. Read all of it, and look for entries that contradict each other or whose
fixes would clash, because each was judged on its own. Where a check disagreed,
weigh its reason before you pass the finding on. Then write the user a short
summary, as described in [references/output-format.md](references/output-format.md).

`answers.jsonl` and `verdicts.jsonl` are the record of the whole review, and
`.gitignore` leaves them out because of their size. Tell the user to keep a copy.

## Rules

- One question per request. Never bundle questions to save time.
- Nothing that varies (dates, IDs, the question) goes before shared text.
- Use one model and one effort setting per tree. Changing either breaks reuse.
- Leave thinking on.
- Every answer needs a rationale. Every issue also needs the exact code or source
  text quoted.
- Never discard a problem because the first tree voted it down, and never accept
  one because every pass agreed.
- One problem per check. Problems found in the same file or section are checked
  separately, because a minor one can hide a serious one.
- The results are for a person to act on. Do not change the reviewed code unless
  the user asks.
- Report real figures from the run. If a stage was skipped or cut short, say so.
