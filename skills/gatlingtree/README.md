<p align="center">
  <img src="assets/mascot.png" width="720" alt="The GatlingTree mascot: a grinning cartoon tree in goggles, firing a stream of acorns from the top barrel of a rotary blaster">
</p>

# GatlingTree

**Designed specifically for local inference hardware and models to maximize
intelligence and throughput. Review an entire codebase of any size on your own
hardware by asking tens of thousands of specific questions in parallel.**

Start it when you leave the computer, and come back to a list of problems, worst
first, each with the reasoning behind it.

## The Strategy

> **Build the review around what the hardware and the model are good at.**

Models do well with focused context and one clear question. Engines do well with
shared prompts and many requests at once. GatlingTree arranges the work so that
both are true all the time, which lets a smaller local model do work that a much
larger one does badly when it is given everything at once.

![Your code becomes a graph, the first tree asks everything three times, the answers are saved with their reasons, the second tree settles them using tools, and you get a ranked list](assets/overview.png)

## Why It Exists

A thorough review asks a lot of detailed questions over a lot of context: the
code, everything it touches, and the standards it has to meet. But long context
brings **context rot**. The more a model has to hold at once, the more it
misses. So the more you ask of one big review, the less you can rely on it.

### Problem 1: One big review misses things

Every little detail matters in a code review, so every question has to be fully
considered and answered. Give a model all the code and all the questions, and
even the best ones skip some, answer some wrongly, or lose track of the code.
Run it again and you get a different list. You also can't see why something was
flagged, or whether a function was checked at all.

**So:** ask one question per request, with only the context it needs. A small,
focused prompt makes the model more reliable, and every question gets its own
complete answer, saved with the reasoning.

![One overwhelmed robot buried under every file and question, next to eight calm robots with one question each](assets/problem.png)

### Problem 2: The right context is scattered

To check a function, you need to see what it calls, what calls it, and the types
and tests around it. Those are spread across many files, and most of each file
has nothing to do with the question.

**So:** map how the code connects, and load only the pieces that touch the
function.

![Whole files with a few useful lines, next to a graph of only the connected functions](assets/context.png)

### Problem 3: Reading takes over

With a separate prompt for each question, the model reads tens of thousands of
tokens before every answer. That reading is called **prefill**. It needs raw GPU
horsepower more than memory bandwidth, and it runs the machine at full power, so
it costs electricity as well as time.

**So:** arrange the prompts so they share their beginnings. Each piece is read
once, kept in the cache and reused. Our full review had to read only 2.3% of its
prompt text, which saved about 280 hours and 68 kWh.

![Reading every prompt in full would take about 350 hours, most of it reading. GatlingTree took 65 hours, with about 7 of them spent reading](assets/time.png)

### Problem 4: The hardware sits idle

Most engines produce far more tokens per second, and per watt, when they serve
many requests together. On our Mac Studio, 128 requests at once get 16 times as
much done as one, for about 1.5 times the power. A normal review is one long
conversation, so it never gets that benefit.

**So:** ask dozens or hundreds of questions at once against the same cached
context, and never let the machine wait for the next one. Nearly all the time
then goes to **decode**, the model working through its answers.

## How It Works

We'll follow one function, `save_order`, all the way through. The example is
invented to show the steps.

### 1. Map the connections

Every function, type and constant becomes a point in a graph. Here, `save_order`
calls `apply_discount` and `write_row`, uses `Order`, and is called by
`checkout`. Those are one link away, in **ring 1**. The code they connect to is
two links away, in **ring 2**.

![A map of functions joined by lines, with save_order in the middle, ring 1 and ring 2 around it, and the rest of the code greyed out](assets/graph.png)

### 2. Turn the graph into a tree of prompts

An engine can reuse a cached prompt only from its beginning up to the first
difference. So the text that the most questions share goes first, and the
functions in a file share a branch, because they usually share their neighbours
too. `cancel_order` also uses `Order` and `write_row`, so it sits with
`save_order`.

![A tree with the brief and rules at the top, splitting into areas, then groups of functions, then ring 1 and ring 2, with questions hanging below each level](assets/tree.png)

Only one branch has to fit in the model at a time, so the codebase can be far
bigger than the model's context limit.

### 3. Ask one question per message, but send all the messages at once

Every question goes out as its own request. Everything above it in the tree is
already in the cache, so the only new text is the question and how to answer it,
about 425 tokens.

### 4. Ask everything three times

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

### 5. Walk the tree without stopping

Start at the top and work down. Read a piece, send the questions that hang from
it, and read the next piece. At the bottom, step back up to the nearest fork and
take the branch marked *Next* in the picture above.

Everything above the fork is still in the cache, so a step reads only what
changed. A step is usually one file and the code it touches, and about two
thirds of each prompt carries over from the step before.

![Rows drawn to scale: the first step reads everything, each later step reads only the next file and the code it touches, and each question reads about 425 tokens](assets/reuse.png)

**The walk never waits for answers.** While the last questions from one step are
being worked out, the next step is already loading. If you finish each block of
code before starting the next, a few slow answers at the end of every block leave
much of the machine idle:

![Two hours compared: finishing each block first leaves gaps where requests sit idle, while walking keeps all 128 busy](assets/walk.png)

### 6. Settle the results with a second tree

When the whole codebase has been covered, collect everything that any pass called
serious, and every question that got no clear answer. Group it by the code it
concerns, build a second tree, and walk it with **the biggest model you can run
locally**. There are far fewer questions now, so a slower, stronger model is
affordable.

**This is where the model gets tools.** In the first tree it only reads and
answers. Now it sees what each pass said and why, and it can search the
repository and open any file. Here it follows `apply_discount` to a helper three
links away, finds that the discount is capped there, and records "not real" with
the line that proves it. Two independent checks settle each problem and how
serious it is, and a third breaks a tie.

**Findings that every pass agreed on are checked too.** Reviewers who are all
missing the same piece of code make the same mistake. In an early test, all three
passes and all five attempts to disprove it agreed on a serious bug that wasn't
real. The answer was inside a function they could see only the name of.

### Stop and start whenever you like

It doesn't have to run in one go. Review one section of the code at a time, or
stop partway along the walk and carry on tomorrow. Every answer is saved as it
arrives, so picking it up again costs one prefill, under 20 seconds, and then
it's off to the races again.

Come back after changing the code, and only the prompts that changed are asked
again. That includes the code that uses what you changed. After 40 commits to our
own codebase, it was about 9% of the questions.

## What You Get

- **A ranked list.** Every problem is rated by how serious it is, and rated again
  when it's checked, so you start with the worst.
- **Every question answered.** Each one is asked of every function or file it
  applies to and considered on its own, and the record shows it.
- **A trail for every finding.** You can read what each pass thought, and the
  line that settled it.
- **Fewer false alarms to chase.** Fixing a bug that doesn't exist takes far
  longer than checking it properly, so the checking is done before you see it.
- **Codebases of any size**, on a model with an ordinary context limit.
- **Hardware you already own, working while you don't.** Your code never leaves
  your machine.
- **More than bug hunting.** The same tree can carry questions about coding
  standards, efficiency, duplication, security, concurrency or tests. It also
  works on long documents and the rules they have to follow.

### Code review as code

The brief, the rules and the questions are [a small folder of files](review/) you
keep with your code. You can edit, test and improve them like anything else in
the repository, and the saved answers show that each question is really being
asked.

There's also plenty of room for instructions. In the full review, a question of
about 80 tokens came with about 12,700 tokens of guidance and standards. That's
roughly 160 to 1, and the model still had only one question to think about. The
guidance is cached, so it adds almost nothing to the run.

## Results So Far

These come from our first full review, on one Mac Studio with Qwen3.8 Flash Next.

| Measure | First Full Review |
|---|---|
| **Codebase** | 453,000 lines of Rust and TypeScript: 1,162 files, 11,620 functions, about 4.2 million tokens |
| **Covered** | Product code only. Tests and specifications were loaded as context, but not reviewed |
| **Asked** | 15,750 questions, three ways each: 47,250 answers |
| **Reused** | 97.7% of the prompt text. Runs usually land between 98% and 99.5% |
| **Flagged** | 3,685 findings. 310 were rated serious, and held 400 separate reports |
| **Confirmed** | 153 of those 400 as real and serious, after checking each one against the code |

- **A frontier model had already missed these.** Claude Opus 5.5 had been through
  this code more than once, in sessions set aside for review. These are the
  problems that slipped through.
- **What they were:** most of the 153 broke the project's written coding
  standards. The ones that affect how the program behaves became 25 fix tasks.
- **Checking matters.** Of the serious problems the first tree agreed on, 69%
  were real. Of those it had rejected, 30% were real. Its votes help decide what
  to check first, not what is true.
- **It still needs a person at the end.** Two checks can agree and both be wrong.
  When the fixes were planned, about two dozen groups of confirmed problems were set
  aside as duplicates or misreadings.
- **It let some slip.** That run rated each file's problems together, by majority,
  so 133 that a pass had called serious were filed as minor and never checked.
  Of 29 others like them that were checked, 8 were real and serious. The runner
  now rates and checks each problem on its own.

Two smaller tests used a single shared prefix, without the graph:

- **Planted bugs:** with 14 bugs hidden in the code, one request covering
  everything found 5 to 9. A few dozen questions, one per request, found 10 to 13.
  Asking about every function, with a better brief, found all 14 in every wording.
- **Documents:** 40 short pieces, such as slides and lab steps, were each checked
  against one rule from about 60,000 tokens of written standards. It found all 15
  breaches and raised no false alarms on the other 25, in all three repeats.

### Not proven yet

- **The walk.** The first full review loaded the code in 215 large blocks and
  finished each one before starting the next. Only 30% of each prompt carried
  over, and about 100 of the 128 slots were busy at a time. We built the walk
  afterwards, and checked it on the same Mac and the same code: it goes through
  the tree in order, reads each piece once and keeps every slot busy. It hasn't
  been run at full size yet.
- **The second tree with a bigger model.** In that run, the *same* model checked
  its own findings, with a separate conversation for each. We have since run the
  second tree on four files, with Mistral 5 Nano as both reviewer and judge. It
  confirmed nine serious problems that the first review had missed or never
  checked, and reading the code showed that all nine were real.

## Speed and Cost

### Tokens per second

**1,443 tokens per second** in total, with 128 requests sharing one 92,000-token
prompt:

![Total tokens per second for 1 to 256 requests at once: 90 for one, 288 for 4, 388 for 8, 637 for 16, 892 for 32, 1,281 for 64, 1,443 for 128 and 1,382 for 256](assets/streams.png)

Each request runs slower when many share the machine, but the total keeps rising
until about 128. The long prompt is read once, in 20 seconds, and every request
after that uses the same copy.

This is a Mac Studio M5 Ultra running NemoChonk-Nano-95B-A7B, a community finetune
of Mistral 5 Nano, at 8 bits, on [inferd](https://github.com/Incept5-AI/inferd) with custom kernels for
parallel requests.

### What it costs

![The same tokens cost about 4 dollars in electricity at home, 148 to 296 dollars on DeepSeek V4.1 Flash, and about 2,680 dollars on Claude Sonnet 5.5](assets/cost.png)

This prices the full review's tokens, including the checks on every serious
finding. It assumes a cloud cache would be hit as often as the local one was.
Without caching, Sonnet 5.5 would come to about $10,600. The Mac itself isn't
included.

Prices are from December 2026:
[DeepSeek](https://api-docs.deepseek.com/quick_start/pricing),
[Claude](https://platform.claude.com/docs/en/about-claude/pricing), and the
[US average for home electricity](https://www.eia.gov/electricity/monthly/epm_table_grapher.php?t=table_5_06_a),
18.64¢ per kWh.

## What You Need

- **A fairly modern local engine** with:
  - **Good prefix caching.** A new prompt picks up from the longest matching
    beginning already stored.
  - **A shared KV-cache pool.** All requests use one copy of the cached text.
    With separate copies, 128 requests on a 70,000-token prompt would need room
    for 9 million tokens.
  - **Real gains from concurrency.** Total output keeps rising as you add
    requests.
- **A model with thinking left on**, even at low effort. With it off, 15% to 41% of
  verdicts changed when we asked the same questions again. With it on, 3% or fewer
  did. One model can do everything, or you can use a quick one for the first tree
  and a bigger one as the judge.
- **An indexer for your language** that writes SCIP files. There are free ones for
  Rust, TypeScript, JavaScript, Python, Go, Java, C++ and others.
- **Some time, but not all at once.** The Mac above got through about 700
  questions an hour. The full review took 65 hours, spread over seven sittings.

### Why not a cloud provider?

Cloud services cache prompts too, but you don't control what stays cached or
where each request goes, so the prices above are a best case. Cached tokens are
usually discounted, not free, and this review used about 4.2 billion of them.
Your code also has to leave your machine.

### When to use something else

- You want an answer now, or want to discuss the code as you go.
- The change is small enough to fit in one prompt with everything it touches.
- Your engine can't do the three things listed above.

## Using the Skill

1. Copy the `gatlingtree` folder into your agent's skills folder.
2. Tell the agent where your engine is, what to review and what you want to know:

   > Use GatlingTree to review this repository for correctness and security
   > tonight. My engine is at `http://localhost:8000/v1`.

3. The agent sets up the review folder with you, tests the engine, builds the
   tree, and walks a short stretch before you commit to the full run.

You can also run it yourself. The scripts need Python 3.9 or later and nothing
else:

```
python3 scripts/engine.py review               # does this engine suit it?
python3 scripts/graph.py review index.scip     # map the code
python3 scripts/tree.py review                 # build the tree of prompts
python3 scripts/walk.py review --steps 10      # try a short stretch
python3 scripts/walk.py review                 # walk it all; stop and start as you like
python3 scripts/collect.py review              # what was reported, ranked
python3 scripts/settle.py review               # walk the second tree, and write the report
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

The files in `review/` are templates for your own repository, so those come with no
conditions at all ([MIT-0](https://choosealicense.com/licenses/mit-0/)).
