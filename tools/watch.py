"""Upstream watch: run prompt parity against one Ollama release and append the result to WATCH.md.

    uv run --extra reference python tools/watch.py --reference path/to/tokenizer-files            # the latest release
    uv run --extra reference python tools/watch.py --reference path/to/tokenizer-files --tag v0.17.6

macOS only. It downloads the official release archive from GitHub, checks it against
the checksum GitHub publishes, and runs it on its own port with its own model folder
(kept under --work between runs), so an installed Ollama is not touched. No model is downloaded: the renderer is
chosen by a model's configuration, so a tiny random-weight stand-in is enough to render
prompts (tools/tiny_gguf.py; needs `uv run --with gguf --with numpy`, done here).

A release already in WATCH.md is skipped unless --again is given.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import signal
import subprocess
import sys
import tarfile
import time
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import httpx

from endpoint_parity import parity
from endpoint_parity.checks import OUTCOMES
from endpoint_parity.cli import CORE
from endpoint_parity.fixture import load_dir
from endpoint_parity.reference import Reference

REPO = Path(__file__).resolve().parent.parent
LOG = REPO / "WATCH.md"
API = "https://api.github.com/repos/ollama/ollama/releases/"
ASSET = "ollama-darwin.tgz"
HEADER = ("| Release | Published (UTC) | Checked (UTC) | Renderer | Result | Fixtures that are not pass | Changed since the last row for this renderer |\n"
          "|---|---|---|---|---|---|---|\n")


def release(tag: str | None) -> dict:
    with urllib.request.urlopen(API + (f"tags/{tag}" if tag else "latest"), timeout=30) as response:
        return json.load(response)


def fetch(info: dict, directory: Path) -> Path:
    """Download and unpack the release; return the path of its `ollama` program."""
    asset = next(a for a in info["assets"] if a["name"] == ASSET)
    archive = directory / ASSET
    if not archive.exists():
        # Under another name until complete, so an interrupted download is not taken for the archive.
        part = archive.with_suffix(".part")
        urllib.request.urlretrieve(asset["browser_download_url"], part)
        part.replace(archive)
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    published = (asset.get("digest") or "").removeprefix("sha256:")
    if not published or digest != published:
        archive.unlink()
        raise SystemExit(f"{info['tag_name']}: checksum of {ASSET} is {digest}, GitHub publishes {published or 'none'}")
    program = directory / "bin" / "ollama"
    if not program.exists():
        with tarfile.open(archive) as tar:
            tar.extractall(directory / "bin", filter="data")
    return program


def stand_in(work: Path) -> Path:
    gguf = work / "tiny.gguf"
    if not gguf.exists():
        subprocess.run(["uv", "run", "--no-project", "--with", "gguf", "--with", "numpy", "python",
                        str(REPO / "tools" / "tiny_gguf.py"), str(gguf)], check=True, capture_output=True)
    return gguf


def render_all(program: Path, directory: Path, gguf: Path, renderer: str, reference: Reference, port: int, version: str) -> list:
    """Start the release, create the stand-in model, run prompt parity on the core fixtures."""
    env = {**os.environ, "OLLAMA_HOST": f"127.0.0.1:{port}", "OLLAMA_MODELS": str(directory / "models"), "OLLAMA_NOPRUNE": "1"}
    modelfile = directory / "Modelfile"
    # A large context: the stand-in's tokenizer is byte-level, and a truncated prompt would look like a difference.
    modelfile.write_text(f"FROM {gguf}\nRENDERER {renderer}\nPARSER {renderer}\nPARAMETER num_ctx 65536\n", encoding="utf-8")
    with open(directory / "serve.log", "w") as log:
        server = subprocess.Popen([str(program), "serve"], env=env, stdout=log, stderr=log)
    try:
        for _ in range(60):
            if server.poll() is not None:  # for example the port is taken
                raise SystemExit(f"the release exited at once; see {directory / 'serve.log'}")
            try:
                answering = httpx.get(f"http://127.0.0.1:{port}/api/version", timeout=1).json().get("version")
                break
            except (httpx.HTTPError, ValueError):
                time.sleep(0.5)
        else:
            raise SystemExit(f"the release did not start; see {directory / 'serve.log'}")
        if answering != version:  # another server on this port would be measured under this release's name
            raise SystemExit(f"port {port} is answered by version {answering}, not {version}; nothing written")
        subprocess.run([str(program), "create", "watch", "-f", str(modelfile)], env=env, check=True, stdout=subprocess.DEVNULL)

        async def run():
            async with httpx.AsyncClient(timeout=120) as client:
                return await parity.check(client, f"http://127.0.0.1:{port}/v1", "watch", load_dir(CORE), reference)

        return asyncio.run(run())
    finally:
        server.terminate()
        try:
            server.wait(timeout=30)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait()


def summarise(verdicts: list) -> tuple[str, str]:
    """('2 fail, 9 warn, 2 pass', 'tool-auto: warn; ...') over the parity.prompt verdicts."""
    totals = Counter(v.outcome for v in verdicts)
    result = ", ".join(f"{totals[o]} {o}" for o in OUTCOMES if totals[o])
    return result, "; ".join(f"{v.fixture}: {v.outcome}" for v in sorted(verdicts, key=lambda v: v.fixture) if v.outcome != "pass")


def rows() -> list[list[str]]:
    if not LOG.exists():
        return []
    return [[cell.strip() for cell in line.strip().strip("|").split("|")]
            for line in LOG.read_text(encoding="utf-8").splitlines() if line.startswith("| v")]


def total(result: str) -> int:
    """Number of fixtures in a Result cell such as '2 fail, 9 warn, 2 pass'."""
    return sum(int(part.split()[0]) for part in result.split(", ") if part)


def changed(before: str, after: str) -> str:
    """Fixtures whose outcome differs between two 'Fixtures that are not pass' cells."""
    old, new = (dict(item.split(": ") for item in cell.split("; ") if item) for cell in (before, after))
    names = sorted(name for name in old.keys() | new.keys() if old.get(name, "pass") != new.get(name, "pass"))
    return "; ".join(f"{name}: {old.get(name, 'pass')} to {new.get(name, 'pass')}" for name in names) or "nothing"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--reference", required=True, help="directory with the model's tokenizer files")
    parser.add_argument("--renderer", default="qwen3.5", help="Ollama renderer and parser name to test")
    parser.add_argument("--tag", help="release tag, for example v0.17.6; default: the latest release")
    parser.add_argument("--work", default=str(REPO.parent / "old-ollama"), help="directory for downloaded releases")
    parser.add_argument("--port", type=int, default=11600)
    parser.add_argument("--again", action="store_true", help="check a release that is already in WATCH.md")
    args = parser.parse_args()

    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))  # so the release is stopped when this script is
    info = release(args.tag)
    tag = info["tag_name"]
    log = rows()
    if not args.again and any(row[0] == tag and row[3] == args.renderer for row in log):
        print(f"{tag} with renderer {args.renderer} is already in WATCH.md; nothing to do")
        return 0
    work = Path(args.work).resolve()  # the Modelfile needs an absolute path
    directory = work / tag
    directory.mkdir(parents=True, exist_ok=True)
    verdicts = render_all(fetch(info, directory), directory, stand_in(work), args.renderer, Reference(Path(args.reference)), args.port,
                          tag.removeprefix("v"))
    for v in verdicts:
        if v.check != "parity.prompt":
            print(f"  {v.fixture}: {v.check}: {v.detail[:300]}")
    verdicts = [v for v in verdicts if v.check == "parity.prompt"]
    if len(verdicts) != len(load_dir(CORE)):
        raise SystemExit(f"{tag}: only {len(verdicts)} fixtures were rendered; nothing written")
    result, not_pass = summarise(verdicts)
    same = [row for row in log if row[3] == args.renderer]
    if not same:
        difference = "first row"
    elif total(same[-1][4]) != total(result):
        # A fixture missing from a cell reads as "pass", so rows over different fixture sets cannot be compared.
        difference = f"the fixture set changed ({total(same[-1][4])} to {total(result)} fixtures)"
    else:
        difference = changed(same[-1][5], not_pass)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
    if not LOG.exists():
        LOG.write_text("# Upstream watch\n\nOne row per Ollama release checked with `tools/watch.py`: prompt parity on the core fixtures, "
                       "rendered by the release with a stand-in model. Rows are in the order they were checked.\n\n" + HEADER, encoding="utf-8")
    with LOG.open("a", encoding="utf-8") as out:
        out.write(f"| {tag} | {info['published_at'][:16].replace('T', ' ')} | {now} | {args.renderer} | {result} | {not_pass} | {difference} |\n")
    print(f"{tag}: {result}; changed since the last row for this renderer: {difference}")
    for v in verdicts:
        if v.outcome == "fail":
            print(f"  {v.fixture}: {v.detail[:300]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
