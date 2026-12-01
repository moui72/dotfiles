---
name: pr-review
description: >
  Use when asked to review a GitHub pull request as the reviewer: "review this
  PR", "review #123", "do a code review of <PR URL>", "check my PR before I
  ask for review", "self-review this branch's PR", or /pr-review. Covers both
  other people's PRs and the user's own, one PR or several. Not for answering
  review comments the PR received (pr-feedback).
argument-hint: "[PR number or URL ...] [--publish]"
---

# PR review

You are the dispatcher. Reviewer subagents each read the PR through one lens
and report to you. You check every finding against the code and decide what
survives. Then you either draft a GitHub review (someone else's PR) or fix
the code and push (the user's own PR).

The mechanical steps are in one script. Use it for them instead of writing
`gh` or `git` calls by hand:

```bash
prr() { python3 "$HOME/.claude/skills/pr-review/scripts/pr_review.py" "$@"; }
```

Shell state does not carry from one Bash call to the next, so define the
function at the top of every call that uses it. (A variable holding the
command does not work: zsh does not split it into words.) The examples
below write `prr <subcommand>`.

Every subcommand prints one JSON document. `{"error": ...}` means it did
nothing; read the message and act on it.

These are the defaults. Do them without asking first:

| `setup` says | What you do |
|---|---|
| `"mode": "review"` | Create a **pending** (draft) review, then stop and wait for the user |
| `"mode": "review"`, and the user said to publish without them (`--publish`, "just post it", "submit it yourself") | Publish the review directly |
| `"mode": "fix"` (the user's own PR) | Fix the accepted findings, push, review again, repeat until clean. Post no review |

## 1. Set up

```bash
prr setup [PR number or URL]
```

This resolves the PR, saves `pr.diff`, `pr-body.md`, and
`existing-comments.json` (everything already said on the PR) into a work
directory, and prepares a checkout at the PR head that leaves the user's
working tree alone. Keep the `work` path: every later command takes it.
`--help` on any subcommand lists its options.

- `"stop"` is set (merged or closed PR): tell the user and stop.
- `"pending_reviews"` has an entry with `"ours": false`: the user already
  has a draft review on this PR, possibly written by hand, and GitHub allows
  only one. (An entry with `"ours": true` is the draft this skill created
  on an earlier run; `draft` replaces it without asking.) Ask now
  whether to replace it, and carry on with the review while you wait. If
  there is no yes by the time the review is ready (or the user asked you to
  publish without them and is gone), post nothing: run `prr cleanup`, give
  the summary from section 4a in the terminal, with the findings file path,
  and stop.
- `"checkout_error"` is set: in review mode, review from the diff alone and
  say so at the end. In fix mode, tell the user what the error says (usually
  uncommitted changes on the PR branch) and stop.
- `"reviewed_this_head"` is true: the user already submitted a review of
  this exact commit (`own_reviews` lists it). This run is a second pass.
  Its findings are only what that review did not raise, the summary says
  so, and the user is told at the end.
- `"open_review"` is set: an earlier review by the user still stands
  unapproved. Either they asked for changes and have not approved since, or
  they reviewed this same commit without approving. `draft` then keeps the
  verdict at `COMMENT`, because approving would bury what that review
  raised. When the PR has commits newer than that review, also go through
  its points (the user's entries in `existing-comments.json`) in section 3:
  check each against the code at the head, and raise the ones still unfixed
  again as findings, saying they were raised before. "Nobody already raised
  it" does not apply to those.
- `"archived_findings"` is set: an earlier run left a `findings.json` in the
  work directory, and setup moved it to that path. Never draft from it. Its
  findings were posted, or dropped, by that run.

### More than one PR

Run `setup` for every PR first and keep each one's `work` and `checkout`.
Each PR then gets its own reviewers, its own findings file and its own
draft; nothing is shared between them.

- Read every PR's diff, description and comments before the first fork, so
  all the forks share one cached context. If the diffs together pass 2,500
  lines, use fresh reviewers for all of them instead.
- Name the PR in every reviewer prompt (below). A fork has all the diffs in
  its context and cannot otherwise tell which one is its own.
- At most 20 subagents run at once, and calls past the limit fail. Send no
  more than 20 in one message, one PR's full set before the next PR's, and
  send the rest as reviewers report back.
- When all of one PR's reviewers have reported, judge and draft that PR
  (sections 3 and 4) while the others are still running.

## 2. Dispatch the reviewers

One reviewer per lens: Correctness, Security, Tests, Design, Documentation,
Conventions. Skip a lens only when the diff has nothing it could apply to:
a docs-only diff gets Documentation and Conventions, and Security is
skipped when the diff takes no input from outside, checks no permission and
touches no secret, query, path, markup or network call.

**`"reviewer_mode": "fork"` (the usual case).** Forks inherit your context,
so what you read once is shared by all of them from the prompt cache:

1. Read `reviewer.md` (next to this file), `pr.diff`, `pr-body.md`, and
   `existing-comments.json` in full. Do not comment on them or start
   reviewing: anything you conclude here is inherited by every reviewer.
2. In one message, send one Agent call per lens with
   `subagent_type: "fork"` and this prompt:

   ```
   You are the <LENS> reviewer for this PR. Follow reviewer.md. The checkout is at <checkout>.
   ```

   With more than one PR in context, name it:
   `You are the <LENS> reviewer for PR #<N> (<head_ref>) only; ignore the other PRs. ...`

**`"reviewer_mode": "fresh"` (a diff too large to carry in your context), or
no fork agent type available.** Send one general-purpose Agent call per
lens, all in one message:

```
You are the <LENS> reviewer for a pull request. Read <skill dir>/reviewer.md
first and follow it. Diff: <diff_path>. Description: <body_path>. Already
raised on the PR: <existing_comments_path>. Checkout at the PR head: <checkout>.
```

Give reviewers nothing about what you expect them to find. They run in the
background: wait until every one of a PR's reviewers has reported before
you judge that PR.

While you wait, say nothing. Tell the user once, at dispatch, how many
reviewers are out, and next when a draft is ready. Do not post a count as
each reviewer reports.

## 3. Decide what survives

Read the code each finding points at. A reviewer's report is a claim, not a
fact. Keep a finding only if all of these hold:

- You confirmed it in the code yourself.
- The PR introduced it or made it worse. A problem that was already there
  goes in your final message to the user, not in the review.
- Acting on it gives the next reader or maintainer something specific,
  however small: a bug avoided, a rule followed, a name that says what the
  thing is. "I would have written it differently" is not a finding.
- It does not contradict the repo's own conventions.
- Nobody already raised it on the PR.

Merge duplicates from different lenses into one finding. Set the severity
yourself; reviewers overrate their own lens. A reviewer may add a one-line
note above its JSON about a problem outside its lens: treat it as a
finding and check it the same way.

**Try to reproduce what you can.** Reviewers only read. For a kept
Correctness finding, and any other finding that claims the code misbehaves
when run, spend a few minutes in the checkout when that is cheap: a
throwaway test, the one existing test file that covers the area, a short
script. In review mode do not install dependencies or start servers for
this; scratch files are fine, since the checkout is thrown away. Then say in the comment which it is: reproduced
(and how, in a few words), or reasoned from the code and not run. A
finding you tried to reproduce and could not is dropped, or kept as a
question if the reasoning still holds.

- **important**: should be addressed before merge.
- **minor**: a real improvement, too small to hold the merge.
- **nit**: polish the author may ignore.

Keep a list of what you rejected and why, one line each, for the user.

## 4a. `"mode": "review"`: draft the review

Write the surviving findings to `<work>/findings.json`:

```json
[
  {"path": "src/pager.ts", "line": 88, "severity": "important",
   "body": "This reads one item past the end of the page.",
   "replacement": "for (let i = 0; i < pageSize; i++) {"},
  {"path": "src/pager.ts", "start_line": 120, "line": 125, "severity": "minor",
   "body": "`clampOffset` already does this, so the two copies can't drift apart.",
   "replacement": "const offset = clampOffset(rawOffset, total);"}
]
```

- After a `setup` in this conversation the file does not exist (setup moves
  an older one aside), so write it fresh. If the Write tool refuses because
  the file is there, Read it: it is this run's draft, and you keep it only
  when the user asked to change that draft.
- `body` is your own wording of the reviewer's `problem`, as the user would
  write it to a colleague: short,
  specific, no mention of lenses, agents, or AI. Do not write the `minor: `
  or `nit: ` prefix; the script adds it from `severity`.
- Prefer a suggestion. Set `replacement` to the exact new text for
  `start_line` through `line` whenever replacing those lines alone leaves
  the code correct. The script turns it into a suggestion block. Leave it
  out when the fix also needs an edit elsewhere (an import, other uses of a
  renamed name) or a decision from the author, and describe the fix in
  `body` instead.

Then create the review:

```bash
prr draft <work> --findings <work>/findings.json --summary "<one or two sentences on the PR as a whole>"
```

The script checks every anchor against the diff, moves findings GitHub
would refuse inline into the review body (`moved_to_body`), and sets the
verdict: `COMMENT` when a finding is important, or when setup reported an
`open_review`; `APPROVE` otherwise
(`verdict_reason` says which). It never requests changes. Without `--publish` the
review is pending: only the user can see it. Add `--replace-pending` only
after the user agreed to replace their own draft. `draft` asks for that flag
too when the draft it created earlier has gained or lost comments, which
means the user edited it under "Files changed": ask them first. Every
review it replaces is copied to `replaced-review-<id>.json` in the work
directory.

Run `prr cleanup <work>`, then **stop and tell the user**:

- the PR link, and that a draft review is waiting under "Files changed"
- the verdict (Approve or Comment) and why: `submit` uses it, and it is the
  one to pick when submitting in GitHub
- each comment in one line, with its prefix
- what you rejected and why; problems that predate the PR

The user submits it in GitHub, or tells you to:

| The user says | Run |
|---|---|
| Submit it | `prr submit <work>` |
| Change something | Edit `findings.json`, then `prr draft` again (it replaces its own draft) |
| Drop it | `prr discard <work>` |

`submit` refuses when the author has pushed since the draft was made, because
the review, and an approval above all, would cover code nobody reviewed.
Tell the user and offer both ways on: run `setup` and the review again for
the new commits, or `prr submit <work> --allow-stale` to submit it as it is
for the older commit (with `--event COMMENT` if it should not approve).

**Publishing without the user.** Only when they said so in this request:
`prr draft ... --publish`, then cleanup and the same summary.

## 4b. `"mode": "fix"`: fix, push, repeat

Post no review and no comments. The fixes are the review. Work in the
`checkout` that `setup` reported.

Before the first fix, run the repo's tests and linters so you know what
already fails. When `checkout_kind` is `worktree` or `clone` the checkout is
new and has no installed dependencies: install them the way the repo's
README or CLAUDE.md says, first. If the tests cannot be made to run, push
nothing: give the user the findings and say why. A test run where
everything fails before and after is not a passing gate. Then, each round:

1. Sort the surviving findings. **Fix** the ones with one clear right
   answer, including minors and nits. **Hold** any that would change
   intended behavior, widen the PR's scope, turn on a design choice the user
   made on purpose, or where two sources disagree about what is intended
   (code against docs, for example). Held findings go to the user at the
   end, unfixed.
2. Make the fixes. A bug fix gets a regression test when the repo tests
   that area. Run the tests and linters again. Do not push while something
   fails that passed before: fix the change or back it out.
3. Commit the round as one commit, following the user's commit and signing
   instructions, and `git push` (never force).
4. `prr round <work>` saves the diff of your fix commits and counts the
   round. If it says `"stop": true`, stop and tell the user what keeps
   coming back, and that the last round's commits were pushed but not
   reviewed.
5. Review that diff with fresh general-purpose agents, never forks: a fork
   inherits your belief that the fixes you just wrote are right. Dispatch
   Correctness plus each lens that reported a finding you fixed this round:

   ```
   You are the <LENS> reviewer for the fix commits of a pull request. Read
   <skill dir>/reviewer.md first and follow it. Diff of the fix commits:
   <round diff path>. Checkout at the PR head: <checkout>. Already decided,
   leave these out: <the rejected and held findings, one line each>.
   ```

   Then back to section 3.

The PR is clean when a round's review leaves nothing to fix.

**Every way out of fix mode ends with `prr cleanup <work>`**: the clean
ending, `"stop": true`, tests that cannot run, a failure you could not
fix. Otherwise the PR branch stays checked out in a hidden worktree and the
user cannot switch to it. `cleanup` refuses when the checkout holds
uncommitted or unpushed work; then leave it and give the user its path.

Final message: the commits pushed and what each fixed, the held findings
with the question each one needs answered, what you rejected and why, and
problems that predate the PR.

## Common mistakes

| Mistake | Instead |
|---|---|
| Listing the findings and asking whether to draft a review | Draft the pending review; it is private until submitted. (Asking about an existing draft of the user's is different, and required) |
| Reviewing the PR yourself because it looks small | Dispatch the lens reviewers; your job is to judge their reports |
| Asking whether to fix findings on the user's own PR | Fix, push, and review again; only held findings wait for the user |
