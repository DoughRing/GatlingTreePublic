# How to build and run GatlingTree

This reference describes what the scripts do and what to know when you change
them. The workflow is in `SKILL.md`; the reasons for the method are in `README.md`.

- [Terms](#terms)
- [Test the engine](#test-the-engine)
- [The graph](#the-graph)
- [The first tree](#the-first-tree)
- [Questions and passes](#questions-and-passes)
- [Walking the tree](#walking-the-tree)
- [Collecting the results](#collecting-the-results)
- [The second tree](#the-second-tree)
- [Reviewing documents](#reviewing-documents)
- [Example settings](#example-settings)
- [Evidence and limits](#evidence-and-limits)

## Terms

| Term | Meaning |
|---|---|
| Prefill | The engine reading the prompt |
| Decode | The engine generating the answer |
| Prefix | The start of a prompt, which can be cached and shared |
| Node | One function, type or constant in the graph |
| Core | The code a step asks about, usually one file |
| Ring 1, ring 2 | Code one or two links away from the core |
| Step | One core with its rings: one branch of the tree |
| Walk | Going through the steps depth first, without waiting for answers |
| Pass | One of the three times each question is asked |

## Test the engine

`engine.py` checks what the walk depends on, with made-up text the engine can't
have seen. `--judge` tests the second tree's engine, which also has to call a
tool, use what it shows, and keep the conversation cached.

1. Reuse: a second question on the same prompt reads only the question.
2. Growth: a longer prompt reads only what was added. The rings depend on
   this.
3. Fork: going back to the shorter prompt, then a different way, still reuses
   it. Every step of the walk depends on this.
4. Lasts: after one question has used a prompt, the next one still finds it.
5. At once: total output rises with the number of requests, and they all
   share one copy of the prompt.

Two layouts. Some models can only pick up a prompt from a place the engine
saved, and engines save different places. The test tries both and suggests one:

| Layout | How a Prompt Grows |
|---|---|
| `system` | All the shared text is one system message, which gets longer |
| `turns` | Each piece is a turn in a conversation, which gets longer |

On one engine we tried, `system` reused nothing when a prompt grew, and `turns`
reused all of it.

Loading in pairs. Some models can only pick up a prompt where the engine
saved its state, and the first question to use a freshly loaded piece takes that
place along. The next one has to read the piece again, and only then is there a
place that lasts. In one test, that made the walk read everything twice. Engines
save a lasting place where two prompts part, so with `"pair": true` each
piece is loaded by two tiny requests at once, which part right after it. The test
suggests this if your engine needs it.

If reuse fails in both, look for a cache too small for the prompt, a chat
template that rewrites earlier messages, or a date near the start of the prompt.

## The graph

`graph.py` reads SCIP index files, which indexers write for most languages:

| Language | Command |
|---|---|
| Rust | `rust-analyzer scip . --output index.scip` |
| TypeScript, JavaScript | `npx @sourcegraph/scip-typescript index` |
| Python | `npx @sourcegraph/scip-python index . --project-name NAME` |
| Go | `scip-go` |

There are others for Java, C++, Ruby and C#.

- Index a clean checkout of the commit. The scripts compare the index with the
  code and refuse one that does not line up.
- A node is a definition with its full body. A link from A to B means that A
  refers to B: a call, a type, or a function passed as a value. The types in a
  signature are links of the function, and the types of fields are links of the
  type they belong to.
- Tests are in the graph as context, because they show what the code is meant to
  do. They are never judged. Review them in a separate run, with questions
  written for them.
- Files the indexer missed are listed by `tree.py`. They get questions about the
  file but none about its functions.
- Check a graph against the code before trusting it with a new language: take
  names that a file imports from the project, and see whether the functions that
  mention them are linked to them. A missed link can hide a finding.

Trim what would drown out the rest. Show only the signature of a very widely used
definition (more than about 60 neighbours), and do not follow its links, or ring 2
becomes half the codebase. Do the same for very long bodies outside the core.

## The first tree

Keep the steps small. Make each core one file, or part of a very large one. Its
functions already belong together, and each question then sees only the code that
matters to it. Smaller steps can increase total reading, so measure the trade-off
on your own codebase.

1. Split the project into areas that share a specification or rules.
2. In each area, make each file a core, and collect its ring 1, then its ring 2.
   If a ring is over its limit, keep what the core calls first; a misunderstood
   callee is a common cause of false findings.
3. Walk the files of one area together, in the order of their paths, so that the
   area's text is read once.

The rings stop at their limits. They take what the code calls first, then the
types it uses, then its callers and tests. Choose limits that fit the model and
measure what they include.

Each prompt is built from the same pieces every time:

```text
level 0 = brief + rules + area spec + core
level 1 = level 0 + ring 1
level 2 = level 1 + ring 2
```

The same code and settings always give the same tree. That is what lets a later
run reuse the answers to every prompt that hasn't changed.

Grouping files that share neighbours can save reading, but editing the code can
reshuffle the groups. A later review may then ask more questions again. Keep
file-based cores when stable prompt reuse matters more than the saved reading.

A codebase can be larger than the model's context limit when each step fits. Only
one step has to fit at a time.

## Questions and passes

Choose the unit to suit the question:

| Kind | Ask Once Per |
|---|---|
| Correctness | Function |
| Standards | File, or rule and file |
| Efficiency, duplication | File |
| Security | File that handles input, access, storage or processes |
| Concurrency | File that uses transactions, locks or background tasks |

A good question is a few sentences long, names its target and says what to look
for. Three wordings of one correctness question:

1. "Work out what `save` does for every input its callers can pass, including
   empty, missing and error cases. Is that what its name, types, documentation
   and callers require?"
2. "Trace `save` through each branch with concrete values. Can any reachable
   input give a wrong result, a swallowed error, a lost value or a crash?"
3. "Read the callers of `save` first and state what they need from it. Then
   check the body against that, edge cases included."

The passes run at levels 0, 1 and 2. A problem reported at only one level is a
hint that the answer depends on code further out.

Severity. Every problem reported is rated major or minor. If a rule states
its own severity, that wins. One pass is enough to make a problem serious,
because the second tree rates it again.

Optional rebuttal. Right after a flagged answer, ask one more question: "Try
to show this is wrong." It helps with sorting, but the rebutter sees no more code
than the reviewer did, and the walk may have moved on, so its step has to be read
again. Never use it to reject a finding.

## Walking the tree

`walk.py` does the following:

```text
for each piece of the tree, from the top down:
    load the piece                    # a one-token request; reads only what is new
    for each question on it:
        wait for a free slot          # the only wait in the whole walk
        send the question             # don't wait for its answer
```

Do not finish one step before starting the next. Some answers take many times
longer than others, so waiting for the last one leaves much of the machine idle
at the end of every step.

Keep only the current path cached. A question holds on to its own context once it
is running, so a step can leave the cache as soon as its last question has been
sent. If the engine allows it, tell it not to cache the state after each answer.
If the engine pushes a question's context out, the walk has to read it again.
Measure this on your own engine.

Stopping and starting. Each answer is saved to a file as it arrives. A `STOP` file
or Ctrl-C drops the requests in flight. The next run loads the path of the first
step with unanswered questions and asks only those, which costs one prefill.
`--only` walks one section.

Reviewing again after a change. Each answer is stored under a fingerprint of its
exact prompt, question, model and settings. Rebuild the tree at a new commit and
walk again, and only prompts whose text changed are asked. Because the rings are
part of the prompt, editing a function also asks again about the code that uses
it.

Practical points:

- Keep requests in flight at or below what the engine can run together. If
  requests queue, the next step's load gets stuck behind them.
- Run it alone. Other work takes both cache and slots.
- Watch the cache-hit rate and the number of busy slots. The walk shows how much
  of the prompt text could be reused if every piece were read once. If it stays
  well below that, or slots sit idle, stop and find out why.
- An answer that fails is asked again at the end, up to three times. One that runs
  out of room is not, because asking again rarely makes it shorter. The second
  tree settles it. Neither is ever counted as clean.
- If the engine goes away, the walk waits for it, then reloads its path before
  asking anything. Sending everything at once to a cold cache would make each
  request read the whole prompt.
- Only one walk can run in a folder at a time. If an answer can't be saved, a full
  disk for example, the walk stops at once.

## Collecting the results

`collect.py` works out which reports are about the same problem, and lists each
problem once. Reports belong together when they answer the same kind of question
about the same file or function, and quote the same code. Something mentioned in
passing joins the problem whose code it quotes, but only if it names the same rule
or is just as serious. Otherwise it is a problem of its own.

Keep different problems apart. A question about a whole file often brings up
several, and one function can have two. If they are bundled, a minor one can
outvote a serious one, and the check that follows settles only one of them. Rate
and check each problem separately.

The serious ones come first, and within that the best supported:

- Agreed: at least two questions report it, and the quoted code exists.
- Uncertain: one question reports it, or a pass couldn't tell or gave no
  usable answer.
- Dropped: the quoted code isn't there, or it was only mentioned once in
  passing.

## The second tree

The first tree collects candidates. The second checks serious findings and
unanswered questions; minor problems are optional. `settle.py` builds and walks
the second tree.

What goes in: every problem that any pass called serious, including the dropped
ones, and every question that got no clear answer. `--minor` adds the minor
problems. Questions where every pass answered "clean" are finished. The report
says what was not reached.

Which model: the biggest you can run locally. It shares no cache with the first
model, which is why this is a new tree and not an extension of the first. When
the same model is used for both trees, the checks are separate conversations,
not independent model validation.

The prompt, again from most shared to least shared:

1. the tools, which engines put at the very top
2. the judge's brief: how to check a report, and what counts as proof
3. the reviewers' brief, the rules and the area's specification
4. the code or source text concerned, with both rings when they apply, just as
   the reviewers saw it
5. one problem to settle: the quoted code or source text, and what each reviewer
   said, with their reasoning

The instructions are in `judge.md`:

- Treat each report as a claim. Read the material it depends on, wherever it is.
- For code, check that the callers can actually produce the input it describes.
- Check the specification, comments and tests for intended behaviour. For a
  document, read the governing source text.
- For a rule breach, read the rule's exact wording.
- Answer `real`, `not_real` or `unsure`, with a severity, the reason, and the line
  or passage that decides it.

The second stage gives the model tools. For code, it can search the repository,
list folders and read files at the same commit. For documents, give it equivalent
access to the source text. The tree supplies the nearby material; the tools reach
the rest. Every request has to carry the same tools, because they sit above
everything else in the prompt.

Each check is a conversation, and every look adds to it. Keep it cached between
looks, or every look reads it all again. Some engines do this by themselves.
Others have to be told which requests belong together, which is what `{id}` in
`question_request` is for.

Each check settles one problem. Consensus: each problem gets two checks that know
nothing of each other. If they disagree on whether it is real, or on how serious
it is, a third decides. If that does not settle it, it is reported as unsettled.

One fault, listed once. The same fault is often reported from the function and
again from its callers, and not always with the same rating. When the same lines
or source passages decided several verdicts, the report lists them as one problem,
under the most serious rating, and says where else it was reported. Two different
rules broken by the same material stay two problems. If a check disagreed, the
report gives its reason.

When things go wrong: a judge that is still looking after 40 rounds, or that fills
its context, is told to decide with what it has. A search that takes too long is
stopped. A check that ends without a verdict is tried again.

## Reviewing documents

The same method works on long documents. The rules take the place of the coding
standards, sections take the place of functions, and cross-references take the
place of calls. If the whole document fits in one prefix, skip the graph and ask
one question per requirement or section.

The shipped review templates are code-oriented. For a document review, adapt
`brief.md`, `questions.md`, and `judge.md` so that each question and check names a
section or source passage. Use the document's source text as evidence and give the
judge access to that text. Do not use the code graph unless cross-references
require one.

## Example settings

These are starting points from development, not validated defaults. Measure your
own engine, model and codebase.

| Setting | Value |
|---|---|
| Step size | One file, split above 10,000 tokens |
| Ring 1, ring 2 limits | 8,000 and 4,000 tokens for one file |
| Requests in flight | 96 to 128 |
| First-tree effort | Low; measure the effect of higher effort |
| Second-stage effort | Medium; measure the effect of higher effort |
| Thinking | On; repeated questions can change verdicts when it is off |
| Longest answer | 30,000 tokens, only to stop a runaway. Let the model think for as long as it needs. If that is too slow, tune its thinking or choose another model |
| Output format | JSON, not strictly enforced. Strict mode can reduce speed |
| Clean answers | One sentence of rationale; check for lost detection |

## Evidence and limits

Small tests have checked planted-bug detection and document-rule reviews. The
included unit tests use a fake engine. These results do not prove that a full
review will find every problem.

### What remains unvalidated

- A full-size walk. The walk has been checked on a reduced run, but full-size
  reuse, concurrency and runtime remain unmeasured.
- A full second-stage run. The second stage has been checked on a small sample
  with the same model as reviewer and judge. Separate conversations do not make
  that independent validation with a larger judge.

### Known limits

- Validators can agree and still be wrong. A shared blind spot can affect every
  pass and every check.
- Do not expect `unsure` from the first tree. The second tree is responsible for
  catching guesses.
- Judgments of taste, such as whether duplication is worth fixing, can vary from
  run to run.
- The second stage is slow for each finding. Budget time for it separately.
- Coverage depends on the index, selected files and completed questions. Tests
  and specifications can be context without being reviewed.
