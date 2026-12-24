#!/usr/bin/env python3
"""linkrot — check a list of documentation/runbook URLs for dead links.

Built for the situation every on-call engineer knows: the runbook links
to a dashboard that moved, the wiki points at a decommissioned host, the
onboarding doc references a repo that was renamed two reorgs ago.

linkrot reads URLs from a file (one per line, or a CSV export), checks
each one, and groups the results so the broken ones are impossible to
miss:

    OK           2xx, no redirect
    REDIRECT     works, but only via a redirect — update the doc anyway
    BROKEN       4xx / 5xx
    UNREACHABLE  DNS failure, timeout, TLS error, connection refused

Exit code is 1 if anything is BROKEN or UNREACHABLE, so it drops
straight into CI or a weekly cron that files a ticket.

Zero dependencies — Python 3.8+ standard library only.

Examples:
    python3 linkrot.py urls.txt
    python3 linkrot.py urls.txt --show-ok
    python3 linkrot.py export.csv --csv-column url --csv-out report.csv
    python3 linkrot.py urls.txt --json report.json --workers 20
"""
import argparse
import csv
import json
import ssl
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlparse

OK = "OK"
REDIRECT = "REDIRECT"
BROKEN = "BROKEN"
UNREACHABLE = "UNREACHABLE"

USER_AGENT = "linkrot/1.0 (+https://github.com/rafath11/linkrot)"

# Statuses worth retrying: rate limiting and transient server errors.
RETRY_STATUSES = {429, 500, 502, 503, 504}


class RedirectHandler(urllib.request.HTTPRedirectHandler):
    """Follow redirects, but remember that we did, and where we landed."""

    def __init__(self):
        super().__init__()
        self.chain = []

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        self.chain.append((code, newurl))
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def check_url(url, timeout=10, retries=2):
    """Check one URL. Returns (url, category, detail)."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return url, BROKEN, "not a valid http(s) URL"

    last_detail = "no attempt made"
    for attempt in range(retries + 1):
        if attempt:
            time.sleep(min(2 ** attempt, 8))  # 2s, 4s, capped at 8s
        category, detail, retryable = _attempt(url, timeout)
        if not retryable or attempt == retries:
            return url, category, detail
        last_detail = detail
    return url, UNREACHABLE, last_detail


def _attempt(url, timeout):
    """One check attempt. Returns (category, detail, retryable)."""
    # HEAD first — cheap. Some servers reject HEAD (403/404/405/501) or lie
    # about it, so fall back to GET in those cases.
    for method in ("HEAD", "GET"):
        handler = RedirectHandler()
        opener = urllib.request.build_opener(handler)
        request = urllib.request.Request(
            url, method=method, headers={"User-Agent": USER_AGENT}
        )
        try:
            with opener.open(request, timeout=timeout) as response:
                status = response.status
                final_url = response.geturl()
        except urllib.error.HTTPError as exc:
            if method == "HEAD" and exc.code in (403, 404, 405, 501):
                continue  # try GET
            retryable = exc.code in RETRY_STATUSES
            return BROKEN, "HTTP {}".format(exc.code), retryable
        except (urllib.error.URLError, ssl.SSLError, TimeoutError,
                ConnectionError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            return UNREACHABLE, str(reason), True

        if handler.chain:
            hops = " -> ".join(str(code) for code, _ in handler.chain)
            return REDIRECT, "{} -> {}".format(hops, final_url), False
        return OK, "HTTP {}".format(status), False

    return UNREACHABLE, "HEAD and GET both refused", False


def read_urls(path, csv_column=None):
    """Read URLs from a text file (one per line) or a CSV column.

    Blank lines and lines starting with # are ignored in text mode.
    Duplicates are removed, order preserved.
    """
    urls = []
    seen = set()

    def add(candidate):
        candidate = (candidate or "").strip()
        if candidate and candidate not in seen:
            seen.add(candidate)
            urls.append(candidate)

    with open(path, newline="", encoding="utf-8-sig") as handle:
        if csv_column:
            reader = csv.DictReader(handle)
            if reader.fieldnames is None or csv_column not in reader.fieldnames:
                raise SystemExit(
                    "CSV has no column {!r} (found: {})".format(
                        csv_column, ", ".join(reader.fieldnames or [])
                    )
                )
            for row in reader:
                add(row.get(csv_column))
        else:
            for line in handle:
                line = line.strip()
                if line and not line.startswith("#"):
                    add(line)
    return urls


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="linkrot",
        description="Check a list of URLs for dead links.",
    )
    parser.add_argument("file", help="text file (one URL per line) or CSV export")
    parser.add_argument("--csv-column", metavar="NAME",
                        help="read URLs from this CSV column instead of plain text")
    parser.add_argument("--csv-out", metavar="PATH",
                        help="write a CSV report (url,category,detail)")
    parser.add_argument("--json", metavar="PATH", dest="json_out",
                        help="write a JSON report")
    parser.add_argument("--show-ok", action="store_true",
                        help="also list URLs that are fine")
    parser.add_argument("--workers", type=int, default=10,
                        help="concurrent checks (default: 10)")
    parser.add_argument("--timeout", type=float, default=10,
                        help="per-request timeout in seconds (default: 10)")
    parser.add_argument("--retries", type=int, default=2,
                        help="retries for transient failures (default: 2)")
    args = parser.parse_args(argv)

    try:
        urls = read_urls(args.file, csv_column=args.csv_column)
    except OSError as exc:
        print("linkrot: cannot read {}: {}".format(args.file, exc), file=sys.stderr)
        return 2
    if not urls:
        print("linkrot: no URLs found in {}".format(args.file), file=sys.stderr)
        return 2

    results = {}
    workers = max(1, min(args.workers, len(urls)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            pool.submit(check_url, url, args.timeout, args.retries): url for url in urls
        }
        for future in as_completed(futures):
            url, category, detail = future.result()
            results[url] = (category, detail)

    # Report in input order, not completion order.
    ordered = [(url, results[url][0], results[url][1]) for url in urls]
    groups = {OK: [], REDIRECT: [], BROKEN: [], UNREACHABLE: []}
    for url, category, detail in ordered:
        groups[category].append((url, detail))

    print("Checked {} URL(s) from {}".format(len(urls), args.file))
    print("OK:          {}".format(len(groups[OK])))
    print("Redirect:    {}  (works, but update the doc)".format(len(groups[REDIRECT])))
    print("Broken:      {}  (4xx/5xx)".format(len(groups[BROKEN])))
    print("Unreachable: {}  (DNS/timeout/TLS/connection)".format(len(groups[UNREACHABLE])))

    for group in (BROKEN, UNREACHABLE, REDIRECT):
        if groups[group]:
            print("\n{}:".format(group))
            for url, detail in groups[group]:
                print("  {}  [{}]".format(url, detail))
    if args.show_ok and groups[OK]:
        print("\nOK:")
        for url, detail in groups[OK]:
            print("  {}  [{}]".format(url, detail))

    if args.csv_out:
        with open(args.csv_out, "w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(["url", "category", "detail"])
            writer.writerows(ordered)

    if args.json_out:
        report = {
            "checked": len(urls),
            "counts": {name: len(items) for name, items in groups.items()},
            "results": [
                {"url": url, "category": category, "detail": detail}
                for url, category, detail in ordered
            ],
        }
        with open(args.json_out, "w", encoding="utf-8") as handle:
            json.dump(report, handle, indent=2)
            handle.write("\n")

    return 1 if (groups[BROKEN] or groups[UNREACHABLE]) else 0


if __name__ == "__main__":
    sys.exit(main())
