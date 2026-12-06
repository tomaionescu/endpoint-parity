"""Official release builds of llama.cpp and Ollama as the server command of `parity bisect`.

    python tools/release.py list ggml-org/llama.cpp b12774 b13024 --asset 'llama-{tag}-bin-macos-arm64.tar.gz' > releases.txt
    python tools/release.py llamacpp TAG --cache DIR -- -m MODEL.gguf --port 8081 --jinja
    python tools/release.py ollama TAG --cache DIR --port 11500 --model NAME --modelfile Modelfile

`list` prints the releases from the first tag to the second that have the asset, lowest version first, without
release candidates (GitHub's pre-release flag is not used: llama.cpp sets it on every build). `llamacpp` and `ollama` download the release's archive from GitHub once into DIR/TAG, refuse it
unless its SHA-256 is the one GitHub's API publishes for the asset, unpack it, and become the server. `ollama`
gives the server a model folder and a home folder of its own (DIR/TAG/models, DIR/TAG/home) and, before serving,
creates the model NAME there from the Modelfile; nothing of an installed Ollama is read or changed. The download
counts against the time `parity bisect` gives a server to start: on a slow line, fill the cache first with
--fetch-only. GITHUB_TOKEN, if set, is sent to api.github.com
only (without it GitHub allows 60 API calls an hour).

shortcut: the asset names are those of macOS on Apple silicon by default; pass --asset for another platform."""

import argparse
import hashlib
import os
import re
import signal
import socket
import subprocess
import sys
import tarfile
import time
from pathlib import Path

import httpx

API = "https://api.github.com/repos/"
ASSETS = {"llamacpp": ("ggml-org/llama.cpp", "llama-{tag}-bin-macos-arm64.tar.gz"), "ollama": ("ollama/ollama", "ollama-darwin.tgz")}


def api(path: str, **params) -> httpx.Response:
    token = os.environ.get("GITHUB_TOKEN")
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return httpx.get(API + path, params=params, headers=headers, timeout=60, follow_redirects=True).raise_for_status()


def listed(repo: str, first: str, last: str, asset: str) -> list[str]:
    tags, page = [], 1
    while True:
        try:
            releases = api(f"{repo}/releases", per_page=100, page=page).json()
        except httpx.HTTPStatusError as err:
            if err.response.status_code != 422:  # GitHub lists the newest 1000 releases and answers 422 past them
                raise
            releases = []
        tags += [r["tag_name"] for r in releases if not r["draft"] and "-rc" not in r["tag_name"]
                 and any(a["name"] == asset.replace("{tag}", r["tag_name"]) for a in r["assets"])]
        if not releases or any(r["tag_name"] == first for r in releases):
            break
        page += 1
    # By the numbers in the tag, not by date: a patch of an older line (0.23.4) can come out after a newer line began (0.30.0).
    names = sorted(tags, key=lambda tag: [int(part) for part in re.findall(r"\d+", tag)])
    if first not in names or last not in names or names.index(first) >= names.index(last):
        raise SystemExit(f"error: {first} and {last} must both be releases with the asset, {first} the older one")
    return names[names.index(first):names.index(last) + 1]


def fetch(repo: str, tag: str, asset: str, cache: Path) -> Path:
    """DIR/TAG with the release unpacked in it. The archive is checked against GitHub's digest before it is opened."""
    home = cache / tag
    name = asset.replace("{tag}", tag)
    marker = home / ".unpacked"
    if marker.exists():
        if marker.read_text().split()[0] != name:
            raise SystemExit(f"error: {home} holds another asset of {tag}; use another --cache for {name}")
        return home
    found = [a for a in api(f"{repo}/releases/tags/{tag}").json()["assets"] if a["name"] == name]
    if not found:
        raise SystemExit(f"error: release {tag} of {repo} has no asset {name}")
    expected = found[0].get("digest") or ""
    if not expected.startswith("sha256:"):
        raise SystemExit(f"error: GitHub publishes no SHA-256 for {name} of {tag}; not downloaded")
    home.mkdir(parents=True, exist_ok=True)
    archive, sha = home / name, hashlib.sha256()
    with httpx.stream("GET", found[0]["browser_download_url"], timeout=120, follow_redirects=True) as response, open(archive, "wb") as file:
        response.raise_for_status()
        for chunk in response.iter_bytes():
            sha.update(chunk)
            file.write(chunk)
    if "sha256:" + sha.hexdigest() != expected:
        archive.unlink()
        raise SystemExit(f"error: {name} of {tag} has SHA-256 {sha.hexdigest()}, GitHub says {expected}; deleted")
    try:
        with tarfile.open(archive) as tar:
            if hasattr(tarfile, "data_filter"):
                tar.extractall(home / "files", filter="data")  # refuses paths that leave the folder
            else:  # Python before 3.10.12 / 3.11.4 has no filter
                root = (home / "files").resolve()
                for member in tar.getmembers():
                    # shortcut: no links at all here, a chain of links can leave the folder; a newer Python unpacks them
                    if not (member.isfile() or member.isdir()) or not (root / member.name).resolve().is_relative_to(root):
                        raise tarfile.TarError(f"{member.name} is a link, a device or a path outside the folder; "
                                               "Python 3.10.12, 3.11.4 or newer can unpack links safely")
                tar.extractall(home / "files")
    except tarfile.TarError as err:
        raise SystemExit(f"error: {name} of {tag} was not unpacked: {err}") from None
    archive.unlink()
    marker.write_text(f"{name} {expected}\n")
    return home


def binary(home: Path, name: str) -> Path:
    found = sorted(path for path in (home / "files").rglob(name) if path.is_file() and os.access(path, os.X_OK))
    if not found:
        raise SystemExit(f"error: no executable {name} in {home / 'files'}")
    return found[0]


def ollama(home: Path, port: int, model: str, modelfile: Path) -> None:
    exe = str(binary(home, "ollama"))
    # A home of its own: `ollama serve` reads, or creates, a key under $HOME/.ollama.
    (home / "home").mkdir(exist_ok=True)
    env = {**os.environ, "OLLAMA_MODELS": str(home / "models"), "HOME": str(home / "home")}
    created = home / "models" / ".created"
    stamp = f"{model} {hashlib.sha256(modelfile.read_bytes()).hexdigest()}\n"
    if created.exists() and created.read_text() != stamp:
        raise SystemExit(f"error: {home} holds a model made from another Modelfile or under another name; use another --cache")
    if not created.exists():
        # Created on a port of its own first: on the real port the server would answer before its model exists.
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            setup = f"127.0.0.1:{s.getsockname()[1]}"
        setup_env = {**env, "OLLAMA_HOST": setup}
        server = subprocess.Popen([exe, "serve"], env=setup_env)
        try:
            deadline = time.monotonic() + 60
            while True:
                try:
                    if httpx.get(f"http://{setup}/api/version", timeout=2).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                if server.poll() is not None or time.monotonic() > deadline:
                    raise SystemExit("error: this Ollama release did not start")
                time.sleep(0.2)
            subprocess.run([exe, "create", model, "-f", str(modelfile)], env=setup_env, check=True)
        finally:
            server.terminate()
            try:
                server.wait(30)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()
        created.write_text(stamp)
    os.execve(exe, [exe, "serve"], {**env, "OLLAMA_HOST": f"127.0.0.1:{port}"})


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    ls = sub.add_parser("list")
    ls.add_argument("repo")
    ls.add_argument("first")
    ls.add_argument("last")
    ls.add_argument("--asset", required=True, help="asset a release must have; {tag} is replaced by the tag")
    for kind in ("llamacpp", "ollama"):
        p = sub.add_parser(kind)
        p.add_argument("tag")
        p.add_argument("--cache", required=True, type=Path, help="directory for the unpacked releases")
        p.add_argument("--asset", default=ASSETS[kind][1])
        if kind == "ollama":
            p.add_argument("--port", type=int, required=True)
            p.add_argument("--model", required=True)
            p.add_argument("--modelfile", required=True, type=Path)
        p.add_argument("--fetch-only", action="store_true", help="download and unpack, then exit: fills the cache before a bisection")
    # Split here: before Python 3.12.7 argparse does not take options between the tag and the `--`.
    argv = sys.argv[1:] if argv is None else list(argv)
    rest = argv[argv.index("--") + 1:] if "--" in argv else []
    args = parser.parse_args(argv[:argv.index("--")] if "--" in argv else argv)
    if args.command == "list":
        print("\n".join(listed(args.repo, args.first, args.last, args.asset)))
        return
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))  # so that a kill during the setup runs the finally blocks
    home = fetch(ASSETS[args.command][0], args.tag, args.asset, args.cache.resolve())
    if args.fetch_only:
        return
    if args.command == "ollama":
        ollama(home, args.port, args.model, args.modelfile.resolve())
    exe = str(binary(home, "llama-server"))
    os.execv(exe, [exe, *rest])  # the server takes this process's place, so stopping it stops the server


if __name__ == "__main__":
    main()
