# Questions

<!--
Each heading below is one kind of question. Delete the kinds you don't need, and add your own.

    Ask:     each function, or each file
    Files:   only these files, such as *.rs, *.ts        (optional)
    When:    only if the code matches this pattern       (optional)

Then three wordings of the same question. The first is asked with only the code in view, the second with ring 1 added,
and the third with ring 2 as well. {file}, {name} and {start} are filled in: the file, the function, and its first line.

The text before the first kind goes at the end of every question.
-->

Answer this one question about the code or document under review, in the format
the brief describes: one JSON object with `verdict`, `severity`, `rule`,
`location`, `evidence`, `explanation` and `other_issues`. If it is clean, the
explanation is one sentence.

The question kinds below are for code. For a document review, replace them with
one question per requirement or section. Use the section heading and the source
text as the target, and keep the same answer format.

## Correctness

Ask: each function

1. Look at `{name}` in `{file}` (it starts `{start}`). Work out what it does for every input its callers can pass,
   including empty, boundary, missing and error cases. Is that what its name, types, documentation and callers require?
2. Trace `{name}` in `{file}` (it starts `{start}`) through each branch with concrete values. Can any input its callers
   can pass give a wrong result, a wrong or swallowed error, a lost value or a crash? If a step partway through fails,
   what is left half done?
3. `{file}` defines `{name}` (it starts `{start}`). Read its callers first and state what they need from it. Then check
   the body against that, edge cases included. Does it deliver?

## Standards

Ask: each file

1. Check `{file}` against the rules above. Report the most serious rule it breaks that a linter would not catch, by its
   ID.
2. Which of the rules above does `{file}` most clearly break? Skip the ones a tool enforces, and judge the ones that
   need reading.
3. Read `{file}` as the second reviewer. Does it meet every rule above that needs judgment? Report the clearest breach,
   by its ID.

## Efficiency

Ask: each file

1. In `{file}`, find the costliest avoidable work on a path that runs often or on large inputs: repeated queries or
   reads, needless copies in loops, repeated parsing, scans over growing lists, or blocking work where nothing should
   block.
2. Where does `{file}` do the same work more than once, or more work than its result needs? Name the costliest case and
   what it costs as the data grows.
3. Imagine `{file}` handling a hundred times today's data. What would be slowest or use the most memory, and is that
   cost avoidable?

## Duplication

Ask: each file

1. Does `{file}` repeat logic that already exists in the code shown, or carry code that nothing calls? Name the best
   single chance to make it smaller without changing what it does. If nothing is worth the change, it is clean.
2. Which code in `{file}` could be removed or merged with no change in behaviour: duplicated branches, near-identical
   functions, dead code, or wrappers that add nothing? If nothing is worth the change, it is clean.
3. Would someone maintaining `{file}` have to make the same change in two places, or read code that does nothing? If
   not, it is clean.

## Security

Ask: each file
When: (?i)request|query|param|path|url|exec|spawn|process|sql|token|password|secret|cookie|session|login|auth|permission|role|admin|allow|upload|deserial

1. In `{file}`, can an input reach data or an action it should not, build a query, a path or a command, or get around a
   check it should pass?
2. Treat every input to `{file}` as hostile. Is there an injection, an unchecked path, a missing check, or a secret or
   personal detail that could be stored or shown?
3. Review `{file}` for ways around its own protections: input that reaches a database, a file or a process unchecked,
   and checks that a caller could skip.

## Concurrency

Ask: each file
When: (?i)transaction|lock|mutex|async|await|spawn|thread|atomic|channel|queue|open\(|write|rename|commit

1. In `{file}`, can two requests or tasks running at once lose an update, see a half-finished write, deadlock, or leave
   records that disagree?
2. Check the transactions, locks and background work in `{file}`. Is any write of several steps not all-or-nothing, any
   read-then-write open to a race, or any lock held across a wait?
3. If the code in `{file}` runs twice at the same moment for the same record, what can go wrong?
