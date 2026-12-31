---
id: GatlingTreePublic
kind: method
status: experimental
version: 0.1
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

A clean public edition of the GatlingTree review method and its shareable skill
package. It reviews code or documents on local inference hardware by asking one
narrow question per request over trees of shared cached prompts, then checking
serious findings and unanswered questions in a second stage.

## When to use it, and when not

- Use it for whole-codebase or whole-document reviews that can run unattended.
- Do not use it for a quick answer or a small diff; use an ordinary review.
- It requires a local engine with prefix caching, shared cache storage, and
  useful concurrency, plus an indexer for code reviews.

## What's inside

- `README.md`: the public introduction and release status.
- `skills/gatlingtree/`: the skill, runner, review templates, references, and assets.
- `tests/`: the runner's test suite.
- `CONTRIBUTING.md`, `ROADMAP.md`, and `CHANGELOG.md`: public project metadata.

## Status

Experimental public edition. The runner has passed its test suite; full-size
walks and larger-judge validation remain open.

## Changelog

- 0.1 (2026-12-31): created as a clean public export without private experiments,
  library history, or personal identifiers.
