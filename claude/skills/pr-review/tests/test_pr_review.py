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


def test_an_unapproved_earlier_review_of_the_same_head_keeps_the_verdict_at_comment():
    assert pr.build_review([], {}, "ok")[2] == "APPROVE"
    assert pr.build_review([], {}, "ok", open_review_at_head=True)[2] == "COMMENT"


@pytest.mark.parametrize(
    "reviews,expected",
    [
        ([], False),
        ([{"state": "COMMENTED", "at_head": False}], False),
        ([{"state": "COMMENTED", "at_head": True}], True),
        ([{"state": "CHANGES_REQUESTED", "at_head": True}], True),
        ([{"state": "COMMENTED", "at_head": True}, {"state": "APPROVED", "at_head": True}], False),
    ],
)
def test_open_at_head(reviews, expected):
    assert pr.open_at_head(reviews) is expected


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
