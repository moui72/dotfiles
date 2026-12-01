#!/usr/bin/env python3
"""Deterministic half of the pr-review skill.

Subcommands (each prints one JSON document on stdout):

  setup [REF]       Resolve the PR, save its diff, prepare a checkout at its head.
  draft WORK        Turn accepted findings into a GitHub review (pending by default).
  submit WORK       Submit the pending review this tool created.
  discard WORK      Delete the pending review this tool created.
  round WORK        Own-PR loop: save the diff of the fix commits, count the round.
  cleanup WORK      Remove the checkout this tool created.

Standard library only. Talks to GitHub through `gh`.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

MAX_ROUNDS = 5
# Above this many diff lines, reviewers read the diff themselves instead of
# inheriting it from the dispatcher's context.
FORK_MAX_DIFF_LINES = 2500
PREFIX = {"important": "", "minor": "minor: ", "nit": "nit: "}
PR_FIELDS = "number,url,title,body,state,isDraft,author,baseRefName,headRefName,headRefOid"


# git options that authenticate HTTPS to github.com with gh's token.
GH_HTTPS = ["-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential"]


class Fail(Exception):
    """An expected failure, reported as {"error": ...} with exit code 1."""


def run(cmd, cwd=None, check=True, stdin=None):
    proc = subprocess.run(cmd, cwd=cwd, input=stdin, capture_output=True, text=True)
    if check and proc.returncode != 0:
        raise Fail(f"{' '.join(cmd)}: {proc.stderr.strip() or proc.stdout.strip()}")
    return proc


def emit(doc):
    print(json.dumps(doc, indent=2))


# --------------------------------------------------------------------- state

def load_state(work):
    path = Path(work) / "state.json"
    if not path.exists():
        raise Fail(f"no state.json in {work}; run setup first")
    return json.loads(path.read_text())


def save_state(state):
    (Path(state["work"]) / "state.json").write_text(json.dumps(state, indent=2))


# ---------------------------------------------------------------------- diff

HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def parse_diff(text):
    """Map each file to {new-file line number: hunk index} for commentable lines.

    GitHub accepts a RIGHT-side review comment only on a line that appears in
    a hunk as an added or context line.
    """
    files = {}
    path = None
    lines = None
    hunk = -1
    new_line = 0
    in_hunk = False
    for raw in text.removesuffix("\n").split("\n"):
        if raw.startswith("diff --git "):
            path, in_hunk = None, False
        elif not in_hunk and raw.startswith("+++ "):
            target = raw[4:].strip()
            if target == "/dev/null":
                path = None
            else:
                path = target[2:] if target.startswith("b/") else target
                lines = files.setdefault(path, {})
        elif (m := HUNK.match(raw)) and path is not None:
            hunk += 1
            new_line = int(m.group(1))
            in_hunk = True
        elif in_hunk and path is not None:
            if raw.startswith("+") or raw.startswith(" ") or raw == "":
                lines[new_line] = hunk
                new_line += 1
            elif raw.startswith("-") or raw.startswith("\\"):
                pass
            else:
                in_hunk = False
    return files


def anchor_problem(finding, files):
    """Return why a finding cannot be an inline comment, or None if it can."""
    path, line = finding.get("path"), finding.get("line")
    if not path or not isinstance(line, int):
        return "no path or line"
    lines = files.get(path)
    if lines is None:
        return "file is not in the diff"
    if line not in lines:
        return f"line {line} is not in a diff hunk"
    start = finding.get("start_line")
    if start is not None and start != line:
        if not isinstance(start, int) or start > line:
            return "start_line must be an integer no greater than line"
        if start not in lines or lines[start] != lines[line]:
            return f"lines {start}-{line} do not sit inside one diff hunk"
    return None


def fence_for(code):
    longest = max((len(m) for m in re.findall(r"`+", code)), default=0)
    return "`" * max(3, longest + 1)


def comment_body(finding):
    body = PREFIX[finding["severity"]] + finding["body"].strip()
    replacement = finding.get("replacement")
    if replacement is not None:
        fence = fence_for(replacement)
        code = replacement.rstrip("\n")
        body += f"\n{fence}suggestion\n" + (code + "\n" if code else "") + fence
    return body


def build_review(findings, files, summary, open_review=False):
    """Split findings into inline comments and body notes; pick the verdict.

    `open_review`: an earlier review by the user still stands unapproved (see
    open_review_reason). Approving now would bury what it raised, so the
    verdict stays COMMENT whatever the new findings are.
    """
    comments, unanchored = [], []
    if not isinstance(findings, list):
        raise Fail("findings must be a JSON array")
    for f in findings:
        if not isinstance(f, dict) or f.get("severity") not in PREFIX:
            raise Fail(f"severity must be one of {sorted(PREFIX)}: {f}")
        if not f.get("body"):
            raise Fail(f"finding has no body: {f}")
        problem = anchor_problem(f, files)
        if problem:
            where = f.get("path", "?")
            if isinstance(f.get("line"), int):
                where += f":{f['line']}"
            text = f"- `{where}`: {PREFIX[f['severity']]}{f['body'].strip()}"
            if f.get("replacement") is not None:
                fence = fence_for(f["replacement"])
                text += f"\n  {fence}\n  " + f["replacement"].rstrip("\n").replace("\n", "\n  ") + f"\n  {fence}"
            unanchored.append({"finding": f, "reason": problem, "text": text})
            continue
        c = {"path": f["path"], "line": f["line"], "side": "RIGHT", "body": comment_body(f)}
        start = f.get("start_line")
        if start is not None and start != f["line"]:
            c["start_line"], c["start_side"] = start, "RIGHT"
        comments.append(c)
    body = summary.strip()
    if unanchored:
        body += "\n\n" + "\n".join(u["text"] for u in unanchored)
    important = any(f["severity"] == "important" for f in findings)
    verdict = "COMMENT" if important or open_review else "APPROVE"
    return comments, body, verdict, unanchored


# -------------------------------------------------------------------- github

def gh_json(args, cwd=None, stdin=None):
    out = run(["gh", *args], cwd=cwd, stdin=stdin).stdout
    return json.loads(out) if out.strip() else None


def pending_reviews(repo, number):
    pages = gh_json(["api", f"repos/{repo}/pulls/{number}/reviews", "--paginate", "--slurp"])
    return [
        {"id": r["id"], "body": r.get("body", ""), "html_url": r.get("html_url")}
        for page in pages or []
        for r in page
        if r.get("state") == "PENDING"
    ]


def own_reviews(repo, number, me, head_sha):
    """The user's submitted reviews on the PR, and whether one left this head unapproved."""
    pages = gh_json(["api", f"repos/{repo}/pulls/{number}/reviews", "--paginate", "--slurp"])
    mine = [
        {"id": r["id"], "state": r["state"], "submitted_at": r.get("submitted_at"), "at_head": r.get("commit_id") == head_sha}
        for page in pages or []
        for r in page
        if login(r) == me and r.get("state") in ("APPROVED", "COMMENTED", "CHANGES_REQUESTED")
    ]
    return mine, open_review_reason(mine)


def open_review_reason(reviews):
    """Why an earlier review by the user still stands unapproved, or None.

    `reviews` is oldest first. Two cases: the user asked for changes and has
    not approved since (at any commit), or the user reviewed the current head
    and did not approve it.
    """
    verdicts = [r["state"] for r in reviews if r["state"] != "COMMENTED"]
    if verdicts and verdicts[-1] == "CHANGES_REQUESTED":
        return "the user's earlier request for changes has not been followed by an approval"
    at_head = [r["state"] for r in reviews if r["at_head"]]
    if at_head and "APPROVED" not in at_head:
        return "the user's earlier review of this same commit is not an approval"
    return None


def login(item):
    """The author's login; GitHub returns a null user for deleted accounts."""
    return (item.get("user") or {}).get("login", "ghost")


def archive_findings(work):
    """Move a findings.json left by an earlier run out of the way; return its new path."""
    old = work / "findings.json"
    if not old.exists():
        return None
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(old.stat().st_mtime))
    target = work / f"findings-{stamp}.json"
    n = 1
    while target.exists():
        n += 1
        target = work / f"findings-{stamp}-{n}.json"
    old.rename(target)
    return str(target)


def existing_feedback(repo, number):
    """Everything already said on the PR: inline comments, review bodies, conversation."""
    def pages(path):
        return [x for page in gh_json(["api", path, "--paginate", "--slurp"]) or [] for x in page]

    out = [
        {"kind": "inline", "path": c["path"], "line": c.get("line"), "user": login(c), "body": c["body"]}
        for c in pages(f"repos/{repo}/pulls/{number}/comments")
    ]
    out += [
        {"kind": "review", "user": login(r), "state": r["state"], "body": r["body"]}
        for r in pages(f"repos/{repo}/pulls/{number}/reviews")
        if r.get("body") and r.get("state") != "PENDING"
    ]
    out += [
        {"kind": "conversation", "user": login(c), "body": c["body"]}
        for c in pages(f"repos/{repo}/issues/{number}/comments")
    ]
    return out


def fetch(repo, remote, refspec, cwd):
    """Fetch with gh's token over HTTPS; fall back to the clone's own remote.

    HTTPS goes first because gh is already known to work here, while an SSH
    remote can sit waiting on a locked key agent instead of failing.
    """
    https = run(["git", *GH_HTTPS, "fetch", f"https://github.com/{repo}.git", refspec], cwd=cwd, check=False)
    if https.returncode == 0:
        return
    try:
        proc = subprocess.run(["git", "fetch", remote, refspec], cwd=cwd, capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        raise Fail(f"git fetch {remote} {refspec} timed out (locked SSH agent?); HTTPS said: {https.stderr.strip()}")
    if proc.returncode != 0:
        raise Fail(f"git fetch {remote} {refspec}: {proc.stderr.strip()}")


def find_remote(repo, cwd):
    proc = run(["git", "remote", "-v"], cwd=cwd, check=False)
    if proc.returncode != 0:
        return None
    needle = re.compile(rf"[:/]{re.escape(repo)}(\.git)?\s", re.IGNORECASE)
    for line in proc.stdout.splitlines():
        if needle.search(line + " "):
            return line.split()[0]
    return None


# ------------------------------------------------------------------ commands

def carried_over(old):
    """What a repeated setup keeps from the last one: the draft this tool created.

    Rounds are not kept. Each run of the own-PR loop counts its own rounds
    from the PR head it started at.
    """
    return {key: old[key] for key in ("review_id", "verdict", "review_comments") if key in old}


def cmd_setup(args):
    ref = [args.ref] if args.ref else []
    pr = gh_json(["pr", "view", *ref, "--json", PR_FIELDS])
    m = re.match(r"https://[^/]+/([^/]+/[^/]+)/pull/\d+", pr["url"])
    repo, number = m.group(1), pr["number"]
    me = run(["gh", "api", "user", "--jq", ".login"]).stdout.strip()
    own = pr["author"]["login"] == me

    base = Path(args.work_root or os.environ.get("PR_REVIEW_WORK") or Path.home() / ".cache" / "pr-review")
    work = base / f"{repo.replace('/', '-')}-{number}"
    work.mkdir(parents=True, exist_ok=True)

    state = {
        "work": str(work), "repo": repo, "number": number, "url": pr["url"],
        "title": pr["title"], "author": pr["author"]["login"], "own": own,
        "pr_state": pr["state"], "is_draft": pr["isDraft"],
        "base_ref": pr["baseRefName"], "head_ref": pr["headRefName"],
        "head_sha": pr["headRefOid"], "round": 0, "round_base": pr["headRefOid"],
        "review_id": None, "verdict": None, "checkout": None, "checkout_kind": None, "checkout_error": None,
        "setup_at": time.time(), "open_review": None, "review_comments": None,
    }
    previous = work / "state.json"
    if previous.exists():
        state.update(carried_over(json.loads(previous.read_text())))
    # Findings from an earlier run must not be drafted as this run's review.
    archived = archive_findings(work)
    (work / "pr-body.md").write_text(pr.get("body") or "")
    if pr["state"] != "OPEN":
        save_state(state)
        emit({**state, "stop": f"PR is {pr['state'].lower()}"})
        return

    diff = run(["gh", "pr", "diff", str(number), "-R", repo]).stdout
    (work / "pr.diff").write_text(diff)
    diff_lines = diff.count("\n")
    files = sorted(parse_diff(diff))

    existing = existing_feedback(repo, number)
    (work / "existing-comments.json").write_text(json.dumps(existing, indent=2))

    mine, state["open_review"] = ([], None) if own else own_reviews(repo, number, me, pr["headRefOid"])

    try:
        prepare_checkout(state, work)
    except Fail as e:
        # The diff is enough to review with; reviewers just lose surrounding code.
        state["checkout_error"] = str(e)
    save_state(state)
    emit({
        **state,
        "own_reviews": mine,
        "reviewed_this_head": any(r["at_head"] for r in mine),
        "archived_findings": archived,
        "diff_path": str(work / "pr.diff"),
        "diff_lines": diff_lines,
        "files": files,
        "body_path": str(work / "pr-body.md"),
        "existing_comments_path": str(work / "existing-comments.json"),
        "existing_comments": len(existing),
        # "ours" marks the draft this tool created earlier; only the others are the user's own.
        "pending_reviews": [] if own else [{**p, "ours": p["id"] == state["review_id"]} for p in pending_reviews(repo, number)],
        "reviewer_mode": "fork" if diff_lines <= FORK_MAX_DIFF_LINES else "fresh",
        "mode": "fix" if own else "review",
    })


def require_pr_head(state, cwd):
    """Own PR: the branch just fetched must be the PR's head, or fixes would land on the wrong commits."""
    sha = run(["git", "rev-parse", "FETCH_HEAD"], cwd=cwd).stdout.strip()
    if sha != state["head_sha"]:
        raise Fail(
            f"branch {state['head_ref']} of {state['repo']} is at {sha[:9]}, but the PR head is {state['head_sha'][:9]}: "
            "the PR comes from a fork, which fix mode does not support, or it changed during setup (run setup again)"
        )
    return sha


def prepare_checkout(state, work):
    """Give reviewers the code at the PR head without disturbing local work."""
    repo, number, head_ref = state["repo"], state["number"], state["head_ref"]
    top = run(["git", "rev-parse", "--show-toplevel"], check=False)
    local = top.stdout.strip() if top.returncode == 0 else None
    remote = find_remote(repo, local) if local else None
    target = work / "checkout"

    if not remote:
        # Not inside a clone of this repo: make one.
        # Over HTTPS with gh's token, for the same reason as in fetch().
        if not target.exists():
            run(["git", *GH_HTTPS, "clone", "--quiet", f"https://github.com/{repo}.git", str(target)])
            # The clone must be able to push the fixes later, with a plain `git push`.
            run(["git", "config", "credential.https://github.com.helper", "!gh auth git-credential"], cwd=target)
        state["checkout"], state["checkout_kind"] = str(target), "clone"
        refspec = head_ref if state["own"] else f"pull/{number}/head"
        run(["git", *GH_HTTPS, "fetch", "origin", refspec], cwd=target)
        if state["own"]:
            require_pr_head(state, target)
            run(["git", "checkout", "-B", head_ref, "FETCH_HEAD"], cwd=target)
            run(["git", "branch", f"--set-upstream-to=origin/{head_ref}"], cwd=target, check=False)
        else:
            run(["git", "checkout", "--detach", "FETCH_HEAD"], cwd=target)
        return

    if state["own"]:
        branch = run(["git", "branch", "--show-current"], cwd=local).stdout.strip()
        # Untracked files do not get in the way of a fast-forward or of the fixes.
        dirty = run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=local).stdout.strip()
        if branch == head_ref:
            if dirty:
                raise Fail(f"{local} is on {head_ref} with uncommitted changes; commit or stash them first")
            fetch(repo, remote, head_ref, local)
            require_pr_head(state, local)
            run(["git", "merge", "--ff-only", "FETCH_HEAD"], cwd=local)
            state["checkout"], state["checkout_kind"] = local, "current"
            return
        fetch(repo, remote, head_ref, local)
    else:
        fetch(repo, remote, f"pull/{number}/head", local)
    # FETCH_HEAD belongs to the worktree that fetched, so pin the commit here.
    sha = require_pr_head(state, local) if state["own"] else run(["git", "rev-parse", "FETCH_HEAD"], cwd=local).stdout.strip()
    if not target.exists():
        # A worktree directory deleted by hand is still registered until pruned.
        run(["git", "worktree", "prune"], cwd=local, check=False)
        add = ["git", "worktree", "add"]
        run(add + ([str(target), head_ref] if state["own"] else ["--detach", str(target), sha]), cwd=local)
    state["checkout"], state["checkout_kind"] = str(target), "worktree"
    state["main_checkout"] = local
    if state["own"]:
        run(["git", "merge", "--ff-only", sha], cwd=target)
    else:
        run(["git", "checkout", "--detach", sha], cwd=target)


def cmd_draft(args):
    state = load_state(args.work)
    if state["own"]:
        raise Fail("this is the user's own PR: fix and push instead of posting a review")
    work = Path(state["work"])
    findings_path = Path(args.findings)
    if findings_path.stat().st_mtime < state.get("setup_at", 0):
        raise Fail(f"{findings_path} is older than this run's setup, so it holds an earlier run's findings; write this run's findings first")
    findings = json.loads(findings_path.read_text())
    summary = Path(args.summary_file).read_text() if args.summary_file else (args.summary or "")
    if not summary.strip():
        raise Fail("a review summary is required (--summary or --summary-file)")
    files = parse_diff((work / "pr.diff").read_text())
    open_review = state.get("open_review")
    comments, body, verdict, unanchored = build_review(findings, files, summary, bool(open_review))

    payload = {"commit_id": state["head_sha"], "body": body, "comments": comments}
    if args.publish:
        payload["event"] = verdict
    result = {
        "verdict": verdict,
        "verdict_reason": (
            "an important finding" if any(f["severity"] == "important" for f in findings)
            else open_review or "no important findings"
        ),
        "published": bool(args.publish),
        "inline_comments": len(comments),
        "moved_to_body": [{"path": u["finding"].get("path"), "line": u["finding"].get("line"), "reason": u["reason"]} for u in unanchored],
    }
    if args.dry_run:
        emit({**result, "dry_run": True, "payload": payload})
        return

    repo, number = state["repo"], state["number"]
    head = run(["gh", "pr", "view", str(number), "-R", repo, "--json", "headRefOid", "--jq", ".headRefOid"]).stdout.strip()
    if head != state["head_sha"]:
        raise Fail("the PR has new commits since setup; run setup again and review them before drafting")
    replace = []
    for p in pending_reviews(repo, number):
        ours = p["id"] == state.get("review_id")
        if not ours and not args.replace_pending:
            raise Fail(
                f"the user already has a pending review ({p['id']}) that this tool did not create; "
                "ask before replacing it, then rerun with --replace-pending"
            )
        pages = gh_json(["api", f"repos/{repo}/pulls/{number}/reviews/{p['id']}/comments", "--paginate", "--slurp"])
        saved = [c for page in pages or [] for c in page]
        posted = state.get("review_comments")
        if ours and not args.replace_pending and posted is not None and len(saved) != posted:
            # Comments the user adds under "Files changed" join the same pending review.
            raise Fail(
                f"the draft this tool created has {len(saved)} comments now, not the {posted} it posted: the user changed it by hand. "
                "Ask before replacing it, then rerun with --replace-pending"
            )
        replace.append((p, saved, ours))
    for p, saved, ours in replace:
        # Deleting a pending review cannot be undone, so every one is copied first.
        backup = work / f"replaced-review-{p['id']}.json"
        backup.write_text(json.dumps({"body": p["body"], "comments": saved}, indent=2))
        if not ours:
            result["replaced_review_backup"] = str(backup)
        run(["gh", "api", "-X", "DELETE", f"repos/{repo}/pulls/{number}/reviews/{p['id']}"])
        if ours:
            # If the POST below fails, state must not point at a review that is gone.
            state["review_id"] = None
            save_state(state)
    review = gh_json(
        ["api", f"repos/{repo}/pulls/{number}/reviews", "--method", "POST", "--input", "-"],
        stdin=json.dumps(payload),
    )
    state["review_id"] = None if args.publish else review["id"]
    state["verdict"] = verdict
    state["review_comments"] = len(comments)
    save_state(state)
    emit({**result, "review_id": review["id"], "state": review["state"], "review_url": review.get("html_url"), "pr_url": state["url"]})


def cmd_submit(args):
    state = load_state(args.work)
    if not state.get("review_id"):
        raise Fail("no pending review recorded; run draft first")
    event = args.event or state["verdict"]
    repo, number = state["repo"], state["number"]
    head = run(["gh", "pr", "view", str(number), "-R", repo, "--json", "headRefOid", "--jq", ".headRefOid"]).stdout.strip()
    stale = head != state["head_sha"]
    if stale and not args.allow_stale:
        raise Fail(
            "the PR has new commits since the draft, which the review does not cover; tell the user. "
            "To review them, run setup again and draft again. To submit the review as it is, for the older commit, "
            "rerun with --allow-stale (add --event COMMENT if it should not approve)"
        )
    review = gh_json([
        "api", f"repos/{repo}/pulls/{number}/reviews/{state['review_id']}/events",
        "--method", "POST", "-f", f"event={event}",
    ])
    state["review_id"] = None
    save_state(state)
    emit({"submitted": True, "event": event, "state": review["state"], "review_url": review.get("html_url"), "covers_older_commit": stale})


def cmd_discard(args):
    state = load_state(args.work)
    if not state.get("review_id"):
        raise Fail("no pending review recorded")
    run(["gh", "api", "-X", "DELETE", f"repos/{state['repo']}/pulls/{state['number']}/reviews/{state['review_id']}"])
    state["review_id"] = None
    save_state(state)
    emit({"discarded": True})


def cmd_round(args):
    state = load_state(args.work)
    if not state["own"]:
        raise Fail("rounds apply only to the user's own PR")
    checkout = state["checkout"]
    if not checkout:
        raise Fail("no checkout recorded; run setup again")
    head = run(["git", "rev-parse", "HEAD"], cwd=checkout).stdout.strip()
    base = state["round_base"]
    if head == base:
        raise Fail("no new commits since the last round; commit the fixes first")
    dirty = run(["git", "status", "--porcelain"], cwd=checkout).stdout.strip()
    if dirty:
        raise Fail(
            "the checkout has uncommitted or untracked files; commit the ones that belong to the fixes and remove the rest "
            f"(test output, scratch files) before closing the round:\n{dirty}"
        )
    upstream = run(["git", "rev-parse", "@{u}"], cwd=checkout, check=False).stdout.strip()
    if upstream != head:
        raise Fail("the fix commits are not on the branch's upstream yet (not pushed, or no upstream set); push before closing the round")
    state["round"] += 1
    diff = run(["git", "diff", f"{base}..{head}"], cwd=checkout).stdout
    path = Path(state["work"]) / f"round-{state['round']}.diff"
    path.write_text(diff)
    state["round_base"] = head
    save_state(state)
    emit({
        "round": state["round"], "max_rounds": MAX_ROUNDS,
        "stop": state["round"] >= MAX_ROUNDS,
        "diff_path": str(path), "diff_lines": diff.count("\n"),
        "files": sorted(parse_diff(diff)), "commits": f"{base[:9]}..{head[:9]}",
    })


def cmd_cleanup(args):
    state = load_state(args.work)
    kind, checkout = state.get("checkout_kind"), state.get("checkout")
    if state["own"] and kind in ("worktree", "clone") and checkout and Path(checkout).exists() and not args.force:
        dirty = run(["git", "status", "--porcelain"], cwd=checkout, check=False).stdout.strip()
        head = run(["git", "rev-parse", "HEAD"], cwd=checkout, check=False).stdout.strip()
        upstream = run(["git", "rev-parse", "@{u}"], cwd=checkout, check=False).stdout.strip()
        if dirty or head != upstream:
            raise Fail(
                f"{checkout} holds work that is not on the remote ({'uncommitted files' if dirty else 'unpushed commits'}); "
                "push it or tell the user the path, and only then rerun with --force"
            )
    if kind == "worktree" and checkout and Path(checkout).exists():
        run(["git", "worktree", "remove", "--force", checkout], cwd=state["main_checkout"])
    elif kind == "clone" and checkout and Path(checkout).exists():
        shutil.rmtree(checkout)
    state["checkout"] = None
    save_state(state)
    emit({"cleaned": kind in ("worktree", "clone"), "kept_state": state["work"], "pending_review": state.get("review_id")})


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("setup", help="resolve the PR, save its diff, prepare a checkout")
    p.add_argument("ref", nargs="?", help="PR number or URL; default: the current branch's PR")
    p.add_argument("--work-root", help="parent directory for work dirs (default ~/.cache/pr-review)")
    p.set_defaults(fn=cmd_setup)

    p = sub.add_parser("draft", help="create the review from accepted findings")
    p.add_argument("work")
    p.add_argument("--findings", required=True, help="JSON array of accepted findings")
    p.add_argument("--summary", help="one or two sentences on the PR as a whole")
    p.add_argument("--summary-file")
    p.add_argument("--publish", action="store_true", help="submit at once instead of leaving it pending")
    p.add_argument("--replace-pending", action="store_true", help="delete a pending review this tool did not create")
    p.add_argument("--dry-run", action="store_true", help="print the payload, send nothing")
    p.set_defaults(fn=cmd_draft)

    p = sub.add_parser("submit", help="submit the pending review")
    p.add_argument("work")
    p.add_argument("--event", choices=["APPROVE", "COMMENT"], help="override the computed verdict")
    p.add_argument("--allow-stale", action="store_true", help="submit although the PR has commits newer than the draft")
    p.set_defaults(fn=cmd_submit)

    p = sub.add_parser("cleanup", help="remove the checkout this tool created")
    p.add_argument("work")
    p.add_argument("--force", action="store_true", help="own PR: remove it even with uncommitted or unpushed work")
    p.set_defaults(fn=cmd_cleanup)

    for name, fn, text in (
        ("discard", cmd_discard, "delete the pending review this tool created"),
        ("round", cmd_round, "own PR: save the diff of the fix commits and count the round"),
    ):
        p = sub.add_parser(name, help=text)
        p.add_argument("work")
        p.set_defaults(fn=fn)

    args = parser.parse_args(argv)
    try:
        args.fn(args)
    except Fail as e:
        emit({"error": str(e)})
        return 1
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        # Bad input (missing or malformed file, wrong JSON shape) still answers in JSON.
        emit({"error": f"{type(e).__name__}: {e}"})
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
