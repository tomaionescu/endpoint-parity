"""Starts a model server from a command, waits until it answers, and stops it and everything it started.
Used by `parity bisect` and tools/aa_rate.py, which need a fresh server for every run. POSIX only."""

from __future__ import annotations

import os
import signal
import subprocess
import time
from contextlib import contextmanager

import httpx

from .stats import public_url

STARTUP = 900  # seconds a server may take to load its model
_held: list | None = None  # while a list, the signals of signals() wait in it
_raised: list = []  # signals already raised: Python ignores the exit if it lands in a __del__ or a weakref callback


class NotStarted(RuntimeError):
    """The server command exited, or did not answer in time."""


def ready(base_url: str) -> bool:
    """/health decides: llama-server answers /v1/models while it still loads the model. /v1/models only without /health."""
    root = base_url.rstrip("/").removesuffix("/v1")
    try:
        status = httpx.get(root + "/health", timeout=2).status_code
        if status == 404:
            status = httpx.get(base_url.rstrip("/") + "/models", timeout=2).status_code
    except httpx.HTTPError:
        return False
    return status == 200


def wait_ready(process: subprocess.Popen, base_url: str) -> None:
    deadline = time.monotonic() + STARTUP
    while not ready(base_url):
        if process.poll() is not None:
            raise NotStarted(f"the server command exited with code {process.returncode} before it answered")
        if time.monotonic() > deadline:
            raise NotStarted(f"the server did not answer within {STARTUP} seconds")
        time.sleep(0.5)


def stop(process: subprocess.Popen, base_url: str) -> None:
    """Stop the server and everything it started, then make sure nothing answers any more."""
    for sig, grace in ((signal.SIGTERM, 30), (signal.SIGKILL, 10)):
        try:
            os.killpg(process.pid, sig)  # the group: a server that starts runners of its own takes them along
        except (ProcessLookupError, PermissionError):
            break  # nothing is left in the group; macOS answers EPERM when only unreaped zombies are
        try:
            process.wait(grace)
        except subprocess.TimeoutExpired:
            pass
    deadline = time.monotonic() + 10
    while ready(base_url):
        if time.monotonic() > deadline:
            raise RuntimeError(f"something still answers at {public_url(base_url)} after the server was stopped")
        time.sleep(0.2)


def _exit(signum: int, frame) -> None:
    if _held is not None:
        _held.append(signum)
    else:
        _raised.append(signum)
        raise SystemExit(128 + signum)  # unwinds through running()'s finally, which stops the server


@contextmanager
def holding():
    """SIGTERM, SIGHUP and SIGINT wait while the server starts or stops: they must not orphan it or cut stop() short.
    Python runs signal handlers in the main thread, so this holds whichever thread the signal reaches."""
    global _held
    _held = []
    try:
        yield
    finally:
        came, _held = _raised + _held, None  # an exit Python ignored is raised again here, where the server still gets stopped
        _raised.clear()  # raised once: the next server of this process starts with a clean slate
        if came:
            raise SystemExit(128 + came[0])


@contextmanager
def signals():
    """While open, a kill, a closed terminal, Ctrl-C or Ctrl-\\ exits through running(), so no server is left behind.
    A signal the process was started to ignore (nohup, a background job) stays ignored."""
    previous = {sig: signal.signal(sig, _exit) for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT, signal.SIGQUIT)
                if signal.getsignal(sig) is not signal.SIG_IGN}
    try:
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


@contextmanager
def running(command: list[str], base_url: str, log):
    """The command as a server in a session of its own (no shell), its output in `log`; stopped on the way out."""
    if ready(base_url):
        raise RuntimeError(f"something already answers at {public_url(base_url)}: the run would not be on a fresh server")
    process = None
    try:
        with holding():
            process = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                       start_new_session=True)
        wait_ready(process, base_url)
        yield process
    finally:  # also on an error or Ctrl-C: no server is left running
        with holding():
            if process is not None:
                stop(process, base_url)
