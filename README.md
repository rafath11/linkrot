# linkrot

**The problem:** documentation links rot quietly. A runbook page moves, a
vendor portal is retired, a redirect chain that used to land on the right
doc now ends at a marketing page or a 404 — and nobody notices until
someone follows that link mid-incident, when the doc was the plan.

**The fix:** check the list before the incident does.

`linkrot` is a single-file, zero-dependency Python script. Give it a list
of documentation/runbook URLs and it checks every one, follows redirects,
and prints a grouped report: what's fine, what moved, what's broken, and
what can't be reached at all.

## Quick start

```bash
# urls.txt: one URL per line (# comments and blank lines ignored)
python3 linkrot.py urls.txt

# also list the healthy links, not just the problems
python3 linkrot.py urls.txt --show-ok

# a CSV export works too, if it has a "url" column
python3 linkrot.py links.csv
```

Example output (against a local test server):

```
File:         urls.txt
URLs checked: 5
OK:           1
Redirected:   1
Broken:       2 (4xx/5xx)
Unreachable:  1 (DNS/timeout/TLS/connection)

BROKEN:
  http://127.0.0.1:8931/gone  [HTTP 404]
  http://127.0.0.1:8931/boom  [HTTP 500]

UNREACHABLE:
  http://127.0.0.1:9999/down  [ConnectionRefusedError: ...]

REDIRECT:
  http://127.0.0.1:8931/old  [200 after 1 redirect(s) -> http://127.0.0.1:8931/ok]
```

## How it checks

- **HEAD first**, falling back to GET when a server refuses HEAD
  (405/501) — some portals do.
- **Redirects are followed and reported**, not hidden: a link that still
  resolves but lands somewhere new shows up under REDIRECT with its final
  destination, so you can update the doc to point at the real page.
- **Groups, not a wall of text:** OK / REDIRECT / BROKEN (4xx–5xx) /
  UNREACHABLE (DNS, timeout, TLS, connection refused).

## Options

| Flag | What it does |
|---|---|
| `--timeout SECONDS` | per-link timeout (default: 10) |
| `--show-ok` | also list the healthy links |

## What it deliberately does not do

- It does not crawl pages or follow links *inside* a page — it checks the
  list you give it, nothing more.
- It does not judge content: a 200 that lands on the wrong page is a
  human's call. The redirect report is there to help you spot those.

## Exit codes (built for CI and cron)

- `0` — every link OK (redirects alone do not fail the run)
- `1` — broken or unreachable links found
- `2` — usage or file error

MIT licensed. Python 3.8+, no dependencies.
