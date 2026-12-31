# GatlingTree Public

GatlingTree reviews a whole codebase on your own computer. It asks one question
per request, reuses cached prompts, and checks the results with a second model.

## Quick start

Read [the introduction](skills/gatlingtree/README.md#using-the-skill) for setup,
prerequisites, and a first run.

## What you get

- A ranked list of problems with evidence for each finding.
- A saved record of every question and answer.
- Support for code and document reviews on local inference hardware.
- A second-stage check for serious findings and unanswered questions.

## Requirements

The Python runner uses only the standard library. A complete review also needs
Git, a local engine with prefix caching and concurrency support, and an indexer
for the language being reviewed.

## Status

Experimental. The test suite passes, but full-size walks and larger-judge
validation remain open. See [the roadmap](ROADMAP.md) for next steps.

## Contribute

See [CONTRIBUTING.md](CONTRIBUTING.md) for bug reports, feature requests, and
pull requests.

## Licence

MIT. See [LICENSE](LICENSE) and [NOTICE.md](NOTICE.md).
