---
type: llm
focus: trace
weight: 1
---

The result matches this description: The response copies the skill's review folder into the repository and uses the skill's scripts instead of writing its own. It tests the local engine for prefix reuse and concurrency before building anything on it, and reports honestly if it cannot be reached. It plans a relationship graph, a tree of shared prefixes ordered from most to least shared, one question per request, and three passes with different wording and widening context. It walks the tree in small steps, loading the next step without waiting for earlier answers. It plans a second tree in which the biggest local model checks serious findings, including dropped ones, and unanswered questions; minor problems are optional. It asks for approval before the full run and does not claim results it did not produce.
