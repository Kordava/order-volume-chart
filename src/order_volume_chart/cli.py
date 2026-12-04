"""Prepare a SQLite snapshot or launch the order chart demo."""

import argparse
import csv
import sqlite3
from pathlib import Path

from .snapshot import prepare
from .web import serve


def main() -> None:
    """Dispatch the installed command and report input or startup failures."""
    parser = argparse.ArgumentParser(description="Show order volumes from a fixed SQLite snapshot.")
    commands = parser.add_subparsers(dest="command", required=True)
    prepare_command = commands.add_parser("prepare", help="Build a new snapshot from a CSV file.")
    prepare_command.add_argument("csv", type=Path)
    prepare_command.add_argument("snapshot", type=Path)
    serve_command = commands.add_parser("serve", help="Show a snapshot in the local browser demo.")
    serve_command.add_argument("snapshot", type=Path)

    args = parser.parse_args()
    try:
        if args.command == "prepare":
            prepare(args.csv, args.snapshot)
        else:
            serve(args.snapshot.absolute())
    except KeyboardInterrupt:
        if args.command == "prepare":
            parser.exit(130, "prepare: interrupted.\n")
    except (OSError, sqlite3.Error, csv.Error, ValueError) as exc:
        parser.exit(1, f"{args.command}: {exc}\n")
