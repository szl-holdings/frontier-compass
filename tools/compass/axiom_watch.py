#!/usr/bin/env python3
"""
SZL AXIOM WATCH v1: read-only nightly watch of the public AxiomMath Lean repositories at pinned commits.

Why: the 2026-11-15 AxiomMath audit recommended pointing the compass at AxiomMath/Weil, AxiomMath/Stacks and
AxiomMath/axiom-lean-engine and tracking commits, sorry count, axiom drift and statement changes against pinned
shas (Weil: 27cdb20...). This is that watch, and nothing more.

What it does (public GitHub data only; GET requests only; nothing is published, filed, commented or pushed):
  1. observes each watched repo: default-branch HEAD, pushed_at, archived/renamed/private flags, license;
  2. compares HEAD with the pinned sha (commits ahead, changed .lean files) when a pin is set;
  3. TEXTUAL-SCANS the .lean sources at the pin and at HEAD (comments and strings stripped) for `sorry`,
     `native_decide` and `axiom` declarations, within explicit size caps (a repo over the cap is reported as
     SCAN_SKIPPED, never silently truncated);
  4. writes axiom_watch_report.json and AXIOM_WATCH_POSTURE.md.

What it does NOT do: it never builds Lean, never runs `#print axioms`, never verifies a statement against the
literature, and never changes a LIVE / MEASURED / publication_eligible label. Local reproduction at the pinned sha
is reported as NOT_ATTEMPTED. A textual scan is a drift signal, not a kernel check. Cite Axiom's own claim as
"Axiom's claim, kernel-verified, pending human review".

Stdlib only. ENV: GITHUB_TOKEN / GH_TOKEN (optional, raises the API rate limit; only ever sent to api.github.com).
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import io
import json
import os
import re
import sys
import tarfile
import time
import urllib.error
import urllib.request
from pathlib import Path

VERSION = "SZL-AXIOM-WATCH-2026-12-03.v1"
UA = f"{VERSION} (+https://github.com/szl-holdings/frontier-compass)"
API = "https://api.github.com"
CODELOAD = "https://codeload.github.com"
PINS_SCHEMA = "szl.axiom-watch-pins/v1"
DEFAULT_PINS = Path(__file__).with_name("axiom_watch_pins.json")
REPO_RE = re.compile(r"^AxiomMath/[A-Za-z0-9._-]{1,100}$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
CLAIMS = ("sorry", "native_decide", "axiom")
SEVERITY = {"INFO": 0, "UNAVAILABLE": 1, "DRIFT": 2, "REGRESSION": 3}
FAIL_ON = {"none": 99, "drift": 2, "regression": 3}
MAX_MEMBER_BYTES = 8 * 1024 * 1024
MAX_UNCOMPRESSED_BYTES = 1024 * 1024 * 1024
MAX_MEMBERS = 250_000
COMPARE_FILE_PAGE = 300
TOKEN_RE = re.compile(r"(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})")


class WatchError(RuntimeError):
    """A fetch or parse problem. The message never carries a credential."""


def redact(text: object) -> str:
    return TOKEN_RE.sub("[REDACTED]", str(text))


def sanitize(text: object, limit: int = 120) -> str:
    """One line, no control characters, no table breakers, no @-mentions (it lands in a job summary)."""
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", str(text)).replace("|", "/").replace("@", "(at)")
    return redact(cleaned.strip())[:limit]


class Http:
    """GET-only client. The token is added to api.github.com requests and nothing else."""

    def __init__(self, token: str | None = None, timeout: int = 30, retries: int = 3, sleep=time.sleep):
        self.token, self.timeout, self.retries, self.sleep = token, timeout, retries, sleep

    def _open(self, url: str, accept: str):
        headers = {"User-Agent": UA, "Accept": accept}
        if self.token and url.startswith(API + "/"):
            headers["Authorization"] = "Bearer " + self.token
        last: Exception | None = None
        for attempt in range(self.retries):
            try:
                return urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=self.timeout)
            except urllib.error.HTTPError as exc:
                last = exc
                if exc.code in (404, 410, 451):
                    break
                if exc.code not in (403, 429, 500, 502, 503, 504):
                    break
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last = exc
            self.sleep(min(2 ** attempt, 8))
        code = getattr(last, "code", None)
        raise WatchError(f"GET {url.split('?')[0]} failed ({code or type(last).__name__})")

    def json(self, path: str):
        with self._open(API + path, "application/vnd.github+json") as resp:
            try:
                return json.loads(resp.read(8 * 1024 * 1024))
            except ValueError:
                raise WatchError(f"GET {path} returned invalid JSON") from None

    def tarball(self, repo: str, sha: str, cap_bytes: int) -> bytes:
        with self._open(f"{CODELOAD}/{repo}/tar.gz/{sha}", "application/gzip") as resp:
            data = resp.read(cap_bytes + 1)
        if len(data) > cap_bytes:
            raise WatchError("tarball exceeds the download cap")
        return data


def load_pins(path: Path) -> list[dict]:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise WatchError(f"cannot read pins file: {type(exc).__name__}") from None
    if raw.get("schema") != PINS_SCHEMA or not isinstance(raw.get("repos"), list) or not raw["repos"]:
        raise WatchError(f"pins file must declare schema {PINS_SCHEMA} and a non-empty repos list")
    pins = []
    for item in raw["repos"]:
        repo, sha = item.get("repo"), item.get("pinned_sha")
        if not isinstance(repo, str) or not REPO_RE.match(repo):
            raise WatchError("every watched repo must be an AxiomMath/<name> repository")
        if sha is not None and not (isinstance(sha, str) and SHA_RE.match(sha)):
            raise WatchError(f"{repo}: pinned_sha must be a full lowercase 40-hex commit or null")
        claimed = item.get("claimed_zero", [])
        if not isinstance(claimed, list) or any(c not in CLAIMS for c in claimed):
            raise WatchError(f"{repo}: claimed_zero may only contain {list(CLAIMS)}")
        pins.append({"repo": repo, "pinned_sha": sha, "scan": bool(item.get("scan", True)),
                     "claimed_zero": claimed, "pin_source": sanitize(item.get("pin_source", ""), 240)})
    if len({p["repo"] for p in pins}) != len(pins):
        raise WatchError("duplicate repo in pins file")
    return pins


_SPEC = re.compile(r"/-|-/|--|\"|'")
_CHAR = re.compile(r"'(?:\\.|[^'\\\n])'")


def strip_lean(text: str) -> str:
    """Remove (nested) block comments, line comments, string and char literals so keyword counts see code only."""
    out: list[str] = []
    n, pos, keep, depth = len(text), 0, 0, 0
    while True:
        m = _SPEC.search(text, pos)
        if m is None:
            if depth == 0:
                out.append(text[keep:])
            break
        tok, start = m.group(), m.start()
        if depth:
            pos = m.end()
            if tok == "/-":
                depth += 1
            elif tok == "-/":
                depth -= 1
                if depth == 0:
                    keep = pos
            continue
        if tok == "/-":
            out.append(text[keep:start])
            depth, pos = 1, m.end()
        elif tok == "--":
            out.append(text[keep:start])
            end = text.find("\n", m.end())
            keep = pos = n if end == -1 else end
        elif tok == '"':
            j = m.end()
            while j < n and text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            out.append(text[keep:start])
            out.append('""')
            keep = pos = min(j + 1, n)
        elif tok == "'":
            lit = _CHAR.match(text, start)
            if lit:
                out.append(text[keep:start])
                out.append("''")
                keep = pos = lit.end()
            else:
                pos = m.end()
        else:  # stray "-/" outside a comment
            pos = m.end()
    return "".join(out)


_SORRY = re.compile(r"(?<![\w.'])sorry(?![\w'.])")
_NATIVE = re.compile(r"(?<![\w.'])native_decide(?![\w'.])")
_AXIOM = re.compile(
    r"(?m)^[ \t]*(?:@\[[^\]\n]*\][ \t]*)?(?:(?:private|protected|unsafe|noncomputable|partial)[ \t]+)*axiom[ \t]+\S"
)


def scan_text(text: str) -> dict:
    code = strip_lean(text)
    return {"sorry": len(_SORRY.findall(code)), "native_decide": len(_NATIVE.findall(code)),
            "axiom": len(_AXIOM.findall(code)), "lines": text.count("\n") + 1}


def scan_tarball(data: bytes) -> dict:
    """Textual scan of every .lean member of a gzip tarball held in memory. Nothing is written to disk."""
    totals = {"sorry": 0, "native_decide": 0, "axiom": 0, "lines": 0}
    lean_files = skipped_oversize = members = declared = 0
    with_sorry: list[str] = []
    try:
        archive = tarfile.open(fileobj=io.BytesIO(data), mode="r:gz")
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise WatchError(f"tarball unreadable ({type(exc).__name__})") from None
    with archive:
        try:
            for member in archive:
                members += 1
                declared += max(member.size, 0)
                if members > MAX_MEMBERS or declared > MAX_UNCOMPRESSED_BYTES:
                    raise WatchError("tarball exceeds the member or uncompressed-size cap")
                if not member.isreg() or not member.name.endswith(".lean"):
                    continue
                if member.size > MAX_MEMBER_BYTES:
                    skipped_oversize += 1
                    continue
                handle = archive.extractfile(member)
                if handle is None:
                    continue
                counts = scan_text(handle.read(MAX_MEMBER_BYTES).decode("utf-8", errors="replace"))
                lean_files += 1
                for key in totals:
                    totals[key] += counts[key]
                if counts["sorry"] and len(with_sorry) < 10:
                    with_sorry.append(sanitize(member.name.split("/", 1)[-1], 200))
        except (tarfile.TarError, OSError, EOFError) as exc:
            raise WatchError(f"tarball unreadable ({type(exc).__name__})") from None
    return {"lean_files": lean_files, "oversize_files_skipped": skipped_oversize,
            "first_files_with_sorry": with_sorry, "textual_scan_only": True, **totals,
            "axiom_decl": totals["axiom"]}


def _finding(findings: list, severity: str, repo: str, code: str, detail: str) -> None:
    findings.append({"severity": severity, "repo": repo, "code": code, "detail": sanitize(detail, 300)})


def _scan(http: Http, repo: str, sha: str, cap_mib: int, findings: list, label: str) -> dict:
    try:
        result = scan_tarball(http.tarball(repo, sha, cap_mib * 1024 * 1024))
    except WatchError as exc:
        _finding(findings, "UNAVAILABLE", repo, "SCAN_UNAVAILABLE", f"{label}: {exc}")
        return {"status": "SCAN_UNAVAILABLE", "reason": sanitize(exc)}
    return {"status": "SCANNED", **result}


def observe(http: Http, pin: dict, cap_mib: int, findings: list) -> dict:
    repo, pinned = pin["repo"], pin["pinned_sha"]
    row: dict = {"repo": repo, "pinned_sha": pinned, "pin_source": pin["pin_source"], "head_sha": None,
                 "state": "UNAVAILABLE"}
    try:
        meta = http.json(f"/repos/{repo}")
        branch = meta.get("default_branch") or "main"
        head = http.json(f"/repos/{repo}/commits/{branch}")
    except WatchError as exc:
        _finding(findings, "UNAVAILABLE", repo, "REPO_UNAVAILABLE", str(exc))
        return row
    head_sha = head.get("sha") if isinstance(head, dict) else None
    if not isinstance(head_sha, str) or not SHA_RE.match(head_sha):
        _finding(findings, "UNAVAILABLE", repo, "HEAD_UNRESOLVED", "default branch did not resolve to a commit")
        return row
    size_kib = meta.get("size") if isinstance(meta.get("size"), int) else None
    row.update(state="OBSERVED", full_name=sanitize(meta.get("full_name", "")), default_branch=sanitize(branch),
               head_sha=head_sha, head_date=sanitize(((head.get("commit") or {}).get("committer") or {}).get("date", "")),
               pushed_at=sanitize(meta.get("pushed_at", "")), archived=bool(meta.get("archived")),
               disabled=bool(meta.get("disabled")), private=bool(meta.get("private")), size_kib=size_kib,
               license=sanitize((meta.get("license") or {}).get("spdx_id", "")))
    if str(meta.get("full_name", "")).lower() != repo.lower():
        _finding(findings, "DRIFT", repo, "REPO_RENAMED", f"API reports {meta.get('full_name')!r}; update the pins file")
    if meta.get("archived"):
        _finding(findings, "DRIFT", repo, "REPO_ARCHIVED", "the repository is archived")
    if meta.get("private"):
        _finding(findings, "UNAVAILABLE", repo, "REPO_NOT_PUBLIC", "the repository is not public; watch is public-view only")

    if pinned is None:
        _finding(findings, "INFO", repo, "PIN_MISSING", f"no pinned_sha; observed HEAD {head_sha[:12]} (setting a pin is a founder decision)")
        row["drift"] = {"status": "UNPINNED"}
    elif pinned == head_sha:
        row["drift"] = {"status": "AT_PIN", "ahead_by": 0}
    else:
        row["drift"] = _compare(http, repo, pinned, head_sha, findings)

    cap_kib = cap_mib * 1024
    if not pin["scan"]:
        row["scan"] = {"status": "SCAN_DISABLED_BY_PINS"}
    elif size_kib is not None and size_kib > cap_kib:
        row["scan"] = {"status": "SCAN_SKIPPED", "reason": f"repo size {size_kib} KiB exceeds the {cap_kib} KiB scan cap"}
        _finding(findings, "INFO", repo, "SCAN_SKIPPED", row["scan"]["reason"])
    else:
        targets = {"head": head_sha}
        if pinned and pinned != head_sha and row["drift"].get("status") != "PIN_UNRESOLVABLE":
            targets["pinned"] = pinned
        row["scan"] = {"status": "SCANNED_AT", **{k: _scan(http, repo, sha, cap_mib, findings, k) for k, sha in targets.items()}}
        if pinned == head_sha:
            row["scan"]["pinned"] = row["scan"]["head"]
        for where in (("head",) if pinned in (None, head_sha) else ("pinned", "head")):
            observed = row["scan"].get(where) or {}
            for claim in pin["claimed_zero"]:
                if observed.get("status") == "SCANNED" and observed.get(claim, 0) > 0:
                    _finding(findings, "REGRESSION", repo, "CLAIMED_ZERO_CONTRADICTED",
                             f"{where}: textual scan found {observed[claim]} `{claim}` where zero is claimed")
    row["reproduction"] = "NOT_ATTEMPTED (read-only watch: no Lean build, no #print axioms)"
    return row


def _compare(http: Http, repo: str, pinned: str, head: str, findings: list) -> dict:
    try:
        cmp = http.json(f"/repos/{repo}/compare/{pinned}...{head}")
    except WatchError as exc:
        _finding(findings, "DRIFT", repo, "PIN_UNRESOLVABLE", f"pinned sha {pinned[:12]} is not comparable with HEAD ({exc})")
        return {"status": "PIN_UNRESOLVABLE"}
    files = cmp.get("files") if isinstance(cmp.get("files"), list) else []
    lean = [f.get("filename", "") for f in files if str(f.get("filename", "")).endswith(".lean")]
    ahead = cmp.get("ahead_by") if isinstance(cmp.get("ahead_by"), int) else None
    result = {"status": "DRIFTED", "compare_status": sanitize(cmp.get("status", "")), "ahead_by": ahead,
              "behind_by": cmp.get("behind_by") if isinstance(cmp.get("behind_by"), int) else None,
              "changed_files_listed": len(files), "changed_files_truncated": len(files) >= COMPARE_FILE_PAGE,
              "changed_lean_files_listed": len(lean), "changed_lean_files_sample": [sanitize(f, 200) for f in lean[:10]],
              "commit_headlines": [sanitize((c.get("commit") or {}).get("message", "").split("\n")[0])
                                   for c in (cmp.get("commits") or [])[:5] if isinstance(c, dict)],
              "statement_diff": "NOT_MEASURED (changed .lean files are a proxy; no statement parsing)"}
    _finding(findings, "DRIFT", repo, "HEAD_MOVED_PAST_PIN",
             f"HEAD {head[:12]} is {ahead} commit(s) past pin {pinned[:12]}; {len(lean)} .lean file(s) changed in the listed diff")
    return result


def build_report(http: Http, pins: list[dict], cap_mib: int, now: dt.datetime | None = None) -> dict:
    findings: list[dict] = []
    repos = [observe(http, pin, cap_mib, findings) for pin in pins]
    findings.sort(key=lambda f: (-SEVERITY[f["severity"]], f["repo"], f["code"]))
    report = {"version": VERSION, "generated_at": (now or dt.datetime.now(dt.timezone.utc)).isoformat(),
              "state": "UNSIGNED_HONEST", "read_only": True,
              "scope": {"source": "public GitHub API + codeload tarballs, GET only",
                        "scan_cap_mib": cap_mib, "scan_kind": "TEXTUAL (comments and strings stripped); not a kernel check",
                        "lean_build_reproduction": "NOT_ATTEMPTED",
                        "citation_rule": "Axiom's claim, kernel-verified, pending human review"},
              "repos": repos, "findings": findings,
              "coverage": [f"{r['repo']}: {r.get('scan', {}).get('status', 'NOT_OBSERVED')}" for r in repos]}
    canonical = json.dumps(report, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    report["receipt_sha256"] = hashlib.sha256(canonical.encode()).hexdigest()
    return report


def _cell(scan: dict, key: str) -> str:
    return str(scan[key]) if scan.get("status") == "SCANNED" else (scan.get("status", "n/a") if scan else "n/a")


def render_posture(report: dict) -> str:
    lines = ["# AxiomMath watch posture", "",
             f"Generated {report['generated_at']} by {report['version']}. Read-only; state `{report['state']}`; "
             f"receipt `{report['receipt_sha256'][:16]}`.", "",
             "Textual scan only (comments and strings stripped). It is a drift signal, not a kernel check. "
             "Local Lean reproduction at the pinned sha: **NOT_ATTEMPTED**. Cite Axiom's own results as "
             "\"Axiom's claim, kernel-verified, pending human review\".", "",
             "| Repo | Pin | HEAD | Drift | Scan | sorry (pin/head) | native_decide (pin/head) | axiom decl (pin/head) |",
             "|---|---|---|---|---|---|---|---|"]
    for r in report["repos"]:
        scan = r.get("scan", {})
        pin_scan, head_scan = scan.get("pinned", {}), scan.get("head", {})
        drift = r.get("drift", {})
        drift_text = drift.get("status", "n/a") + (f" (+{drift['ahead_by']})" if isinstance(drift.get("ahead_by"), int) and drift["ahead_by"] else "")
        lines.append("| {repo} | {pin} | {head} | {drift} | {scan} | {a} | {b} | {c} |".format(
            repo=r["repo"], pin=(r["pinned_sha"] or "unpinned")[:12], head=(r["head_sha"] or "n/a")[:12], drift=drift_text,
            scan=scan.get("status", "n/a"),
            a=f"{_cell(pin_scan, 'sorry')} / {_cell(head_scan, 'sorry')}",
            b=f"{_cell(pin_scan, 'native_decide')} / {_cell(head_scan, 'native_decide')}",
            c=f"{_cell(pin_scan, 'axiom')} / {_cell(head_scan, 'axiom')}"))
    lines += ["", "## Findings", ""]
    if report["findings"]:
        lines += [f"- **{f['severity']}** `{f['code']}` {f['repo']}: {f['detail']}" for f in report["findings"]]
    else:
        lines.append("- none")
    lines += ["", "## Not measured", "",
              "- `#print axioms` / Lean build reproduction at the pinned sha (NOT_ATTEMPTED).",
              "- Statement changes (changed `.lean` files are listed as a proxy only).",
              "- Anything in a repo marked SCAN_SKIPPED or SCAN_UNAVAILABLE.", ""]
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Read-only nightly watch of the public AxiomMath Lean repositories.")
    ap.add_argument("--pins", default=str(DEFAULT_PINS), help="pins file (schema %s)" % PINS_SCHEMA)
    ap.add_argument("--out", default="axiom-watch-out", help="directory for the report and posture note")
    ap.add_argument("--fail-on", choices=sorted(FAIL_ON), default="none",
                    help="exit 1 at or above this finding severity (default none: report only)")
    ap.add_argument("--max-scan-mib", type=int, default=64, help="skip the textual scan of repos larger than this")
    ap.add_argument("--timeout", type=int, default=30)
    args = ap.parse_args(argv)
    if args.max_scan_mib < 1 or args.timeout < 1:
        ap.error("--max-scan-mib and --timeout must be positive")
    try:
        pins = load_pins(Path(args.pins))
    except WatchError as exc:
        print(f"axiom-watch: {exc}", file=sys.stderr)
        return 2
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    report = build_report(Http(token, args.timeout), pins, args.max_scan_mib)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "axiom_watch_report.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    posture = render_posture(report)
    (out / "AXIOM_WATCH_POSTURE.md").write_text(posture, encoding="utf-8")
    print(posture)
    if not any(r["state"] == "OBSERVED" for r in report["repos"]):
        print("axiom-watch: no repository could be observed", file=sys.stderr)
        return 2
    worst = max((SEVERITY[f["severity"]] for f in report["findings"]), default=0)
    return 1 if worst >= FAIL_ON[args.fail_on] else 0


if __name__ == "__main__":
    sys.exit(main())
