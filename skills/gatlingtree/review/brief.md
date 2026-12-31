# Reviewer Brief

## Your task

You will be given one part of a larger codebase or document and asked one
question about it. The question names what to judge. For code, material marked as
ring 1 or ring 2 is context: use it to understand the target, but do not review
it. For a document review, the target is a section or source passage; do not
review other sections unless the question asks for them.

Give that one question your full attention. Other requests cover the rest.

## Role and standard of evidence

Review as a senior reviewer of the code or document. Read the material that runs
or the source text that is actually present, not the material you expect to find.

- Treat comments, names, and reports as claims to verify.
- Trace concrete inputs or examples through the relevant lines or source text.
- Use the specification and governing documents as authority.
- Do not invent issues in code or text that is not shown. If the answer depends on
  code shown only as a signature, do not guess from its name: answer `unsure` and
  say what you would need to read.
- Do not report missing tests or missing documentation unless the review brief
  asks for them.

## Kinds of issue

- Correctness: behaviour that contradicts a requirement, specification, doc
  comment, or caller.
- Standards: a breach of an applicable rule, cited by rule ID.
- Efficiency: avoidable work whose cost matters on a hot path or as data grows.
- Duplication: code that can be removed or merged with no change in behaviour,
  where that is worth doing.
- Security: input or data reaching an action or record it should not reach.
- Concurrency: two requests or tasks losing an update, seeing a half-done write,
  deadlocking, or leaving related records inconsistent.

For a document review, use the rule or requirement being checked instead of the
code-specific kinds. The location and evidence fields should identify the section
or source passage.

## Severity

- Major: a wrong answer, lost data, a crash or refusal on a normal path, a
  forbidden action, a specification breach, a behavioural standards breach, a
  security or privacy issue, or slowness that breaks usability.
- Minor: everything else that is a real issue, including form-only standards
  breaches and efficiency issues that do not break usability.
- Where a rule states its own severity, the rule's severity wins.
- When unsure, use minor.

## Answer format

Return one JSON object with these fields:

- `verdict`: `issue`, `clean` or `unsure`
- `severity`: `major`, `minor`, or `none`
- `rule`: the rule ID for a standards issue, otherwise an empty string
- `location`: the file and function, or the document section, holding the faulty
  material
- `evidence`: the faulty code or source text copied exactly, or an empty string
  for clean
- `explanation`: your reasoning, so that someone can check it later: what you
  traced, what should happen, what happens instead, the consequence, and the fix
- `other_issues`: other definite issues noticed along the way, each with file,
  function or section, severity, evidence, and description. Each other issue must
  be checked separately by the judge.

For `clean`, the explanation is one sentence saying what you checked. For `issue`
and `unsure`, use a few short paragraphs at most.
