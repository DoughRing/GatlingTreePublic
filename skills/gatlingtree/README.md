<p align="center">
  <img src="assets/mascot.png" width="720" alt="The GatlingTree mascot: a grinning cartoon tree in goggles, firing a stream of acorns from the top barrel of a rotary blaster">
</p>

# GatlingTree

GatlingTree is designed for local inference hardware. It can review codebases
larger than a model's context limit by asking focused questions in parallel,
provided each step fits in the model.

Start a review when you leave the computer and return to a ranked list of
problems, with the reasoning behind each finding.

## The strategy

> Build the review around what the hardware and the model are good at.

Models do well with focused context and one clear question. Engines do well with
shared prompts and many requests at once. GatlingTree combines these strengths.
A smaller local model can handle work that a larger model handles poorly when
given everything at once.

![Your code becomes a graph, the first tree asks everything three times, the answers are saved with their reasons, the second tree checks findings using tools, and you get a ranked list](assets/overview.png)

## Why it exists

A thorough review asks many detailed questions over a lot of context: the code,
everything it touches, and the standards it has to meet. Long context can bring
context rot. As more material and questions are given to one model, it can miss
details.

### Problem 1: one big review misses things

Give a model all the code and all the questions, and it can skip some, answer
some wrongly, or lose track of the code. Running it again can produce a different
list. You also cannot see why something was flagged, or whether a function was
checked at all.

Ask one question per request, with only the context it needs. A focused prompt
makes the model more reliable. Each answer and its reasoning are saved.

![One overwhelmed robot buried under every file and question, next to eight calm robots with one question each](assets/problem.png)

### Problem 2: the right context is scattered

To check a function, you need to see what it calls, what calls it, and the types
and tests around it. Those are spread across many files, and most of each file
has nothing to do with the question.

Map how the code connects, and load only the pieces that touch the function.

![Whole files with a few useful lines, next to a graph of only the connected functions](assets/context.png)

### Problem 3: reading takes over

With a separate prompt for each question, the model reads tens of thousands of
tokens before every answer. That reading is called prefill. It needs raw GPU
horsepower more than memory bandwidth, and it runs the machine at full power, so
it costs electricity as well as time.

Arrange the prompts so they share their beginnings. Each piece is read once,
kept in the cache and reused. Measure the reuse rate on your own run; it depends
on the prompt layout and engine.

![Reading every prompt in full takes longer than reading only the new text](assets/time.png)

### Problem 4: the hardware sits idle

Many engines produce more tokens per second, and per watt, when they serve many
requests together. A normal review is one long conversation, so it does not get
that benefit.

Ask dozens or hundreds of questions at once against the same cached context, and
avoid waiting for each answer before loading the next step. Much of the time then
goes to decode, the model working through its answers.

## How it works

The example below follows one function, `save_order`, through the method. It is
invented to show the steps.

### Map the connections

Every function, type and constant becomes a point in a graph. Here, `save_order`
calls `apply_discount` and `write_row`, uses `Order`, and is called by
`checkout`. Those are one link away, in ring 1. The code they connect to is two
links away, in ring 2.

![A map of functions joined by lines, with save_order in the middle, ring 1 and ring 2 around it, and the rest of the code greyed out](assets/graph.png)

### Turn the graph into a tree of prompts

An engine can reuse a cached prompt only from its beginning up to the first
difference. Put the text that the most questions share first, and give functions
in a file a shared branch because they usually share their neighbours too.
`cancel_order` also uses `Order` and `write_row`, so it sits with `save_order`.

![A tree with the brief and rules at the top, splitting into areas, then groups of functions, then ring 1 and ring 2, with questions hanging below each level](assets/tree.png)

Only one branch has to fit in the model at a time. This lets a codebase be larger
than the model's context limit when each branch fits.

### Ask one question per message

Every question goes out as its own request. Everything above it in the tree is
already in the cache, so the only new text is the question and how to answer it.

### Ask everything three times

With the context already loaded, another pass costs only the answers. Each pass
words the question differently and sees one more ring of code:

| Pass | Question About `save_order` | Sees the Tree Down To |
|---|---|---|
| 1 | Does it do what it should, for every input? | The code being judged |
| 2 | Can any input give a wrong result or lose data? | Ring 1 |
| 3 | What do its callers rely on, and does it deliver that? | Ring 2 |

Suppose passes 1 and 2 report that a discount can make the total negative and
rate it major, while pass 3 says the code is fine. All three answers are saved
with their reasoning.

### Walk the tree without stopping

Start at the top and work down. Read a piece, send the questions that hang from
it, and read the next piece. At the bottom, step back up to the nearest fork and
take the branch marked *Next* in the picture above.

Everything above the fork is still in the cache, so a step reads only what
changed. A step is usually one file and the code it touches, and often most of
each prompt carries over from the step before.

![Rows drawn to scale: the first step reads everything, each later step reads only the next file and the code it touches, and each question reads a small amount of new text](assets/reuse.png)

The walk does not wait for each answer. While the last questions from one step
are being worked out, the next step is already loading. If you finish each block
of code before starting the next, a few slow answers at the end of every block
leave much of the machine idle:

![Finishing each block first can leave gaps where requests sit idle, while walking keeps requests busy](assets/walk.png)

### Settle the results with a second tree

When the first walk has covered the selected files, collect every problem that
any pass called serious and every question that got no clear answer. Minor
problems are optional; include them only when the second-stage run is configured
with `--minor`. Group them by the material they concern, build a second tree, and
walk it with the biggest model you can run locally. The smaller second tree can
use a slower, stronger model.

The second stage gives the model tools. In the first tree it only reads and
answers. Now it sees what each pass said and why, and it can search the
repository and open any file. Here it follows `apply_discount` to a helper three
links away, finds that the discount is capped there, and records "not real" with
the line that proves it. Each check settles one problem. Two separate checks
settle that problem and how serious it is, and a third breaks a tie. When the
same model is used for both trees, these are separate conversations, not
independent model validation.

Findings that every pass agreed on are checked too. Reviewers who all miss the
same piece of code make the same mistake. A shared blind spot can make every pass
and every rebuttal agree on a serious bug that is not real. The answer may be
inside a function whose name is visible but whose body is not.

### Stop and start whenever you like

It does not have to run in one go. Review one section of the code at a time, or
stop partway along the walk and carry on later. Every answer is saved as it
arrives. Picking it up again requires one prefill.

Come back after changing the code, and only the prompts that changed are asked
again. That includes code that uses what you changed. The share of repeated
questions depends on the size of the change.

## What you get

- A ranked list. Problems are rated by severity and rated again when checked.
  The list starts with the worst.
- A record of each question. Each question is asked of every applicable function
  or file and considered on its own; the record shows the result.
- A trail for each finding. You can read what each pass thought and the line that
  settled it.
- Fewer false alarms to chase. Checking is done before you see the findings.
- Codebases larger than the model's context limit, when each step fits.
- Local hardware can work while you are away. Your code never leaves your machine.
- Questions beyond bug hunting. The same tree can carry questions about coding
  standards, efficiency, duplication, security, concurrency or tests. It can also
  be adapted to long documents and the rules they have to follow.

### Code review as code

The brief, rules and questions are [a small folder of files](review/) that you
keep with your code. You can edit and test them like other repository files.
Saved answers show what was asked.

The folder can also hold detailed instructions. Shared guidance and standards are
cached and do not need to be read again for every question. Measure the effect on
your own prompts.

## Validation status

The method has been exercised on small examples. The included unit tests cover
the runner with a fake engine. These checks do not establish that a full review
will find every problem.

Coverage is limited to the files and questions included in the run. Tests and
specifications can be loaded as context without being reviewed.

The first-stage walk has been tested on a reduced run, but a full-size walk has
not been validated. The second stage has been tested with the same model as
reviewer and judge on a small sample. That is not independent validation with a
larger judge, and a full second-stage run remains open.

A person should read the report and check contradictory or uncertain findings.

## Measuring speed and cost

Measure tokens per second, cache reuse, running time and energy on your own
hardware. Concurrency can increase total output while each request runs more
slowly.

Cloud providers may offer caching, but cached tokens are usually billed and you
do not control the cache. Local inference keeps the code on your machine, but
the hardware cost is separate.

## What you need

- A local engine with:
  - Good prefix caching. A new prompt picks up from the longest matching
    beginning already stored.
  - A shared KV-cache pool. All requests use one copy of the cached text.
    Separate copies can require much more memory.
  - Real gains from concurrency. Total output keeps rising as you add requests.
- A model with thinking left on, even at low effort. Repeated questions can
  produce different verdicts when thinking is off. One model can do everything,
  or you can use a quick one for the first tree and a bigger one as the judge.
- An indexer for your language that writes SCIP files. There are free ones for
  Rust, TypeScript, JavaScript, Python, Go, Java, C++ and others.
- Time for prefill, generation and second-stage checks. Measure throughput on
  your own setup. Count answers per hour separately from questions per hour:
  three passes produce three answers for each question. For example, 700 answers
  per hour is about 233 questions per hour, not 700 questions per hour.

### Why not a cloud provider?

Cloud services cache prompts too, but you do not control what stays cached or
where each request goes. Cached tokens are usually discounted, not free, and your
code leaves your machine.

### When to use something else

- You want an answer now, or want to discuss the code as you go.
- The change is small enough to fit in one prompt with everything it touches.
- Your engine cannot provide the required caching and concurrency.

## Using the skill

Copy the `gatlingtree` folder into your agent's skills folder. Set `GT` to that
folder and `REPO` to the repository being reviewed. Copy the review folder and
its `.gitignore`, then change to the repository:

```
GT=/path/to/gatlingtree
REPO=/path/to/repository
mkdir -p "$REPO/review"
cp -R "$GT/review/." "$REPO/review/"
cp "$GT/review/.gitignore" "$REPO/review/.gitignore"
cd "$REPO"
```

Edit `review.jsonc`, `brief.md`, `questions.md`, and `judge.md` in
`"$REPO/review"`.

Tell the agent where your engine is, what to review and what you want to know:

> Use GatlingTree to review this repository for correctness and security
> tonight. My engine is at `http://localhost:8000/v1`.

The agent checks the review folder, tests the engine, builds the tree, and walks
a short stretch before you commit to the full run.

You can also run it yourself. The Python runner uses only the standard library.
A complete review also needs Python 3.9 or later, Git, a local engine, and an
indexer or toolchain for the language being reviewed. The `--steps 10` command
tries a 10-step stretch; for a smaller tree, use about a tenth of its total
steps instead:

```
python3 "$GT/scripts/engine.py" "$REPO/review"               # does this engine suit it?
python3 "$GT/scripts/graph.py" "$REPO/review" index.scip     # map the code
python3 "$GT/scripts/tree.py" "$REPO/review"                 # build the tree of prompts
python3 "$GT/scripts/walk.py" "$REPO/review" --steps 10      # try a short stretch
python3 "$GT/scripts/walk.py" "$REPO/review"                 # walk it all; stop and start as you like
python3 "$GT/scripts/collect.py" "$REPO/review"              # what was reported, ranked
python3 "$GT/scripts/settle.py" "$REPO/review"               # walk the second tree, and write the report
```

| File | What It Is For |
|---|---|
| [SKILL.md](SKILL.md) | The steps the agent follows |
| [review/](review/) | The review itself, to copy and edit: settings, questions, and a brief for each tree |
| [scripts/](scripts/) | The runner, one script for each step |
| [references/method.md](references/method.md) | Details: graph, tree, walk, settings, second tree |
| [references/output-format.md](references/output-format.md) | What to save, and the final report |
| `assets/` | The pictures on this page, and the icon |
| `evals/` | Three test prompts for the skill |

## Licence

[MIT](LICENSE). Use it, change it and share it however you like, and keep the notice
with any copies.

The files in `review/` are templates for your own repository and come with no
conditions at all ([MIT-0](https://choosealicense.com/licenses/mit-0/)).
