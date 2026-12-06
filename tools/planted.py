"""A made-up line of releases with a regression planted at a known one, as the server command of `parity bisect`.

    python tools/planted.py RELEASE --first-bad r040 --good "SERVER COMMAND" --bad "SERVER COMMAND WITH THE FAULT" [--broken r012]

Becomes the --good command when RELEASE sorts before --first-bad (plain string order, so pad the numbers: r007, r040),
else the --bad command. A --broken release (repeatable) exits with code 3 instead, like a build that does not start."""

import argparse
import os
import shlex
import sys


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("release")
    parser.add_argument("--first-bad", required=True)
    parser.add_argument("--good", required=True)
    parser.add_argument("--bad", required=True)
    parser.add_argument("--broken", action="append", default=[])
    args = parser.parse_args()
    if args.release in args.broken:
        sys.exit(3)
    command = shlex.split(args.bad if args.release >= args.first_bad else args.good)
    os.execvp(command[0], command)  # the server takes this process's place, so stopping it stops the server


if __name__ == "__main__":
    main()
