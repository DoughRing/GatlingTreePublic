# Contributing

Thank you for helping improve GatlingTree.

## Bug reports

Open an issue with the steps to reproduce the problem, the expected result, and
the actual result. Include the relevant command, configuration, and error output.

## Feature requests

Open an issue describing the problem the feature would solve and any constraints
you know about.

## Pull requests

Keep changes focused. Run the quick smoke test before submitting a pull request:

```
./smoke.sh
```

Run the full integration suite for changes to the runner:

```
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover tests
```

Add or update tests when behaviour changes. Public prose should be clear,
direct, and free of personal identifiers.

## Licence

Contributions are distributed under the MIT licence. The review templates are
provided under MIT-0; see `skills/gatlingtree/review/LICENSE`.
