# Security

The tool sends requests to an endpoint you name and writes the answers to disk. What matters most:

- The API key is read from an environment variable and is not written to reports, transcripts or logs. A
  password inside `--base-url` is left out of everything the tool writes since version 0.4.0
  ([CHANGELOG.md](CHANGELOG.md)).
- `report.md` and `run.json` hold the verdicts, and their details quote short pieces of the answers.
  Transcripts written with `--record` hold the full answers. No file holds the requests, but the fixtures
  that make them are in the repository. Treat these files like the conversation itself.
- `tools/release.py` downloads official llama.cpp and Ollama builds and runs them. It checks each archive
  against the SHA-256 digest GitHub publishes for it, which catches a corrupted download, not a
  compromised release.

To report a vulnerability, use "Report a vulnerability" on the repository's Security tab if GitHub shows
it. If it does not, open an issue that says only that you have a security report, and no details; you
will get a private way to send them.

Only the newest version gets fixes.
