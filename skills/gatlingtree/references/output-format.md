# What gets saved, and how to report it

The saved answers are the audit trail. The report is the short version a person
reads, and everything in it leads back to the answers behind it.

## Every answer is saved

`walk.py` writes one line of JSON to `answers.jsonl` for each answer, as it
arrives. `settle.py` does the same in `verdicts.jsonl` for each check:

| Field | Holds |
|---|---|
| `key` | A fingerprint of the exact prompt, question, model and settings |
| `file`, `about`, `kind` | What was asked about, and the kind of question |
| `pass` or `check` | Which of the three passes, or which check, it was |
| `step` | The piece of the tree it was asked at |
| `ask` | The exact wording |
| `answer` | The full answer, with its reasoning and the quoted code |
| `looks` | For a check, everything the judge looked up |
| `model`, `at`, `secs` | What answered, when, and how long it took |
| `prompt`, `cached`, `made` | Tokens sent, reused and written |

Both also record every load, every failed attempt, and when each sitting started
and stopped, so the totals cover the whole run.

Keep both files. With the commit and the review folder, they are enough to
rebuild any prompt and see what the model saw.

## What the scripts report

The second tree checks serious findings and unanswered questions. Minor problems
are included only with `--minor`.

- `findings.md` is what the first tree reported, ranked. Nothing in it has
  been checked. `findings.json` has every report behind each problem.
- `report.md` is what the second tree found: real and serious, real but minor,
  unsettled, and rejected, then what wasn't covered. Each problem has a number,
  where it is, how the checks voted, the reason, and the code or source text that
  decided it. If a check disagreed, its reason is there too, because it is the best
  argument against the finding. A fault that was reported several times is listed
  once, under its most serious rating, with the others below it. `verdicts.json`
  has every report and every check in full.

Both are written again each time, so put your own words in a separate file.

## The summary for the user

Read all of `report.md` first. Then write something short:

```markdown
# Review of [Project] at [Commit]

[Two or three sentences: what matters most, and what to do first.]

| Real and Serious | Real but Minor | Not Real | Unsettled |
|---:|---:|---:|---:|
| | | | |

## Fix First

1. **[What goes wrong, in plain words.]** [When it happens, and what it costs.]
   [file:line] (report 3, 7)

## Patterns

[Problems that share a cause, or the same problem in several places, as one
entry that lists every place.]

## Coverage

- Reviewed: [areas, number of files and questions]
- Not reviewed, or not finished:
- Models and effort for each tree:
- Prompt text reused, running time:
```

Use the numbers from the report, so each line can be traced. Take the figures
from the last lines `walk.py` and `settle.py` print, and never round up what was
covered.
