---
name: project
description: Track the state of the user's ongoing projects as markdown notes (one per project), answer "status on <project>", and, when a project is linked to an issue tracker, diff and sync its note against it. Use when the user asks for the status of a project by name, wants to record progress on one, asks what projects they have, or wants to sync a project with the tracker. Also use for a status report, sitrep or "what's on my plate" across everything: open todos, every project and the user's tracker issues. Also use whenever the user asks to write, add, capture or file a todo, to-do, follow-up or reminder for later, or when finished work leaves something the user should do later.
allowed-tools: [Bash, Read, Edit, Write]
---

# project: the user's own record of their projects, optionally synced to a tracker

One note per project at `<notes_dir>/<slug>.md`, grouped the way the user thinks about the work. **The note is the source of truth.** It holds plans and progress that belong to the user and their agents, and a tracker (Linear, Jira), if the project has one, is the published view of part of it.

`project` is the command-line tool (`~/.claude/skills/project/scripts/project`, also on PATH). `project --help` lists the commands and `project COMMAND --help` their flags.

Words used here:
- **issue**: one item in the tracker. Older notes call these stories, and the table's heading is still `## Open stories`.
- **linked**: the note's frontmatter ties it to a tracker (Linear: `linear_team`, optionally `linear_project`; Jira: `jira_epic`, `jira_project` and `owns`, a JQL query). The note's **scope** is every issue that link selects.
- **local-only**: a note with no link. It is never synced, and its note is the whole record.

## Before you start

- `project profile` prints this machine's settings. **If it names an `instructions` file, read it before any sync.** It holds this machine's conventions, such as who else reads the tracker.
- A machine has a default tracker (`tracker` in the profile). A note overrides it with `tracker: linear|jira|none` in its frontmatter.

## Who edits what

| Part of the note | How to change it |
|---|---|
| `next:`, a `## Log` line, an issue's `status` cell | `project update NAME [--next TEXT] [--log TEXT] [--set KEY=STATUS]` |
| `## Current state` | Edit by hand. Say what is true now, with links; no history. |
| `## Planned` | Edit by hand. A `- [ ] summary` line is new work that sync will create as an issue. Notes to self that should not become issues go in `## Current state`, not here. |
| `## Comments to post` | Edit by hand. One line per comment: `- KEY: text`. |
| `## Questions for me` | Sync adds others' comments here. Raise them at "status". Delete a line only when the user says it's dealt with. |
| Other frontmatter (`aliases`, `repos`, `status`, `stale_days`) | Edit by hand, as `key: value` or `key: [a, b]`. |
| The `synced` cell, `last_synced`, `last_audited`, table rows | Never by hand. |

`update` commits the note, and pushes when the notes repo has an upstream; so do `todo`, `init`, `resolve`, `audit --stamp` and a sync that changes the note. After hand edits, the next of those commits them along with its own change. Never commit the user's other files in that repo.

A local-only note's table has no tracker behind it: add or edit its rows by hand if the user wants one. `project update NAME --drop KEY` removes a row from any table (a closed issue, or one that left the project's scope).

## Verbs

**"status on X"**: run `project status X`. It prints the note, how it is linked, and a STALE line when the last sync or code audit is older than the note's `stale_days` (default 7). Lead with `next:`, blockers and open questions. For a linked note, also run the dry run `project sync X` and report anything inbound. If sync fails because the tracker can't be reached (no API key, no client), answer from the note and say that the tracker wasn't checked; when this session has a connector for the tracker, offer to check through it (connector mode). A STALE line is worth one sentence: suggest a sync or an audit.

**"update X: ..."**: revise `## Current state` by hand, then run `project update X --next "..." --log "..."`. To move an issue, add `--set KEY=Status`, using the tracker's own status name. The dry run shows a BLOCKED line if the tracker has no such status. If the user didn't say what's next, ask or leave `next:` alone. A merged PR alone doesn't justify `--set KEY=Done`; ask. For a linked note, finish with the dry run `project sync X`: pull inbound changes with `--pull`, and show anything outbound as a plan.

**"what projects do I have?"**: `project list`.

**"what's on my plate?" / status report**: run `project report`. It writes nothing to notes or the tracker (it may pull the vault's git repo first). It prints open todos by area with due dates flagged (paths are relative to `vault_dir`), each active project's `next:` and staleness, and open issues assigned to the user that no project claims. Then:
- Lead with anything overdue or due within a week.
- Read the body of each open todo for timing pressure that isn't in `due` ("blocked until", a billing date).
- When a todo, a project and an issue cover the same work, say it once.
- If a tracker line says "not reachable" and this session has a connector for that tracker, fetch the user's open issues with it and leave out the keys in the projects' tables. With no connector, say in one line that the tracker wasn't checked.
- Don't run `sync` here. Suggest it for a stale project.

**"add a todo ..."**: see Todos below.

**"audit X"**: run `project audit X` (add `--local` when the tracker has no credential). It reads the repos in the note's `repos:` and prints open PRs, PRs merged since the last audit, the latest release, open issues whose PRs have all merged, in-flight issues with no PR, and PR references in the note that contradict the PR's real state. A PR counts toward an issue only when the issue's key is in the PR's title, branch or first body line. Then bring the note up to date as for "update". A merged PR is evidence, not proof: ask the user about acceptance criteria and human steps before setting anything to Done. Finish with `project audit X --stamp`.

**"sync X"**: run the dry run `project sync X` and show the plan. Then:
- Inbound only: `project sync X --pull`. It changes only the note, so it needs no approval.
- Anything outbound: wait for the user's yes, then `project sync X --apply`.
- A plan with both: pull the inbound part now, and apply the rest after the yes.
- `--apply --only K1,K2` makes just those keys' transitions and comments: no creates, no inbound, and `last_synced` stays put, so a full `--apply` or `--pull` still follows.

## How sync works (linked notes)

Each table row has a `status` cell (what the note says) and a `synced` cell (the tracker's status at the last sync). For each issue:

| Changed since the last sync | Plan |
|---|---|
| Only the note's `status` | outbound: move the issue in the tracker |
| Only the tracker | inbound: the note takes the tracker's status |
| Both, to different statuses | CONFLICT: left alone until resolved |

The dry run prints these sections:
- **outbound transitions**, **planned creates** (from `## Planned`; the new issue is assigned to the user) and **comments to post**: these write to the tracker and need the user's yes.
- **inbound**: status changes, issues new in the note's scope, comments from other people since the last sync, assignee changes, and issues that left the scope (drop their rows with `update --drop` once the user agrees).
- **BLOCKED**: something in the note that can't be carried out, with the reason: a status the tracker doesn't have, a planned line that duplicates an existing summary or starts with an issue key, a comment for an issue outside the scope, or (connector mode) a changed issue missing from the snapshot. Fix the note, or ask the user when the fix isn't obvious; sync skips the item until then. To see valid status names, look at the other rows or the tracker. To cancel a change, set the status cell back to the `synced` value.
- **CONFLICTS**: ask the user which side wins, then run `project resolve X KEY --keep tracker` (the note takes the tracker's status) or `--keep note` (the note's status is planned as an outbound move on the next dry run, which again needs a yes). The rest of the plan can be applied meanwhile.

`--apply` makes the writes in order (transitions, comments, creates), saves each to the note before the next, and stops at the first failure with a `STOPPED` message, without advancing `last_synced`. Fix the cause, run the dry run again, and apply what remains. It then records the inbound items, advances `last_synced` and commits the note. Only one sync can write at a time; exit code 75 means another is running, so retry shortly.

`project sync` with no name plans every linked note and lists open issues assigned to the user that no note claims. `--pull` also works with no name.

If a sync refuses a note ("can't read this table row", "conflict markers", "exactly one managed table"), fix that in the note first. The tool won't rewrite a table it can't fully read.

## Connector mode (the tracker has no credential here)

Use this when `sync` fails for want of a credential (Linear: no API key) and this session has a connector for the tracker, such as Linear MCP tools. The tool can't call a connector, so you carry the data: you fetch into a snapshot file, and you make the approved writes and record them in a results file.

1. `project snapshot X` prints what to fetch, an example of the snapshot file, and the two file paths.
2. Fetch exactly that with the connector, including every key under `also_fetch`, and write the snapshot file. Copy values as the connector returned them; never fill one in from memory. Note the time before you start fetching and record it as `fetched_at`.
3. `project sync X --snapshot FILE` prints the plan. If it wants tracker writes, it prints them as a JSON list.
4. Inbound only: `project sync X --pull --snapshot FILE`. No approval or results file is needed.
5. Outbound, after the user's yes: make each listed write with the connector, in order, stopping at the first failure. Fill in each entry's `ok` (and `status` for a transition, `key` and `status` for a create) from the connector's reply, and `"error"` for a failure. Save the list as the results file, then run `project sync X --apply --snapshot FILE --results RESULTS`.

Steps 3 to 5 share one snapshot. Take a new one for the next sync.

- Record only what the connector confirmed. If a reply is unclear, read the issue back first. After a failed write, record it with `"ok": false`, leave the later entries untouched, and still run `--apply --results`: it records the writes that succeeded and stops at the failure.
- The results file is deleted after every apply. Never reuse one.
- Include each issue's `statusType` when the connector gives it, so closed issues are recognized whatever their status is called.
- One project at a time; `sync` with no name needs a credential.
- `project resolve` takes `--snapshot FILE` too, with the conflicted issue in the file.
- A snapshot holds only recent changes, so an issue deleted or moved out of scope goes unnoticed in this mode.
- To create a linked note: fetch every open issue in scope into a snapshot file (any path; the format is at the top of `scripts/backends/snapshot.py`), then `project init 'Name' --team KEY --snapshot FILE`.

## Todos

A todo is something for the user to do later, tied to a project or not. Each is a note in `<vault_dir>/todo/`. The tool owns the format: never hand-write a todo file or edit its frontmatter.

```bash
project todo "Renew the domain" [--area AREA] [--due 2026-11-30] [--issue ABC-123] [--body-file FILE | --body -]
```

- **Title**: short and imperative. It becomes `title:`, the heading and the file name.
- **`--area`**: `project todo --list-areas` prints the fixed list. Pick the closest or leave it out. An empty list means this vault has no fixed areas and any short word is fine. If the tool warns that an area is new, tell the user it won't have its own view until they add one.
- **`--due`**: `YYYY-MM-DD`, only when the user gives or clearly implies a date.
- **`--issue`**: a tracker key or a URL, whenever the work maps to an issue. A bare key needs `issue_url` in the profile; without it, pass the URL.
- **Body** (optional): markdown from stdin (`--body -`) or a file. Say why it matters, link the source, and add `- [ ]` steps when there is more than one.
- The file is committed on its own. `--dry-run` prints it and writes nothing.
- The tool never overwrites a todo. If it refuses, pass a more specific `--slug`.

Never mark a todo done or set `done: true`; that is the user's click. Appending to an open todo's body is fine when asked. Finish by telling the user the path in one line.

## Creating a note

```bash
project init 'Name' --alias longer-name --repo owner/repo            # local-only
project init 'Name' --team ENG [--project 'Project name']            # Linear: the table starts with the open issues
project init 'Name' --epic KEY-1 --owns 'parent = KEY-1'             # Jira
project init 'Name' --tracker linear --team ENG                      # a tracker other than this machine's default
```

Names and aliases shorter than four characters aren't matched in prompts, so give a short-named project a longer alias. Then fill in `## Current state` and set `next:`.

## Hooks

- **SessionStart and each prompt** (`hooks/project_context.py`): the session gets an index of projects with their open issue keys, and the upkeep rule. A prompt or git branch that names a project or one of its issue keys adds a pointer to the note.
- **Stop** (`hooks/project_stop.py`): if the session ran `gh pr create`, `merge` or `ready` for a linked project and no sync since, it asks once for the upkeep. Do it, or say in one line why the work isn't project work.

The upkeep rule: at checkpoints (a PR opened or merged, an issue finished or blocked, a decision made, new work found), update the note as for "update X". For a linked note, run the dry run before finishing, pull inbound changes, and show anything outbound as a plan. Tell the user in one line when you update a note.

## Rules

- Never write to the tracker (`--apply`, or a connector write) without showing the dry-run plan first and getting the user's yes. Other people see tracker edits.
- Never set an issue to Done on the strength of a merged PR alone.
- `## Proposed status changes` is written by an unattended job on some machines. Each line is a suggestion: `project accept X KEY` applies it to the status cell and `project reject X KEY` drops it. Ask the user first.
- `project kick` runs the profile's `kick` command, if any. Run it only when the user or the instructions file says to.
