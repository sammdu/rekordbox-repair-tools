from __future__ import annotations

import argparse
import os
import sys
from importlib.metadata import version
from pathlib import Path
from xml.etree.ElementTree import ParseError

from .analysis_files import inspect_analysis
from .artifacts import ARCHIVE_ERRORS, extract_databases, inventory, merge_support
from .collection_xml import compare_xml_database, xml_only_tracks_report
from .database import analyze_database, compare_snapshots, salvage_database
from .files import json_text
from .rebuild import rebuild_database, salvage_reports
from .sqlcipher import DEFAULT_KEY, sqlite3
from .verify import verify_database


COMMAND_ERRORS = (ValueError, KeyError, sqlite3.Error, ParseError) + ARCHIVE_ERRORS


def path_argument(value: str) -> Path:
    try:
        return Path(value).expanduser().resolve()
    except (OSError, RuntimeError) as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def new_file_argument(value: str) -> Path:
    try:
        path = Path(value).expanduser()
        if path.name in ("", ".."):
            return path.resolve()
        return path.parent.resolve() / path.name
    except (OSError, RuntimeError) as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def output_argument(value: str) -> Path | None:
    return None if value == "-" else new_file_argument(value)


def key_argument(value: str) -> str:
    if not value or "\0" in value:
        raise argparse.ArgumentTypeError("Provide a SQLCipher passphrase")
    return value


def key_file_argument(value: str) -> str:
    try:
        text = Path(value).expanduser().read_text(encoding="utf-8-sig")
    except (OSError, RuntimeError, UnicodeError) as error:
        raise argparse.ArgumentTypeError(str(error)) from error
    return key_argument(text.rstrip("\r\n"))


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="rekordbox-repair", description="Recover damaged Rekordbox 6/7 libraries.")
    root.add_argument("--version", action="version", version=version("rekordbox-repair"))
    key = root.add_mutually_exclusive_group()
    key.add_argument(
        "--key", type=key_argument, help="Passphrase (default: REKORDBOX_DB_KEY or the bundled key)",
    )
    key.add_argument("--key-file", type=key_file_argument, dest="key", metavar="FILE", help="Read the passphrase from FILE")
    commands = root.add_subparsers(dest="command", required=True, metavar="COMMAND")
    report = argparse.ArgumentParser(add_help=False)
    report.add_argument("-o", "--output", type=output_argument, metavar="FILE", help="Report file (default: stdout)")

    def add_command(name, help_text, handler, description=None):
        command = commands.add_parser(name, parents=[report], help=help_text, description=description)
        command.set_defaults(handler=handler)
        return command

    command = add_command("inventory", "List backup files and summarize ZIP contents", lambda args: inventory(args.bundle))
    command.add_argument("bundle", type=path_argument, help="File, directory, or ZIP")

    command = add_command(
        "extract-databases", "Extract unique database snapshots",
        lambda args: extract_databases(args.bundle, args.destination, args.output),
    )
    command.add_argument("bundle", type=path_argument, help="Database, directory, or ZIP")
    command.add_argument("destination", type=path_argument, help="Directory for snapshots")

    command = add_command(
        "analyze", "Find unreadable tables, indexes, and pages", lambda args: analyze_database(args.database, args.key),
    )
    command.add_argument("database", type=path_argument)

    command = add_command(
        "compare-databases", "Compare database snapshots", lambda args: compare_snapshots(args.databases, args.key, args.page),
    )
    command.add_argument("databases", type=path_argument, nargs="+")
    command.add_argument("--page", type=int, action="append", metavar="N", help="Also hash encrypted page N (repeatable)")

    command = add_command(
        "salvage", "Recover rows and fields from damaged tables",
        lambda args: salvage_database(args.database, args.key, args.tables, parse_rowid_limits(args.rowid_limit)),
    )
    command.add_argument("database", type=path_argument)
    command.add_argument(
        "--table", action="append", dest="tables", metavar="TABLE",
        help="Select a table. Repeat as needed. Defaults to all unreadable tables.",
    )
    command.add_argument(
        "--rowid-limit", action="append", default=[], metavar="TABLE=N",
        help="Also search rowids 1 to N in TABLE (repeatable)",
    )

    command = add_command("rebuild", "Build a new encrypted database", rebuild)
    command.add_argument("database", type=path_argument, help="Source database")
    command.add_argument("destination", type=new_file_argument, help="New database file")
    command.add_argument(
        "--salvage", type=path_argument, action="append", default=[], metavar="FILE",
        help="Replacement rows from a salvage report (repeatable, one report per table)",
    )
    command.add_argument("--repair-cues", action="store_true", help="Merge recovered cues and rebuild partial cue containers")
    command.add_argument("--cue-salvage", type=path_argument, metavar="FILE", help="Extra djmdCue rows from a matching snapshot")
    command.add_argument("--repair-history", action="store_true", help="Restore partial song history from salvage")

    command = add_command(
        "verify", "Check database integrity and consistency", lambda args: verify_database(args.database, args.key),
        description="Exit with status 1 if verification fails.",
    )
    command.add_argument("database", type=path_argument)

    command = add_command(
        "compare-xml", "Compare track IDs in an XML export and a database",
        lambda args: compare_xml_database(args.xml, args.database, args.key),
    )
    command.add_argument("xml", type=path_argument)
    command.add_argument("database", type=path_argument)

    command = add_command(
        "xml-only-tracks", "List tracks found only in XML by playlist (YAML)",
        lambda args: xml_only_tracks_report(args.xml, args.database, args.key),
    )
    command.add_argument("xml", type=path_argument)
    command.add_argument("database", type=path_argument)

    command = add_command("inspect-analysis", "Show ANLZ tags and cue counts", lambda args: inspect_analysis(args.paths))
    command.add_argument("paths", type=path_argument, nargs="+", help="DAT, EXT, or 2EX files, directories, or ZIPs")

    command = add_command(
        "merge-support", "Copy the newest companion files", lambda args: merge_support(args.bundle, args.destination, args.output),
    )
    command.add_argument("bundle", type=path_argument, help="Library directory or ZIP")
    command.add_argument("destination", type=path_argument, help="Directory for companion files")
    return root


def parse_rowid_limits(values: list[str]) -> dict[str, int]:
    result = {}
    for value in values:
        table, _, limit = value.partition("=")
        number = int(limit) if limit.isascii() and limit.isdecimal() else 0
        if not table or not 0 < number < 2**63:
            raise ValueError(f"Invalid --rowid-limit {value!r}. Use TABLE=N with a positive integer.")
        result[table] = number
    return result


def rebuild(args):
    tables = salvage_reports(args.salvage)
    cue_snapshot = None
    if args.cue_salvage:
        cue_snapshot = salvage_reports([args.cue_salvage]).get("djmdCue")
        if cue_snapshot is None:
            raise ValueError("Pass a salvage report for djmdCue to --cue-salvage")
    return rebuild_database(
        args.database, args.key, args.destination, tables, args.repair_cues, args.repair_history, cue_snapshot,
    )


def main(argv=None) -> int:
    root = parser()
    args = root.parse_args(argv)
    if args.key is None:
        try:
            args.key = key_argument(os.environ.get("REKORDBOX_DB_KEY", DEFAULT_KEY))
        except argparse.ArgumentTypeError as error:
            root.error(f"REKORDBOX_DB_KEY: {error}")
    try:
        if args.output:
            destination = getattr(args, "destination", None)
            if args.output.exists() or args.output.is_symlink():
                raise FileExistsError(args.output)
            if destination and (
                destination.is_relative_to(args.output)
                or (args.command == "rebuild" and args.output.is_relative_to(destination))
            ):
                raise ValueError("Choose separate paths for the report and destination")
            for parent in args.output.parents:
                if parent.exists() and not parent.is_dir():
                    raise NotADirectoryError(parent)
        payload = args.handler(args)
        text = payload if isinstance(payload, str) else json_text(payload) + "\n"
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            with args.output.open("x", encoding="utf-8") as output:
                output.write(text)
        else:
            if hasattr(sys.stdout, "reconfigure"):
                sys.stdout.reconfigure(encoding="utf-8")
            print(text, end="")
        return int(args.command == "verify" and not payload["passed"])
    except FileExistsError as error:
        root.exit(1, f"{root.prog}: Output {error.filename or error} already exists. Choose a new path.\n")
    except FileNotFoundError as error:
        root.exit(1, f"{root.prog}: Missing file or directory {error.filename or error}\n")
    except COMMAND_ERRORS as error:
        root.exit(1, f"{root.prog}: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
