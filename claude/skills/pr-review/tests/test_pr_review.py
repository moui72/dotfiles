"""Tests for the pure parts of pr_review.py. Run: python3 -m pytest claude/skills/pr-review/tests"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import pr_review as pr  # noqa: E402

DIFF = """\
diff --git a/src/pager.ts b/src/pager.ts
index 111..222 100644
--- a/src/pager.ts
+++ b/src/pager.ts
@@ -10,4 +10,5 @@ export function page() {
 const a = 1;
-const b = 2;
+const b = 3;
+const c = 4;
 return a;
@@ -40,3 +41,3 @@ function other() {
 x();
-y();
+z();
 done();
diff --git a/old.txt b/old.txt
deleted file mode 100644
--- a/old.txt
+++ /dev/null
@@ -1,2 +0,0 @@
-gone
-gone too
diff --git a/docs/+++ notes.md b/docs/new.md
new file mode 100644
--- /dev/null
+++ b/docs/new.md
@@ -0,0 +1,2 @@
+# Title
++++ not a header
"""


def test_parse_diff_maps_right_side_lines_to_hunks():
    files = pr.parse_diff(DIFF)
    assert set(files) == {"src/pager.ts", "docs/new.md"}
    assert files["src/pager.ts"] == {10: 0, 11: 0, 12: 0, 13: 0, 41: 1, 42: 1, 43: 1}
    assert sorted(files["docs/new.md"]) == [1, 2]


@pytest.mark.parametrize(
    "finding, expected",
    [
        ({"path": "src/pager.ts", "line": 11}, None),
        ({"path": "src/pager.ts", "line": 12, "start_line": 11}, None),
        ({"path": "src/pager.ts", "line": 30}, "not in a diff hunk"),
        ({"path": "src/util.ts", "line": 300}, "not in the diff"),
        ({"path": "src/pager.ts", "line": 41, "start_line": 13}, "inside one diff hunk"),
        ({"path": "src/pager.ts"}, "no path or line"),
    ],
)
def test_anchor_problem(finding, expected):
    problem = pr.anchor_problem(finding, pr.parse_diff(DIFF))
    assert problem is None if expected is None else expected in problem


def test_build_review_prefixes_suggests_and_approves_when_only_small_findings():
    findings = [
        {"path": "src/pager.ts", "line": 11, "severity": "nit", "body": "Name is vague.", "replacement": "const pageSize = 3;"},
        {"path": "src/pager.ts", "line": 12, "start_line": 11, "severity": "minor", "body": "Use the helper."},
    ]
    comments, body, verdict, unanchored = pr.build_review(findings, pr.parse_diff(DIFF), "Looks good.")
    assert verdict == "APPROVE"
    assert unanchored == []
    assert body == "Looks good."
    assert comments[0]["body"] == "nit: Name is vague.\n```suggestion\nconst pageSize = 3;\n```"
    assert comments[1]["body"] == "minor: Use the helper."
    assert comments[1]["start_line"] == 11 and comments[1]["start_side"] == "RIGHT"
    assert "start_line" not in comments[0]


def test_build_review_comments_when_important_and_moves_unanchored_to_body():
    findings = [
        {"path": "src/pager.ts", "line": 42, "severity": "important", "body": "Off by one."},
        {"path": "src/pager.ts", "line": 200, "severity": "minor", "body": "Stale doc."},
    ]
    comments, body, verdict, unanchored = pr.build_review(findings, pr.parse_diff(DIFF), "Summary.")
    assert verdict == "COMMENT"
    assert comments[0]["body"] == "Off by one."
    assert len(unanchored) == 1
    assert body == "Summary.\n\n- `src/pager.ts:200`: minor: Stale doc."


def test_no_findings_approves():
    assert pr.build_review([], {}, "Clean.")[2] == "APPROVE"


def test_suggestion_fence_outgrows_backticks_in_the_code():
    f = {"severity": "important", "body": "Fix the example.", "replacement": "```js\nx\n```"}
    assert pr.comment_body(f) == "Fix the example.\n````suggestion\n```js\nx\n```\n````"


def test_bad_severity_is_rejected():
    with pytest.raises(pr.Fail):
        pr.build_review([{"path": "a", "line": 1, "severity": "blocking", "body": "x"}], {}, "s")


def test_empty_replacement_suggests_deleting_the_lines():
    f = {"severity": "nit", "body": "Dead code.", "replacement": ""}
    assert pr.comment_body(f) == "nit: Dead code.\n```suggestion\n```"


def test_bad_input_answers_in_json(tmp_path, capsys):
    (tmp_path / "state.json").write_text('{"own": false, "work": "%s"}' % tmp_path)
    assert pr.main(["draft", str(tmp_path), "--findings", str(tmp_path / "missing.json"), "--summary", "s"]) == 1
    assert "error" in capsys.readouterr().out


def test_an_open_earlier_review_keeps_the_verdict_at_comment():
    assert pr.build_review([], {}, "ok")[2] == "APPROVE"
    assert pr.build_review([], {}, "ok", open_review=True)[2] == "COMMENT"


@pytest.mark.parametrize(
    "reviews,expected",
    [
        ([], False),
        ([{"state": "COMMENTED", "at_head": False}], False),
        ([{"state": "COMMENTED", "at_head": True}], True),
        ([{"state": "COMMENTED", "at_head": True}, {"state": "APPROVED", "at_head": True}], False),
        # A request for changes stands at any commit until the user approves.
        ([{"state": "CHANGES_REQUESTED", "at_head": False}], True),
        ([{"state": "CHANGES_REQUESTED", "at_head": False}, {"state": "COMMENTED", "at_head": False}], True),
        ([{"state": "CHANGES_REQUESTED", "at_head": False}, {"state": "APPROVED", "at_head": False}], False),
    ],
)
def test_open_review_reason(reviews, expected):
    assert bool(pr.open_review_reason(reviews)) is expected


def test_setup_archives_findings_left_by_an_earlier_run(tmp_path):
    (tmp_path / "findings.json").write_text("[]")
    archived = pr.archive_findings(tmp_path)
    assert archived and Path(archived).read_text() == "[]"
    assert not (tmp_path / "findings.json").exists()
    assert pr.archive_findings(tmp_path) is None


def test_draft_refuses_findings_older_than_setup(tmp_path, capsys):
    import json, os
    state = {"work": str(tmp_path), "own": False, "setup_at": 2_000_000_000}
    (tmp_path / "state.json").write_text(json.dumps(state))
    findings = tmp_path / "findings.json"
    findings.write_text("[]")
    os.utime(findings, (1_000_000_000, 1_000_000_000))
    assert pr.main(["draft", str(tmp_path), "--findings", str(findings), "--summary", "s"]) == 1
    assert "older than this run's setup" in json.loads(capsys.readouterr().out)["error"]


def test_a_form_feed_inside_a_line_does_not_end_the_hunk():
    diff = "diff --git a/f b/f\n--- a/f\n+++ b/f\n@@ -1,2 +1,3 @@\n one\n+two\x0cstill two\n three\n"
    assert set(pr.parse_diff(diff)["f"]) == {1, 2, 3}


def test_a_repeated_setup_keeps_the_draft_but_not_the_rounds():
    old = {"review_id": 7, "verdict": "APPROVE", "review_comments": 3, "round": 5, "round_base": "abc"}
    assert pr.carried_over(old) == {"review_id": 7, "verdict": "APPROVE", "review_comments": 3}


def test_a_deleted_account_does_not_break_setup():
    assert pr.login({"user": None}) == "ghost"
    assert pr.login({"user": {"login": "bill"}}) == "bill"


class FakeGitHub:
    """Stands in for `gh`: records every call, answers from canned data."""

    def __init__(self, head="aaa", pending=(), review_comments=()):
        self.head, self.pending, self.review_comments = head, list(pending), list(review_comments)
        self.calls = []

    def run(self, cmd, cwd=None, check=True, stdin=None):
        self.calls.append(cmd)
        out = self.head if "headRefOid" in cmd else ""
        return type("Proc", (), {"stdout": out, "stderr": "", "returncode": 0})()

    def gh_json(self, args, cwd=None, stdin=None):
        self.calls.append(["gh", *args])
        path = args[1]
        if path.endswith("/reviews") and "POST" not in args:
            return [[{"id": i, "state": "PENDING", "body": ""} for i in self.pending]]
        if path.endswith("/comments"):
            return [self.review_comments]
        return {"id": 99, "state": "PENDING" if path.endswith("/reviews") else "APPROVED", "html_url": "u"}

    def did(self, *words):
        return any(all(w in " ".join(c) for w in words) for c in self.calls)


@pytest.fixture
def work(tmp_path, monkeypatch):
    import json

    def make(gh, **state):
        base = {"work": str(tmp_path), "own": False, "repo": "o/r", "number": 1, "url": "u", "head_sha": "aaa",
                "review_id": None, "verdict": "APPROVE", "setup_at": 0}
        (tmp_path / "state.json").write_text(json.dumps({**base, **state}))
        (tmp_path / "pr.diff").write_text("")
        (tmp_path / "findings.json").write_text("[]")
        monkeypatch.setattr(pr, "run", gh.run)
        monkeypatch.setattr(pr, "gh_json", gh.gh_json)
        return tmp_path

    return make


def draft(work, *extra):
    return pr.main(["draft", str(work), "--findings", str(work / "findings.json"), "--summary", "s", *extra])


def state_of(work):
    import json
    return json.loads((work / "state.json").read_text())


def test_submit_refuses_when_the_pr_has_moved_on(work, capsys):
    gh = FakeGitHub(head="bbb")
    w = work(gh, review_id=5)
    assert pr.main(["submit", str(w)]) == 1
    assert not gh.did("events")
    assert state_of(w)["review_id"] == 5
    assert pr.main(["submit", str(w), "--allow-stale", "--event", "COMMENT"]) == 0
    assert gh.did("events", "event=COMMENT")


def test_draft_refuses_when_the_pr_has_moved_on(work):
    gh = FakeGitHub(head="bbb")
    assert draft(work(gh)) == 1
    assert not gh.did("POST")


def test_draft_leaves_a_pending_review_it_did_not_create(work):
    gh = FakeGitHub(pending=[4])
    w = work(gh)
    assert draft(w) == 1
    assert not gh.did("DELETE") and not gh.did("POST")
    assert draft(w, "--replace-pending") == 0
    assert (w / "replaced-review-4.json").exists() and gh.did("DELETE", "reviews/4")


def test_draft_replaces_its_own_draft_after_copying_it(work):
    gh = FakeGitHub(pending=[5], review_comments=[{"body": "a"}])
    w = work(gh, review_id=5, review_comments=1)
    assert draft(w) == 0
    assert (w / "replaced-review-5.json").exists() and gh.did("DELETE", "reviews/5")
    assert state_of(w)["review_id"] == 99 and state_of(w)["review_comments"] == 0


def test_draft_keeps_its_own_draft_once_the_user_has_added_comments(work):
    gh = FakeGitHub(pending=[5], review_comments=[{"body": "a"}, {"body": "added by hand"}])
    w = work(gh, review_id=5, review_comments=1)
    assert draft(w) == 1
    assert not gh.did("DELETE")
