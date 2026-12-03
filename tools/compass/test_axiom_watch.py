"""Offline tests for axiom_watch.py (no network). Run: python -m pytest -q test_axiom_watch.py"""
import datetime as dt
import hashlib
import io
import json
import sys
import tarfile
import urllib.error
import urllib.request
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import axiom_watch as W  # noqa: E402

PIN = "a" * 40
HEAD = "b" * 40
TOKEN = "ghp_" + "A" * 36


def tar_gz(files, extra=None):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
        for info in extra or []:
            tf.addfile(info)
    return buf.getvalue()


def meta(repo="AxiomMath/Weil", **kw):
    base = {"full_name": repo, "default_branch": "main", "size": 100, "pushed_at": "2026-12-01T00:00:00Z",
            "archived": False, "disabled": False, "private": False, "license": {"spdx_id": "Apache-2.0"}}
    base.update(kw)
    return base


def commit(sha=HEAD):
    return {"sha": sha, "commit": {"committer": {"date": "2026-12-01T00:00:00Z"}, "message": "m"}}


class FakeHttp:
    """Stands in for W.Http: GET-only, records every request, never touches the network."""

    def __init__(self, routes=None, tarballs=None):
        self.routes, self.tarballs, self.requests = routes or {}, tarballs or {}, []

    def json(self, path):
        self.requests.append(("json", path))
        value = self.routes.get(path)
        if value is None:
            raise W.WatchError(f"GET {path} failed (404)")
        return value

    def tarball(self, repo, sha, cap_bytes):
        self.requests.append(("tar", repo, sha, cap_bytes))
        if (repo, sha) not in self.tarballs:
            raise W.WatchError("GET tarball failed (404)")
        return self.tarballs[(repo, sha)]


def pin(repo="AxiomMath/Weil", sha=PIN, scan=True, claimed=("sorry", "native_decide", "axiom")):
    return {"repo": repo, "pinned_sha": sha, "scan": scan, "claimed_zero": list(claimed), "pin_source": "test"}


def routes_for(repo="AxiomMath/Weil", head=HEAD, **meta_kw):
    return {f"/repos/{repo}": meta(repo, **meta_kw), f"/repos/{repo}/commits/main": commit(head)}


NOW = dt.datetime(2026, 12, 3, tzinfo=dt.timezone.utc)


# ---- strip / scan ---------------------------------------------------------------------------------------------

def test_strip_ignores_comments_strings_and_chars_but_counts_code():
    src = ("/- block sorry /- nested sorry -/ still comment sorry -/\n"
           "theorem a : True := by sorry -- trailing sorry\n"
           'def s := "sorry native_decide axiom x"\n'
           "def c := '\"'\n"
           "axiom foo : False\n"
           "private noncomputable axiom bar : True\n"
           "@[simp] axiom baz : True\n"
           "-- axiom nope : True\n"
           "theorem b := sorryAx _\n"
           "theorem c := by native_decide\n"
           "/-- docstring sorry -/ theorem d : True := by\n  sorry\n")
    got = W.scan_text(src)
    assert (got["sorry"], got["native_decide"], got["axiom"]) == (2, 1, 3)


def test_unterminated_comment_and_string_do_not_hang_or_count():
    assert W.scan_text("/- never closed sorry")["sorry"] == 0
    assert W.scan_text('def s := "never closed sorry')["sorry"] == 0
    assert W.scan_text("theorem a := sorry")["sorry"] == 1


def test_scan_tarball_counts_only_lean_regular_files_and_names_sorry_files():
    link = tarfile.TarInfo("repo-x/Link.lean")
    link.type = tarfile.SYMTYPE
    link.linkname = "A.lean"
    data = tar_gz({"repo-x/Weil/A.lean": "theorem a := sorry\n", "repo-x/Weil/B.lean": "theorem b := trivial\n",
                   "repo-x/README.md": "sorry sorry"}, extra=[link])
    got = W.scan_tarball(data)
    assert (got["lean_files"], got["sorry"], got["axiom_decl"]) == (2, 1, 0)
    assert got["first_files_with_sorry"] == ["Weil/A.lean"]
    assert got["textual_scan_only"] is True


def test_scan_tarball_skips_oversize_members_and_rejects_garbage(monkeypatch):
    monkeypatch.setattr(W, "MAX_MEMBER_BYTES", 10)
    got = W.scan_tarball(tar_gz({"r/Big.lean": "theorem a := sorry sorry sorry\n", "r/Ok.lean": "a\n"}))
    assert got["oversize_files_skipped"] == 1 and got["lean_files"] == 1 and got["sorry"] == 0
    with pytest.raises(W.WatchError, match="unreadable"):
        W.scan_tarball(b"not a tarball")


def test_scan_tarball_enforces_the_uncompressed_cap(monkeypatch):
    monkeypatch.setattr(W, "MAX_UNCOMPRESSED_BYTES", 5)
    with pytest.raises(W.WatchError, match="cap"):
        W.scan_tarball(tar_gz({"r/A.lean": "0123456789"}))


# ---- pins ----------------------------------------------------------------------------------------------------

def write_pins(tmp_path, repos, schema=W.PINS_SCHEMA):
    path = tmp_path / "pins.json"
    path.write_text(json.dumps({"schema": schema, "repos": repos}))
    return path


def test_shipped_pins_file_is_valid_and_pins_weil_at_the_audited_sha():
    pins = {p["repo"]: p for p in W.load_pins(W.DEFAULT_PINS)}
    assert set(pins) == {"AxiomMath/Weil", "AxiomMath/Stacks", "AxiomMath/axiom-lean-engine"}
    assert pins["AxiomMath/Weil"]["pinned_sha"].startswith("27cdb20")
    assert pins["AxiomMath/Stacks"]["pinned_sha"] is None  # no pin in the evidence: never invented


@pytest.mark.parametrize("repos, message", [
    ([{"repo": "evil/Weil", "pinned_sha": None}], "AxiomMath"),
    ([{"repo": "AxiomMath/../x", "pinned_sha": None}], "AxiomMath"),
    ([{"repo": "AxiomMath/Weil", "pinned_sha": "27cdb20"}], "40-hex"),
    ([{"repo": "AxiomMath/Weil", "pinned_sha": "A" * 40}], "40-hex"),
    ([{"repo": "AxiomMath/Weil", "pinned_sha": None, "claimed_zero": ["sorryAx"]}], "claimed_zero"),
    ([{"repo": "AxiomMath/Weil", "pinned_sha": None}, {"repo": "AxiomMath/Weil", "pinned_sha": None}], "duplicate"),
    ([], "non-empty"),
])
def test_bad_pins_are_refused(tmp_path, repos, message):
    with pytest.raises(W.WatchError, match=message):
        W.load_pins(write_pins(tmp_path, repos))


def test_wrong_schema_is_refused(tmp_path):
    with pytest.raises(W.WatchError, match="schema"):
        W.load_pins(write_pins(tmp_path, [{"repo": "AxiomMath/Weil", "pinned_sha": None}], schema="other"))


# ---- observation ---------------------------------------------------------------------------------------------

def test_unpinned_repo_is_observed_not_compared():
    http = FakeHttp(routes_for(), {("AxiomMath/Weil", HEAD): tar_gz({"r/A.lean": "theorem a := trivial\n"})})
    report = W.build_report(http, [pin(sha=None)], 64, NOW)
    row = report["repos"][0]
    assert row["state"] == "OBSERVED" and row["drift"] == {"status": "UNPINNED"}
    assert [f["code"] for f in report["findings"]] == ["PIN_MISSING"]
    assert not any(r[0] == "json" and "compare" in r[1] for r in http.requests)
    assert row["reproduction"].startswith("NOT_ATTEMPTED")


def test_head_at_pin_scans_once_and_does_not_call_compare():
    http = FakeHttp(routes_for(head=PIN), {("AxiomMath/Weil", PIN): tar_gz({"r/A.lean": "theorem a := trivial\n"})})
    report = W.build_report(http, [pin()], 64, NOW)
    assert report["repos"][0]["drift"] == {"status": "AT_PIN", "ahead_by": 0}
    assert report["findings"] == []
    assert [r for r in http.requests if r[0] == "tar"] == [("tar", "AxiomMath/Weil", PIN, 64 * 1024 * 1024)]
    assert not any(r[0] == "json" and "compare" in r[1] for r in http.requests)


def test_head_past_pin_reports_commits_and_changed_lean_files_without_claiming_statement_diff():
    routes = routes_for()
    routes[f"/repos/AxiomMath/Weil/compare/{PIN}...{HEAD}"] = {
        "status": "ahead", "ahead_by": 3, "behind_by": 0,
        "files": [{"filename": "Weil/A.lean"}, {"filename": "README.md"}],
        "commits": [{"commit": {"message": "fix @carlota | evil\nbody"}}]}
    tars = {("AxiomMath/Weil", PIN): tar_gz({"r/A.lean": "a\n"}), ("AxiomMath/Weil", HEAD): tar_gz({"r/A.lean": "a\n"})}
    report = W.build_report(FakeHttp(routes, tars), [pin()], 64, NOW)
    drift = report["repos"][0]["drift"]
    assert drift["status"] == "DRIFTED" and drift["ahead_by"] == 3
    assert drift["changed_lean_files_listed"] == 1 and drift["statement_diff"].startswith("NOT_MEASURED")
    headline = drift["commit_headlines"][0]
    assert "@" not in headline and "|" not in headline and "\n" not in headline
    assert [f["code"] for f in report["findings"]] == ["HEAD_MOVED_PAST_PIN"]
    assert report["findings"][0]["severity"] == "DRIFT"


def test_unresolvable_pin_is_a_drift_finding_and_only_head_is_scanned():
    http = FakeHttp(routes_for(), {("AxiomMath/Weil", HEAD): tar_gz({"r/A.lean": "a\n"})})
    report = W.build_report(http, [pin()], 64, NOW)
    assert report["repos"][0]["drift"] == {"status": "PIN_UNRESOLVABLE"}
    assert "PIN_UNRESOLVABLE" in [f["code"] for f in report["findings"]]
    assert [r[2] for r in http.requests if r[0] == "tar"] == [HEAD]


def test_claimed_zero_contradiction_is_a_regression_finding():
    http = FakeHttp(routes_for(head=PIN), {("AxiomMath/Weil", PIN): tar_gz({"r/A.lean": "theorem a := sorry\n"})})
    report = W.build_report(http, [pin()], 64, NOW)
    found = [f for f in report["findings"] if f["code"] == "CLAIMED_ZERO_CONTRADICTED"]
    assert len(found) == 1 and found[0]["severity"] == "REGRESSION" and "`sorry`" in found[0]["detail"]


def test_unclaimed_keywords_are_not_findings():
    http = FakeHttp(routes_for(head=PIN), {("AxiomMath/Weil", PIN): tar_gz({"r/A.lean": "theorem a := sorry\n"})})
    report = W.build_report(http, [pin(claimed=())], 64, NOW)
    assert report["findings"] == []
    assert report["repos"][0]["scan"]["head"]["sorry"] == 1


def test_scan_over_the_size_cap_is_skipped_loudly_and_never_downloaded():
    http = FakeHttp(routes_for("AxiomMath/Stacks", size=392993))
    report = W.build_report(http, [pin("AxiomMath/Stacks", sha=None, claimed=())], 64, NOW)
    scan = report["repos"][0]["scan"]
    assert scan["status"] == "SCAN_SKIPPED" and "392993" in scan["reason"]
    assert "SCAN_SKIPPED" in [f["code"] for f in report["findings"]]
    assert not any(r[0] == "tar" for r in http.requests)
    assert report["coverage"] == ["AxiomMath/Stacks: SCAN_SKIPPED"]


def test_scan_disabled_in_pins_downloads_nothing():
    http = FakeHttp(routes_for(head=PIN))
    report = W.build_report(http, [pin(scan=False)], 64, NOW)
    assert report["repos"][0]["scan"]["status"] == "SCAN_DISABLED_BY_PINS"
    assert not any(r[0] == "tar" for r in http.requests)


def test_download_failure_is_unavailable_not_a_pass():
    http = FakeHttp(routes_for(head=PIN))
    report = W.build_report(http, [pin()], 64, NOW)
    assert report["repos"][0]["scan"]["head"]["status"] == "SCAN_UNAVAILABLE"
    assert [f["severity"] for f in report["findings"]] == ["UNAVAILABLE"]


def test_rename_archive_and_private_flags_are_reported():
    http = FakeHttp(routes_for(full_name="AxiomMath/WeilRenamed", archived=True, private=True), {})
    report = W.build_report(http, [pin(sha=None, scan=False)], 64, NOW)
    codes = {f["code"] for f in report["findings"]}
    assert {"REPO_RENAMED", "REPO_ARCHIVED", "REPO_NOT_PUBLIC", "PIN_MISSING"} <= codes


def test_missing_repo_is_unavailable():
    report = W.build_report(FakeHttp(), [pin()], 64, NOW)
    assert report["repos"][0]["state"] == "UNAVAILABLE"
    assert report["findings"][0]["code"] == "REPO_UNAVAILABLE"


def test_report_receipt_hash_reproduces_and_is_unsigned_honest():
    http = FakeHttp(routes_for(head=PIN), {("AxiomMath/Weil", PIN): tar_gz({"r/A.lean": "a\n"})})
    report = W.build_report(http, [pin()], 64, NOW)
    assert report["state"] == "UNSIGNED_HONEST" and report["read_only"] is True
    body = {k: v for k, v in report.items() if k != "receipt_sha256"}
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    assert report["receipt_sha256"] == hashlib.sha256(canonical.encode()).hexdigest()
    assert report["scope"]["lean_build_reproduction"] == "NOT_ATTEMPTED"


def test_posture_note_states_the_limits_and_lists_findings():
    http = FakeHttp(routes_for(head=PIN), {("AxiomMath/Weil", PIN): tar_gz({"r/A.lean": "theorem a := sorry\n"})})
    text = W.render_posture(W.build_report(http, [pin()], 64, NOW))
    assert "NOT_ATTEMPTED" in text and "not a kernel check" in text and "pending human review" in text
    assert "CLAIMED_ZERO_CONTRADICTED" in text and "| AxiomMath/Weil |" in text


# ---- CLI -----------------------------------------------------------------------------------------------------

def run_main(monkeypatch, tmp_path, http, *argv, pins=None):
    pins_path = write_pins(tmp_path, pins or [{"repo": "AxiomMath/Weil", "pinned_sha": PIN, "claimed_zero": ["sorry"]}])
    monkeypatch.setattr(W, "Http", lambda token=None, timeout=30: http)
    out = tmp_path / "out"
    code = W.main(["--pins", str(pins_path), "--out", str(out), *argv])
    return code, out


def test_cli_writes_report_and_posture_and_is_report_only_by_default(monkeypatch, tmp_path, capsys):
    http = FakeHttp(routes_for(head=PIN), {("AxiomMath/Weil", PIN): tar_gz({"r/A.lean": "theorem a := sorry\n"})})
    code, out = run_main(monkeypatch, tmp_path, http)
    assert code == 0  # a REGRESSION finding does not fail the nightly unless asked
    assert json.loads((out / "axiom_watch_report.json").read_text())["findings"][0]["severity"] == "REGRESSION"
    assert "AxiomMath watch posture" in (out / "AXIOM_WATCH_POSTURE.md").read_text()
    assert "AxiomMath watch posture" in capsys.readouterr().out


@pytest.mark.parametrize("fail_on, expected", [("none", 0), ("drift", 1), ("regression", 1)])
def test_cli_fail_on_thresholds_for_a_regression(monkeypatch, tmp_path, fail_on, expected):
    http = FakeHttp(routes_for(head=PIN), {("AxiomMath/Weil", PIN): tar_gz({"r/A.lean": "theorem a := sorry\n"})})
    assert run_main(monkeypatch, tmp_path, http, "--fail-on", fail_on)[0] == expected


def test_cli_fail_on_regression_ignores_plain_drift(monkeypatch, tmp_path):
    routes = routes_for()
    routes[f"/repos/AxiomMath/Weil/compare/{PIN}...{HEAD}"] = {"status": "ahead", "ahead_by": 1, "files": []}
    tars = {("AxiomMath/Weil", PIN): tar_gz({"r/A.lean": "a\n"}), ("AxiomMath/Weil", HEAD): tar_gz({"r/A.lean": "a\n"})}
    assert run_main(monkeypatch, tmp_path, FakeHttp(routes, tars), "--fail-on", "regression")[0] == 0
    assert run_main(monkeypatch, tmp_path, FakeHttp(routes, tars), "--fail-on", "drift")[0] == 1


def test_cli_exits_2_when_nothing_can_be_observed_or_pins_are_bad(monkeypatch, tmp_path):
    assert run_main(monkeypatch, tmp_path, FakeHttp())[0] == 2
    bad = tmp_path / "bad.json"
    bad.write_text("{}")
    assert W.main(["--pins", str(bad), "--out", str(tmp_path / "o")]) == 2


# ---- the real HTTP client: GET only, token only to api.github.com ----------------------------------------------

class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_http_is_get_only_and_sends_the_token_only_to_the_api(monkeypatch):
    seen = []

    def fake_urlopen(request, timeout):
        seen.append(request)
        return _Resp(b"{}" if request.full_url.startswith(W.API) else tar_gz({"r/A.lean": "a\n"}))

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    http = W.Http(TOKEN, sleep=lambda s: None)
    assert http.json("/repos/AxiomMath/Weil") == {}
    assert http.tarball("AxiomMath/Weil", PIN, 1 << 20)
    api, code = seen
    assert api.get_method() == "GET" and code.get_method() == "GET" and api.data is None and code.data is None
    assert api.headers["Authorization"] == "Bearer " + TOKEN
    assert "Authorization" not in code.headers and code.full_url.startswith(W.CODELOAD + "/AxiomMath/Weil/tar.gz/")


def test_http_download_cap_and_retry_and_error_redaction(monkeypatch):
    monkeypatch.setattr(urllib.request, "urlopen", lambda r, timeout: _Resp(b"x" * 100))
    with pytest.raises(W.WatchError, match="download cap"):
        W.Http(sleep=lambda s: None).tarball("AxiomMath/Weil", PIN, 10)

    calls = []

    def flaky(request, timeout):
        calls.append(1)
        raise urllib.error.HTTPError(request.full_url + "?access_token=" + TOKEN, 503, "x", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", flaky)
    with pytest.raises(W.WatchError) as err:
        W.Http(TOKEN, retries=3, sleep=lambda s: None).json("/repos/AxiomMath/Weil")
    assert len(calls) == 3 and TOKEN not in str(err.value) and "503" in str(err.value)

    calls.clear()

    def missing(request, timeout):
        calls.append(1)
        raise urllib.error.HTTPError(request.full_url, 404, "x", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", missing)
    with pytest.raises(W.WatchError):
        W.Http(sleep=lambda s: None).json("/repos/AxiomMath/Nope")
    assert len(calls) == 1  # a 404 is final, not retried


def test_redact_and_sanitize_strip_credentials_and_mentions():
    assert TOKEN not in W.redact(f"failed with {TOKEN}")
    assert W.sanitize("a|b\n@someone\x00x") == "a/b (at)someone x"
