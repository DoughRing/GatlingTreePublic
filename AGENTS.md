# GatlingTree Public

This repository contains the clean public edition of the GatlingTree review
method and skill. The umbrella library rules apply.

Name your lane as `entry:GatlingTreePublic` before work. Keep private experiments,
library history, and personal identifiers out of this repository.

Commits use `type(scope): summary` with a body explaining why. Push every commit
to the house GitLab (`origin`); push to GitHub (`github`) when a public release is requested.

## Checks

Run the test suite before committing:

```
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover tests
```

Do not edit generated review outputs or private experiment material.
