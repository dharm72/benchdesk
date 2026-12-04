#!/usr/bin/env python3
"""BenchDesk sqlcut - make a much smaller copy of a Frappe database backup.

Streams a Frappe / MariaDB backup (.sql.gz or .sql) once, from start to end, and
writes a copy without the rows of history and log tables (Version, Deleted Document,
Error Log, ...). Every table's structure (CREATE TABLE) is kept, so the copy restores
into a complete site; those tables are simply empty. Nothing is loaded into a
database, so it is fast even for 100+ GB backups and needs very little memory.

Only the Python standard library is used: copy this one file to any server.

  python3 sqlcut.py backup.sql.gz --analyze              # sizes per table, no output file
  python3 sqlcut.py backup.sql.gz slim.sql.gz            # drop the recommended tables
  python3 sqlcut.py backup.sql.gz slim.sql.gz --skip Comment --skip "tabCommunication"
  python3 sqlcut.py --list                               # what the recommended set drops

Table names can be given as DocType names ("Deleted Document") or table names
("tabDeleted Document", "__global_search").
"""

from __future__ import annotations

import argparse
import gzip
import io
import json
import re
import sys
import time

# table -> (label, recommended, why it is safe to leave empty in a development copy)
TABLES: dict[str, tuple[str, bool, str]] = {
    "tabVersion": ("Version", True, "Change history of documents (who changed what)."),
    "tabDeleted Document": ("Deleted Document", True, "Copies of deleted documents."),
    "__global_search": ("Global search index", True, "Search index; rebuild with `bench --site … rebuild-global-search`."),
    "tabError Log": ("Error Log", True, "Server error tracebacks."),
    "tabNotification Log": ("Notification Log", True, "Bell-icon notifications."),
    "tabData Import Log": ("Data Import Log", True, "Row-by-row results of past Data Imports."),
    "tabEmail Queue": ("Email Queue", True, "Sent and pending emails."),
    "tabEmail Queue Recipient": ("Email Queue Recipient", True, "Recipients of queued emails."),
    "tabAccess Log": ("Access Log", True, "Report and document export audit."),
    "tabActivity Log": ("Activity Log", True, "Logins and other activity."),
    "tabRoute History": ("Route History", True, "Pages users visited."),
    "tabScheduled Job Log": ("Scheduled Job Log", True, "Results of scheduled jobs."),
    "tabIntegration Request": ("Integration Request", True, "Logs of calls to outside services."),
    "tabWebhook Request Log": ("Webhook Request Log", True, "Logs of webhook calls."),
    "tabUnhandled Email": ("Unhandled Email", True, "Incoming emails that could not be processed."),
    "tabSubmission Queue": ("Submission Queue", True, "Background submit jobs."),
    "tabPrepared Report": ("Prepared Report", True, "Cached results of slow reports."),
    "tabSessions": ("Sessions", True, "Production login sessions (never useful, and better not copied)."),
    "tabComment": ("Comment", False, "Comments, likes and assignments shown in document timelines."),
    "tabCommunication": ("Communication", False, "Emails linked to documents (timelines, email threads)."),
}

# Tables a site can't run without (or whose emptiness corrupts it): never left empty,
# whatever is asked. Custom apps' own log/history tables are fine to add.
PROTECTED = frozenset({
    "tabDocType", "tabDocField", "tabDocPerm", "tabDocType Action", "tabDocType Link", "tabDocType State",
    "tabCustom Field", "tabProperty Setter", "tabCustom DocPerm", "tabClient Script", "tabServer Script",
    "tabSingles", "tabDefaultValue", "tabSeries", "tabInstalled Application", "tabModule Def", "tabPatch Log",
    "tabUser", "tabHas Role", "tabRole", "tabRole Profile", "tabUser Permission", "tabPortal Settings",
    "tabWorkspace", "tabPage", "tabReport", "tabPrint Format", "tabWebsite Settings", "__Auth",
    "tabCompany", "tabAccount", "tabFiscal Year", "tabCurrency", "tabItem", "tabWarehouse",
})


def protected(names) -> list:
    """The given tables that must never be emptied (normalised names)."""
    return sorted({table_name(n) for n in names} & PROTECTED)


PRESETS = {"recommended": [t for t, (_l, rec, _w) in TABLES.items() if rec]}

INSERT_RE = re.compile(rb"^(?:INSERT|REPLACE)\s+(?:IGNORE\s+)?INTO\s+`([^`]+)`")
CREATE_RE = re.compile(rb"^CREATE TABLE(?: IF NOT EXISTS)?\s+`([^`]+)`")


def table_name(name: str) -> str:
    """'Deleted Document' -> 'tabDeleted Document'; table names pass through."""
    name = name.strip()
    if name.startswith(("tab", "__")):
        return name
    return f"tab{name}"


def _open_in(path: str):
    raw = open(path, "rb")
    magic = raw.read(2)
    raw.seek(0)
    if magic == b"\x1f\x8b":
        return io.BufferedReader(gzip.GzipFile(fileobj=raw, mode="rb"), 8 << 20), raw
    return io.BufferedReader(raw, 8 << 20), raw


def _open_out(path: str):
    if path.endswith(".gz"):
        # level 1: several times faster than the default; the file is temporary anyway
        return gzip.open(path, "wb", compresslevel=1)
    return open(path, "wb", buffering=8 << 20)


def cut(src: str, dst: str | None, skip: set[str], progress=None) -> dict:
    """Copy `src` to `dst` without the rows of `skip` tables (dst=None: only measure).

    Returns {"tables": {name: {"bytes", "rows", "skipped"}}, "bytes_in", "bytes_out", ...}.
    Each INSERT statement is one line in mysqldump / mariadb-dump output (newlines in
    values are escaped), but a statement spanning several lines is handled too.
    """
    reader, raw = _open_in(src)
    out = _open_out(dst) if dst else None
    stats: dict[str, dict] = {}
    created: set[str] = set()
    bytes_in = bytes_out = 0
    current: str | None = None      # table of the INSERT statement we are inside
    in_skipped_stmt = False
    started = last_report = time.time()
    try:
        for line in reader:
            n = len(line)
            bytes_in += n
            if in_skipped_stmt or current is not None:
                st = stats[current]
                st["bytes"] += n
                st["rows"] += line.count(b"),(")
                if in_skipped_stmt:
                    if line.rstrip().endswith(b";"):
                        in_skipped_stmt, current = False, None
                    continue
                if line.rstrip().endswith(b";"):
                    current = None
                if out:
                    out.write(line)
                    bytes_out += n
                continue

            m = INSERT_RE.match(line)
            if m:
                name = m.group(1).decode("utf-8", "replace")
                st = stats.setdefault(name, {"bytes": 0, "rows": 0, "skipped": name in skip})
                st["bytes"] += n
                st["rows"] += line.count(b"),(") + 1
                ends = line.rstrip().endswith(b";")
                if st["skipped"]:
                    in_skipped_stmt = not ends
                    current = None if ends else name
                    continue
                current = None if ends else name
            else:
                c = CREATE_RE.match(line)
                if c:
                    created.add(c.group(1).decode("utf-8", "replace"))
            if out:
                out.write(line)
                bytes_out += n
            now = time.time()
            if progress and now - last_report >= 5:
                last_report = now
                progress(bytes_in, now - started)
    finally:
        reader.close()
        raw.close()
        if out:
            out.close()
    missing = sorted(t for t in skip if t not in created and t not in stats)
    return {"tables": stats, "bytes_in": bytes_in, "bytes_out": bytes_out,
            "seconds": round(time.time() - started, 1), "skipped": sorted(skip & (created | set(stats))),
            "not_in_backup": missing, "tables_seen": len(created | set(stats))}


def _human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def report(result: dict, top: int = 25, out=None) -> None:
    out = out or sys.stdout
    rows = sorted(result["tables"].items(), key=lambda kv: kv[1]["bytes"], reverse=True)
    total = result["bytes_in"] or 1
    print(f"{'table':<40} {'data':>10} {'rows':>14}  ", file=out)
    for name, st in rows[:top]:
        mark = "dropped" if st["skipped"] else ""
        print(f"{name[:40]:<40} {_human(st['bytes']):>10} {st['rows']:>14,}  {mark}", file=out)
    dropped = sum(st["bytes"] for st in result["tables"].values() if st["skipped"])
    print(f"\nRead {_human(result['bytes_in'])} of SQL in {result['seconds']}s "
          f"({result['tables_seen']} tables).", file=out)
    if result["skipped"]:
        print(f"Dropped rows of {len(result['skipped'])} tables: {_human(dropped)} "
              f"({dropped / total:.0%} of the data). Kept: {_human(result['bytes_out'])}.", file=out)
    if result["not_in_backup"]:
        print("Not in this backup (nothing to drop): " + ", ".join(result["not_in_backup"]), file=out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Make a smaller copy of a Frappe database backup.",
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("src", nargs="?", help="backup file (.sql.gz or .sql)")
    ap.add_argument("dst", nargs="?", help="output file (.sql.gz or .sql)")
    ap.add_argument("--analyze", action="store_true", help="only report sizes per table")
    ap.add_argument("--skip", action="append", default=[], metavar="TABLE",
                    help="also drop the rows of this table (repeatable)")
    ap.add_argument("--keep", action="append", default=[], metavar="TABLE",
                    help="keep a table that the recommended set would drop")
    ap.add_argument("--no-preset", action="store_true", help="drop only tables given with --skip")
    ap.add_argument("--list", action="store_true", help="show the tables in the recommended set")
    ap.add_argument("--json", action="store_true", help="print the summary as JSON")
    args = ap.parse_args(argv)

    if args.list:
        for t, (label, rec, why) in TABLES.items():
            print(f"{'*' if rec else ' '} {t:<26} {why}")
        print("\n* = dropped by default. Others: add with --skip.")
        return 0
    if not args.src or (not args.analyze and not args.dst):
        ap.error("give a backup file and an output file (or --analyze)")
    if args.dst and args.dst == args.src:
        ap.error("output must be a different file")

    skip = set() if args.no_preset else set(PRESETS["recommended"])
    skip |= {table_name(t) for t in args.skip}
    skip -= {table_name(t) for t in args.keep}
    bad = protected(skip)
    if bad:
        ap.error("these tables are needed for the site to work and can't be left empty: " + ", ".join(bad))

    def progress(done, secs):
        print(f"  ... {_human(done)} read ({_human(done / max(secs, 0.1))}/s)", file=sys.stderr, flush=True)

    result = cut(args.src, None if args.analyze else args.dst, set() if args.analyze else skip, progress)
    if args.json:
        summary = {k: v for k, v in result.items() if k != "tables"}
        summary["dropped_bytes"] = sum(s["bytes"] for s in result["tables"].values() if s["skipped"])
        print("SQLCUT_SUMMARY " + json.dumps(summary))
    report(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
