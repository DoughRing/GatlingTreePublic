# How to Build and Run GatlingTree

What the scripts do and why, and what to know when you change them. The steps
are in `SKILL.md`, and the reasons for the method are in `README.md`.

- [Terms](#terms)
- [Test the Engine](#test-the-engine)
- [The Graph](#the-graph)
- [The First Tree](#the-first-tree)
- [Questions and Passes](#questions-and-passes)
- [Walking the Tree](#walking-the-tree)
- [Collecting the Results](#collecting-the-results)
- [The Second Tree](#the-second-tree)
- [Reviewing Documents](#reviewing-documents)
- [Settings That Worked](#settings-that-worked)
- [Evidence and Limits](#evidence-and-limits)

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

## Test the Engine

`engine.py` checks what the walk depends on, with made-up text the engine can't
have seen. `--judge` tests the second tree's engine, which also has to call a
tool, use what it shows, and keep the conversation cached.

1. **Reuse:** a second question on the same prompt reads only the question.
2. **Growth:** a longer prompt reads only what was added. The rings depend on
   this.
3. **Fork:** going back to the shorter prompt, then a different way, still reuses
   it. Every step of the walk depends on this.
4. **Lasts:** after one question has used a prompt, the next one still finds it.
5. **At once:** total output rises with the number of requests, and they all
   share one copy of the prompt.

**Two layouts.** Some models can only pick up a prompt from a place the engine
saved, and engines save different places. The test tries both and suggests one:

| Layout | How a Prompt Grows |
|---|---|
| `system` | All the shared text is one system message, which gets longer |
| `turns` | Each piece is a turn in a conversation, which gets longer |

On one engine we tried, `system` reused nothing when a prompt grew, and `turns`
reused all of it.

**Loading in pairs.** Some models can only pick up a prompt where the engine
saved its state, and the first question to use a freshly loaded piece takes that
place along. The next one has to read the piece again, and only then is there a
place that lasts. On our Mac Studio, that made the walk read everything twice.
Engines save a lasting place where two prompts part, so with `"pair": true` each
piece is loaded by two tiny requests at once, which part right after it. The test
suggests this if your engine needs it.

If reuse fails in both, look for a cache too small for the prompt, a chat
template that rewrites earlier messages, or a date near the start of the prompt.

## The Graph

`graph.py` reads SCIP index files, which indexers write for most languages:

| Language | Command |
|---|---|
| Rust | `rust-analyzer scip . --output index.scip` |
| TypeScript, JavaScript | `npx @sourcegraph/scip-typescript index` |
| Python | `npx @sourcegraph/scip-python index . --project-name NAME` |
| Go | `scip-go` |

There are others for Java, C++, Ruby and C#. We have used the first three.

- **Index a clean checkout of the commit.** The scripts compare the index with the
  code and refuse one that doesn't line up.
- A node is a definition with its full body. A link from A to B means that A
  refers to B: a call, a type, or a function passed as a value. The types in a
  signature are links of the function, and the types of fields are links of the
  type they belong to.
- Tests are in the graph as context, because they show what the code is meant to
  do. They are never judged. Review them in a separate run, with questions
  written for them.
- Files the indexer missed are listed by `tree.py`. They get questions about the
  file but none about its functions.
- **Check a graph against the code** before trusting it with a new language: take
  names that a file imports from the project, and see whether the functions that
  mention them are linked to them. On our code, that is 98% in Rust and 99% in
  TypeScript. The first version missed a third of the TypeScript links.

**Trim what would drown out the rest.** Show only the signature of a very widely
used definition (more than about 60 neighbours), and don't follow its links, or
ring 2 becomes half the codebase. Do the same for very long bodies outside the
core.

## The First Tree

**Keep the steps small.** Make each core one file, or part of a very large one.
Its functions already belong together, and each question then sees only the code
that matters to it. On our code, a question has about 15,000 tokens of code
behind it, against 54,000 with blocks of 25,000 tokens and their rings. Smaller
steps read a little more in total, about half an hour's worth in a run of two
days.

1. Split the project into areas that share a specification or rules.
2. In each area, make each file a core, and collect its ring 1, then its ring 2.
   If a ring is over its limit, keep what the core calls first; a misunderstood
   callee is a common cause of false findings.
3. Walk the files of one area together, in the order of their paths, so that the
   area's text is read once.

**The rings stop at their limits.** They take what the code calls first, then the
types it uses, then its callers and tests. On our code, limits of 8,000 and 4,000
tokens showed 99% of the functions a file calls and 91% of its types.

Each prompt is built from the same pieces every time:

```text
level 0 = brief + rules + area spec + core
level 1 = level 0 + ring 1
level 2 = level 1 + ring 2
```

The same code and settings always give the same tree. That is what lets a later
run reuse the answers to every prompt that hasn't changed.

**Why not group files that share neighbours?** We tried it: files with the most
code in common sat together, with that code above them. It saved 8% of the
reading, which is minutes in a run of days. But editing the code reshuffled the
groups, so a second review after 40 commits had to ask 11.9% of the questions
again instead of 8.5%.

A codebase larger than the model's context limit needs no special handling. Only
one step has to fit at a time.

## Questions and Passes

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

**Severity.** Every problem reported is rated major or minor. If a rule states
its own severity, that wins. One pass is enough to make a problem serious,
because the second tree rates it again.

**Optional rebuttal.** Right after a flagged answer, ask one more question: "Try
to show this is wrong." It helps with sorting, but the rebutter sees no more code
than the reviewer did, and the walk may have moved on, so its step has to be read
again. Never use it to reject a finding.

## Walking the Tree

`walk.py` is the core of it. This is all it does:

```text
for each piece of the tree, from the top down:
    load the piece                    # a one-token request; reads only what is new
    for each question on it:
        wait for a free slot          # the only wait in the whole walk
        send the question             # don't wait for its answer
```

**Never finish one step before starting the next.** Some answers take many times
longer than others, so waiting for the last one leaves much of the machine idle
at the end of every step. Our first full run did wait: about 100 of 128 slots
were busy at a time, and more than a third of the time fewer than 112 were.

**Keep only the current path cached.** A question holds on to its own context
once it is running, so a step can leave the cache as soon as its last question
has been sent. If the engine allows it, tell it not to cache the state after each
answer. In our first run, about 2,000 requests found their context pushed out,
and re-reading it was 60% of everything the model read.

**Stopping and starting.** Each answer is saved to a file as it arrives. A `STOP`
file or Ctrl-C drops the requests in flight. The next run loads the path of the
first step with unanswered questions and asks only those, which costs one
prefill. `--only` walks one section.

**Reviewing again after a change.** Each answer is stored under a fingerprint of
its exact prompt, question, model and settings. Rebuild the tree at a new commit
and walk again, and only prompts whose text changed are asked. Because the rings
are part of the prompt, editing a function also asks again about the code that
uses it.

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

## Collecting the Results

`collect.py` works out which reports are about the same problem, and lists each
problem once. Reports belong together when they answer the same kind of question
about the same file or function, and quote the same code. Something mentioned in
passing joins the problem whose code it quotes, but only if it names the same rule
or is just as serious. Otherwise it is a problem of its own.

**Keep different problems apart.** A question about a whole file often brings up
several, and one function can have two. If they are bundled, a minor one can
outvote a serious one, and the check that follows settles only one of them. In
our first run, when several passes reported something about a file, half the time
they quoted different code. That run rated them together, and 133 problems that a
pass had called serious were never checked.

The serious ones come first, and within that the best supported:

- **Agreed:** at least two questions report it, and the quoted code exists.
- **Uncertain:** one question reports it, or a pass couldn't tell or gave no
  usable answer.
- **Dropped:** the quoted code isn't there, or it was only mentioned once in
  passing.

## The Second Tree

The first tree is built to find everything worth a look. The second decides
what is real. `settle.py` plants it and walks it.

**What goes in:** every problem that any pass called serious, including the
dropped ones, and every question that got no clear answer. `--minor` adds the
minor problems. Questions where every pass answered "clean" are finished. The
report says what was not reached.

**Which model:** the biggest you can run locally. It shares no cache with the
first model, which is why this is a new tree and not an extension of the first.

**The prompt**, again from most shared to least shared:

1. the tools, which engines put at the very top
2. the judge's brief: how to check a report, and what counts as proof
3. the reviewers' brief, the rules and the area's specification
4. the code concerned, with both rings, just as the reviewers saw it
5. one problem to settle: the quoted code, and what each reviewer said, with
   their reasoning

**The instructions** are in `judge.md`:

- Treat each report as a claim. Read the code it depends on, wherever it is.
- Check that the callers can actually produce the input it describes.
- Check the specification, comments and tests for intended behaviour.
- For a rule breach, read the rule's exact wording.
- Answer `real`, `not_real` or `unsure`, with a severity, the reason, and the
  line that decides it.

**Tools:** this is where the model gets them. It can search the repository, list
folders and read files at the same commit. The tree supplies the nearby code; the
tools reach the rest. Every request has to carry the same tools, because they sit
above everything else in the prompt.

**Each check is a conversation**, and every look adds to it. Keep it
cached between looks, or every look reads it all again. In one comparison, that
raised cache hits from about 37% to 95%. Some engines do it by themselves. Others
have to be told which requests belong together, which is what `{id}` in
`question_request` is for.

**Consensus:** each problem gets two checks that know nothing of each other. If
they disagree on whether it is real, or on how serious it is, a third decides. If
that doesn't settle it, it is reported as unsettled.

**One fault, listed once.** The same fault is often reported from the function and
again from its callers, and not always with the same rating. When the same lines
decided several verdicts, the report lists them as one problem, under the most
serious rating, and says where else it was reported. Two different rules broken by
the same lines stay two problems. If a check disagreed, the report gives its reason.

**When things go wrong:** a judge that is still looking after 40 rounds, or that
fills its context, is told to decide with what it has. A search that takes too
long is stopped. A check that ends without a verdict is tried again.

## Reviewing Documents

The same method works on long documents. The rules take the place of the coding
standards, sections take the place of functions, and cross-references take the
place of calls. If the whole document fits in one prefix, skip the graph and
ask one question per requirement or section.

## Settings That Worked

Starting points from one Mac Studio in December 2026, with Qwen3.8 Flash Next and
Mistral 5 Nano. Measure your own.

| Setting | Value |
|---|---|
| Step size | One file, split above 10,000 tokens. The first full run used blocks of up to 30,000, which was too big |
| Ring 1, ring 2 limits | 8,000 and 4,000 tokens for one file |
| Requests in flight | 96 to 128 |
| First-tree effort | Low. High found a few more serious issues for about five times the tokens |
| Second-stage effort | Medium. High agreed on every serious finding and took twice as long |
| Thinking | On. With it off, 15% to 41% of verdicts changed when the same questions were asked again, against 3% or fewer with it on |
| Longest answer | 30,000 tokens, only to stop a runaway. Let the model think for as long as it needs. If that is too slow, tune its thinking or choose another model |
| Output format | JSON, not strictly enforced. Strict mode halved the speed |
| Clean answers | One sentence of rationale. No loss of detection was seen |

## Evidence and Limits

**Measured**

- Planted bugs, in code that fits one shared prefix, without a graph: one request
  covering everything found 5 to 9 of 14. In the same test, 34 questions, one per
  request, found 10 to 13. A later test with a better brief asked about all 160
  functions, and found all 14 in every wording.
- Full graph run, in blocks: 453,000 lines, 11,620 functions, 47,250 answers.
  3,544 million prompt tokens sent, 97.7% of them from cache; 171 million
  generated. 65 hours at an average of 732 tokens per second and 243 watts, or
  15.7 kWh.
- Its findings: 3,685, of which 310 were rated serious. Those held 400 separate
  reports. Checking each one confirmed 153 as serious, and a further 23 as real but
  minor.
- Share of serious findings that proved real: agreed 69%, uncertain 40%, dropped
  30%. The dropped group held a third of all the real ones.
- A further 133 problems that a pass had called serious were filed as minor and
  never checked, because each file's problems were rated together. Of 29 others
  like them that were checked, 8 were real and serious.
- Of 57 findings overturned in early trials, 31 turned on code one to five links
  away. Rings 1 and 2 would have shown 17 of those; the rest needed tools.
- The walk, on the same code with real prompts and answers cut short: 1,456
  questions over 36 steps, stopped by hand and carried on. Loads read 479,000
  tokens where 459,000 were new. No question had to read its context again, and
  none was asked twice.

**Worked out, but not yet run**

- The walk at full size. File-sized steps keep 65% of each prompt from the step
  before, against 30% for the blocks, with every slot busy instead of 99 of 128.

**Not yet measured**

- The second tree at full size, or with a judge that is bigger than the reviewer. It
  has settled 30 reports from four files, with Mistral 5 Nano as both. 28 were real.
  Nine of the serious ones were new, and reading the code showed that all nine were
  real.

**Known limits**

- Validators can agree and still be wrong. In one case both misread the
  behaviour of a standard library function. When the fixes for the full run were
  planned, about two dozen groups of confirmed problems were set aside as duplicates
  or misreadings.
- Don't expect `unsure` from the first tree. The model may use it, but in 407 answers
  Mistral 5 Nano never did. It is the second tree that catches a guess.
- Judgments of taste, such as whether duplication is worth fixing, vary from run
  to run.
- The second stage is slow for each finding. Budget time for it separately.
