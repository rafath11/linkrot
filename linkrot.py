#!/usr/bin/env python3
"""linkrot — check a list of documentation/runbook URLs for dead links.

Built for the link lists practitioners actually maintain: runbooks, wiki
exports, onboarding docs, vendor portals. Links rot quietly — a doc moves,
a portal is retired, a redirect chain ends at a login page — and the first
person to find out is usually someone mid-incident, following the runbook.

Zero dependencies. Python 3.8+.

Input: a text file with one URL per line (blank lines and lines starting
with # are ignored), or a CSV whose first column that looks like URLs is
used when the file ends in .csv and its header contains a "url" column.

Usage:
  python3 linkrot.py urls.txt                 # grouped report
  python3 linkrot.py urls.txt --timeout 5     # shorter per-link timeout
  python3 linkrot.py urls.txt --show-ok       # also list the healthy links

Each link is checked with HEAD first (falling back to GET when a server
refuses HEAD). Redirects are followed and the chain is reported, so a
link that still "works" but lands somewhere new is visible, not hidden.

Exit codes: 0 = every link OK, 1 = broken or unreachable links found,
2 = usage/file error.
"""
import argparse
import csv
import sys
import urllib.error
import urllib.request

OK, REDIRECT, BROKEN, UNREACHABLE = "OK", "REDIRECT", "BROKEN", "UNREACHABLE"


class RecordingRedirectHandler(urllib.request.HTTPRedirectHandler):
    def __init__(self):
        self.chain = []

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        self.chain.append((code, newurl))
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def check(url, timeout):
    """Return (group, detail) for one URL."""
    handler = RecordingRedirectHandler()
    opener = urllib.request.build_opener(handler)
    headers = {"User-Agent": "linkrot/1.0 (+documentation link checker)"}
    for method in ("HEAD", "GET"):
        req = urllib.request.Request(url, headers=headers, method=method)
        try:
            with opener.open(req, timeout=timeout) as resp:
                status = resp.status
                final = resp.geturl()
            break
        except urllib.error.HTTPError as e:
            if method == "HEAD" and e.code in (405, 501):
                continue  # server refuses HEAD — retry as GET
            status, final = e.code, url
            break
        except (urllib.error.URLError, TimeoutError, ValueError, OSError) as e:
            reason = getattr(e, "reason", e)
            return UNREACHABLE, f"{type(reason).__name__}: {reason}"
    hops = len(handler.chain)
    if 200 <= status < 300:
        if hops:
            return REDIRECT, f"{status} after {hops} redirect(s) -> {final}"
        return OK, f"{status}"
    if 300 <= status < 400:
        return REDIRECT, f"{status} -> {final} (chain ends without a page)"
    return BROKEN, f"HTTP {status}"


def load_urls(path):
    urls = []
    if path.lower().endswith(".csv"):
        with open(path, newline="", encoding="utf-8-sig") as fh:
            rows = list(csv.reader(fh))
        if not rows:
            return urls
        header = [c.strip().lower() for c in rows[0]]
        if "url" in header:
            idx = header.index("url")
            return [r[idx].strip() for r in rows[1:] if len(r) > idx and r[idx].strip()]
        # no url header — fall through and treat lines as plain text
    with open(path, encoding="utf-8-sig") as fh:
        for line in fh:
            line = line.strip()
            if line and not line.startswith("#"):
                urls.append(line)
    return urls


def main(argv=None):
    p = argparse.ArgumentParser(description="Check a list of URLs for dead links and redirects.")
    p.add_argument("file", help="text file (one URL per line) or CSV with a url column")
    p.add_argument("--timeout", type=float, default=10.0, help="per-link timeout in seconds (default: 10)")
    p.add_argument("--show-ok", action="store_true", help="list healthy links too (default: summary count only)")
    args = p.parse_args(argv)

    try:
        urls = load_urls(args.file)
    except OSError as e:
        print(f"ERROR: cannot read {args.file}: {e}", file=sys.stderr)
        return 2
    if not urls:
        print("ERROR: no URLs found in file", file=sys.stderr)
        return 2
    bad_scheme = [u for u in urls if not u.lower().startswith(("http://", "https://"))]
    if bad_scheme:
        print(f"ERROR: not http(s) URLs: {', '.join(bad_scheme)}", file=sys.stderr)
        return 2

    groups = {OK: [], REDIRECT: [], BROKEN: [], UNREACHABLE: []}
    for url in urls:
        group, detail = check(url, args.timeout)
        groups[group].append((url, detail))

    print(f"File:         {args.file}")
    print(f"URLs checked: {len(urls)}")
    print(f"OK:           {len(groups[OK])}")
    print(f"Redirected:   {len(groups[REDIRECT])}")
    print(f"Broken:       {len(groups[BROKEN])} (4xx/5xx)")
    print(f"Unreachable:  {len(groups[UNREACHABLE])} (DNS/timeout/TLS/connection)")

    for group in (BROKEN, UNREACHABLE, REDIRECT):
        if groups[group]:
            print(f"\n{group}:")
            for url, detail in groups[group]:
                print(f"  {url}  [{detail}]")
    if args.show_ok and groups[OK]:
        print("\nOK:")
        for url, detail in groups[OK]:
            print(f"  {url}  [{detail}]")

    return 1 if (groups[BROKEN] or groups[UNREACHABLE]) else 0


if __name__ == "__main__":
    sys.exit(main())
