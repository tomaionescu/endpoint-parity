# Contributing

This project is maintained at about 2 hours a week, so small, checkable contributions are the ones that get
merged.

## The most useful report: a wrong verdict

If the tool says `fail` where the server is right, or `pass` where it is wrong, open an issue with

- the command you ran and the tool's version (`parity --version`),
- the server and its exact version or build, and the model file or tag,
- the `report.md` and `run.json` of the run (they hold the verdicts, with short quotes from the answers),
- for a wrong verdict, the answer itself: run the fixture again with `--only FIXTURE --record DIR` and attach
  `DIR/FIXTURE.json`, which holds the full answer as the server sent it (written only when both answers
  were HTTP 200 and the non-streamed one is JSON).

The API key is never written, but read these files for anything private before you attach them.

Each confirmed wrong verdict gets a row in [INCIDENTS.md](INCIDENTS.md) and a test.

## A new fixture

A fixture is one YAML file: examples are in `src/endpoint_parity/fixtures`, and
`src/endpoint_parity/fixture.py` lists the keys it may have.
Keep it synthetic: no real names, addresses or keys. Say in `description` what a server can get wrong on
it. A fixture that only compares prompts has `modes: []` and goes into `fixtures/prompt`.

## A code change

```bash
uv sync --extra reference --extra mistral --extra harmony
uv run --extra reference --extra mistral --extra harmony pytest -q
uvx ruff@0.17.6 check --isolated --select E9,F src tools tests
```

- A change in behaviour needs a test that fails without it.
- Numbers in the documents come from a run: say which command produced a number you add or change.
- A check must have a source for its rule (a specification, or a client library that breaks), as in
  [docs/stream-rules.md](docs/stream-rules.md).

## What will not be merged

Results from endpoints you do not own or are not allowed to test, and anything that needs an account or a
paid service to run the tests.
