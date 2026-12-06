"""tools/release.py with GitHub stubbed: the listing of releases, and the checked download and unpacking of one."""

import hashlib
import importlib.util
import io
import tarfile
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

ROOT = Path(__file__).parent.parent
NAME = "llama-b100-bin-macos-arm64.tar.gz"


def tool(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "tools" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def archive(**members: bytes) -> bytes:
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as tar:
        for name, content in members.items():
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(content), 0o755
            tar.addfile(info, io.BytesIO(content))
    return data.getvalue()


def unfiltered(monkeypatch) -> None:
    """tarfile as on a Python before 3.10.12 / 3.11.4: no data filter, everything extracted as it is."""
    if hasattr(tarfile, "data_filter"):  # without the second line, 3.14 looks data_filter up and fails with NameError
        monkeypatch.delattr(tarfile, "data_filter")
        monkeypatch.setattr(tarfile.TarFile, "extraction_filter", staticmethod(tarfile.fully_trusted_filter))


@pytest.fixture
def github(monkeypatch):
    """The release tool with GitHub replaced: `published` is the release's asset list, `body` the download."""
    release = tool("release")
    state = SimpleNamespace(body=archive(**{"build/bin/llama-server": b"#!/bin/sh\n"}), digest=None, asked=[], downloads=0)
    state.published = lambda: [{"name": NAME, "browser_download_url": "https://example.invalid/a",
                                "digest": state.digest or "sha256:" + hashlib.sha256(state.body).hexdigest()}]

    def api(path, **params):
        state.asked.append(path)
        return SimpleNamespace(json=lambda: {"assets": state.published()})

    @contextmanager
    def stream(method, url, **kwargs):
        state.downloads += 1
        yield SimpleNamespace(raise_for_status=lambda: None, iter_bytes=lambda: iter([state.body[:100], state.body[100:]]))

    monkeypatch.setattr(release, "api", api)
    monkeypatch.setattr(release.httpx, "stream", stream)
    return release, state


def test_a_good_archive_is_unpacked_once_and_marked(github, tmp_path):
    release, state = github
    home = release.fetch("ggml-org/llama.cpp", "b100", "llama-{tag}-bin-macos-arm64.tar.gz", tmp_path)
    assert home == tmp_path / "b100" and (home / "files" / "build" / "bin" / "llama-server").read_bytes() == b"#!/bin/sh\n"
    assert (home / ".unpacked").read_text() == f"{NAME} sha256:{hashlib.sha256(state.body).hexdigest()}\n"
    assert not (home / NAME).exists() and state.downloads == 1
    assert release.binary(home, "llama-server") == home / "files" / "build" / "bin" / "llama-server"
    assert release.fetch("ggml-org/llama.cpp", "b100", "llama-{tag}-bin-macos-arm64.tar.gz", tmp_path) == home
    assert state.downloads == 1 and len(state.asked) == 1  # the second call neither asks GitHub nor downloads


def test_another_asset_of_the_same_tag_is_refused(github, tmp_path):
    release, state = github
    release.fetch("ggml-org/llama.cpp", "b100", NAME, tmp_path)
    with pytest.raises(SystemExit, match="holds another asset of b100"):
        release.fetch("ggml-org/llama.cpp", "b100", "llama-{tag}-bin-ubuntu-x64.tar.gz", tmp_path)
    assert state.downloads == 1


def test_a_wrong_digest_deletes_the_archive_and_unpacks_nothing(github, tmp_path):
    release, state = github
    state.digest = "sha256:" + "0" * 64
    with pytest.raises(SystemExit, match="deleted"):
        release.fetch("ggml-org/llama.cpp", "b100", NAME, tmp_path)
    assert state.downloads == 1 and sorted(p.name for p in (tmp_path / "b100").iterdir()) == []


@pytest.mark.parametrize("digest", ["", "md5:abc"])
def test_an_asset_without_a_sha256_is_not_downloaded(github, tmp_path, digest):
    release, state = github
    state.published = lambda: [{"name": NAME, "browser_download_url": "https://example.invalid/a", "digest": digest or None}]
    with pytest.raises(SystemExit, match="no SHA-256"):
        release.fetch("ggml-org/llama.cpp", "b100", NAME, tmp_path)
    assert state.downloads == 0 and not (tmp_path / "b100").exists()


def test_a_release_without_the_asset_is_refused(github, tmp_path):
    release, state = github
    with pytest.raises(SystemExit, match="has no asset"):
        release.fetch("ggml-org/llama.cpp", "b100", "other-{tag}.zip", tmp_path)
    assert state.downloads == 0


@pytest.mark.parametrize("filtered", [True, False], ids=["data filter", "older Python"])
def test_a_member_outside_the_folder_is_refused(github, tmp_path, monkeypatch, filtered):
    release, state = github
    if not filtered:
        unfiltered(monkeypatch)
    state.body = archive(**{"ok": b"x", "../escaped": b"y"})
    with pytest.raises(SystemExit, match="was not unpacked"):
        release.fetch("ggml-org/llama.cpp", "b100", NAME, tmp_path)
    assert not (tmp_path / "b100" / "escaped").exists() and not (tmp_path / "b100" / ".unpacked").exists()


def page(*tags, draft=(), without=()):
    return [{"tag_name": tag, "draft": tag in draft,
             "assets": [] if tag in without else [{"name": f"ollama-{tag}.tgz"}]} for tag in tags]


def lister(monkeypatch, release, pages):
    asked = []

    def api(path, **params):
        asked.append(params["page"])
        answer = pages[params["page"] - 1]
        if isinstance(answer, int):
            raise httpx.HTTPStatusError("refused", request=httpx.Request("GET", "https://x"), response=httpx.Response(answer))
        return SimpleNamespace(json=lambda: answer)

    monkeypatch.setattr(release, "api", api)
    return asked


def test_listed_sorts_by_the_numbers_in_the_tag_and_leaves_out_candidates_drafts_and_releases_without_the_asset(monkeypatch):
    release = tool("release")
    asked = lister(monkeypatch, release, [
        page("v0.30.0", "v0.23.5-rc1", "v0.23.10", "v0.25.0", "v0.24.0", "v0.23.4", "v0.9.1", draft={"v0.25.0"}, without={"v0.24.0"}),
        page("v0.9.0", "v0.8.0"),
        404,
    ])
    assert release.listed("ollama/ollama", "v0.9.0", "v0.30.0", "ollama-{tag}.tgz") == ["v0.9.0", "v0.9.1", "v0.23.4", "v0.23.10", "v0.30.0"]
    assert asked == [1, 2]  # stops at the page that holds the first tag


def test_listed_stops_at_githubs_422_and_passes_other_errors_on(monkeypatch):
    release = tool("release")
    asked = lister(monkeypatch, release, [page("v2", "v1"), 422])
    with pytest.raises(SystemExit, match="must both be releases"):
        release.listed("o/r", "v0", "v2", "ollama-{tag}.tgz")  # past the 1000 newest: v0 is not listed
    assert asked == [1, 2]
    lister(monkeypatch, release, [page("v2", "v1"), 500])
    with pytest.raises(httpx.HTTPStatusError):
        release.listed("o/r", "v0", "v2", "ollama-{tag}.tgz")
    lister(monkeypatch, release, [page("v2", "v1")])
    with pytest.raises(SystemExit, match="the older one"):
        release.listed("o/r", "v2", "v1", "ollama-{tag}.tgz")


@pytest.mark.parametrize("filtered", [True, False], ids=["data filter", "older Python"])
def test_a_chain_of_links_cannot_write_outside_the_folder(github, tmp_path, monkeypatch, filtered):
    """`d` -> `.`, `s` -> `d/..`, then the file `s/escaped`: each member alone looks as if it stays inside."""
    release, state = github
    if not filtered:
        unfiltered(monkeypatch)
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as tar:
        for name, target in (("d", "."), ("s", "d/..")):
            link = tarfile.TarInfo(name)
            link.type, link.linkname = tarfile.SYMTYPE, target
            tar.addfile(link)
        inside = tarfile.TarInfo("s/escaped")
        inside.size = 1
        tar.addfile(inside, io.BytesIO(b"y"))
    state.body = data.getvalue()
    try:
        release.fetch("ggml-org/llama.cpp", "b100", NAME, tmp_path)
        assert filtered  # without the filter the links must be refused
    except SystemExit as err:
        assert "was not unpacked" in str(err)
    assert not (tmp_path / "b100" / "escaped").exists()  # the data filter may instead unpack it safely inside files/


def test_what_follows_the_two_dashes_goes_to_the_server(github, tmp_path, monkeypatch):
    """Options between the tag and `--`: argparse before Python 3.12.7 refuses that form, so main() splits first."""
    release, state = github
    started = []
    monkeypatch.setattr(release.os, "execv", lambda exe, argv: started.append((exe, argv)))
    monkeypatch.setattr(release.signal, "signal", lambda *_: None)  # main() takes SIGTERM; not in the test process
    release.main(["llamacpp", "b100", "--cache", str(tmp_path), "--asset", NAME, "--", "-m", "model.gguf", "--port", "8081"])
    (exe, argv), = started
    assert exe.endswith("build/bin/llama-server") and argv == [exe, "-m", "model.gguf", "--port", "8081"]
