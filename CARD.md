---
id: GatlingTreePublic
kind: method
status: experimental
version: 0.2
updated: 2026-12-31
summary: Public skill for unattended local-model code and document reviews using cached prompt trees.
scope:
  in:
    - The shareable skill package, runner, tests, and public documentation
  out:
    - Private experiments and library history → project
depends_on: []
source:
  - README.md
  - skills/gatlingtree/README.md
  - skills/gatlingtree/references/method.md
  - skills/gatlingtree/references/output-format.md
---

# GatlingTree Public

## What it is

This public edition provides the GatlingTree review method and its shareable
skill package. It reviews code or documents on local inference hardware by asking
one narrow question per request over trees of shared cached prompts. A second
stage checks serious findings and unanswered questions; minor problems are
optional.

## When to use it, and when not

- Use it for large code or document reviews that can run unattended.
- Do not use it for a quick answer or a small diff; use an ordinary review.
- It requires a local engine with prefix caching, shared cache storage, and
  useful concurrency, plus an indexer for code reviews.

## What's inside

- `README.md`: the public introduction and release status.
- `skills/gatlingtree/`: the skill, runner, review templates, references, and assets.
- `tests/`: the runner's test suite.
- `CONTRIBUTING.md`, `ROADMAP.md`, and `CHANGELOG.md`: public project metadata.

## Status

Experimental public edition. The included test suite passes. Full-size walks
and larger-judge validation remain open; the second stage has only been
checked with the same model as reviewer and judge on a small sample. See
`skills/gatlingtree/README.md#validation-status` and
`skills/gatlingtree/references/method.md#evidence-and-limits`.

## Changelog

- 0.2 (2026-12-31): applied runner fixes, added regression tests and a smoke test,
  and completed the Humanizer rewrite and public metadata.
- 0.1 (2026-12-31): created a clean public export without private experiments,
  library history, or personal identifiers.
