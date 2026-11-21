# project

A skill for [Claude Code](https://claude.com/claude-code) that keeps one markdown note per project you're working on. The note is your own record of the project: where it stands, what's next, what you've planned and decided. Every Claude session starts with a short index of your projects, reads a project's note when your request concerns it, and keeps the note current as work lands. If the project also lives in an issue tracker (Linear or Jira), the same tool keeps the two in step, so updating the tracker stops being a separate chore.

This README is for people. Claude reads `SKILL.md`.

## Why you might want it

**Issue trackers are hard to keep current.** The work happens in a terminal and a pull request; the tracker is somewhere else, so issues sit in "In Progress" long after they merged. Here, Claude records progress in the note as part of doing the work, and a `sync` command turns the note's changes into tracker updates. It shows you the plan first.

**The tracker's grouping is often not yours.** Teams, epics and boards are shaped by the organization, and they don't always match how you think about your work. A note is a project as *you* define it. It can cover a whole Linear team, one project inside a team, or nothing in a tracker at all.

**Some things don't belong in a shared tracker.** Half-formed plans, the reason you chose one approach, what you'll do after this, a question you need to answer before continuing: you and your agents need these, and your teammates don't need to read them. They live in the note. Only what you put in two clearly named sections (new issues to create, comments to post) is ever sent to the tracker.

**Agents start every session knowing nothing.** Without this you re-explain what shipped, what's in flight and what's next. With it, each session starts with a short index of your projects, and a prompt that names a project points Claude at its note.

How is this different from `CLAUDE.md` or Claude's memory? Those hold standing instructions and facts. A project note holds *state*: it changes every day, it has a fixed shape a tool can read and sync, and it follows the project across repositories. How is it different from a tracker's GitHub integration? That moves an issue when a PR merges. It doesn't know your plans, your grouping or your next step, and it can't tell an agent where you left off.

It's built for one person's view of their own work. It is not a team dashboard, and it doesn't replace the tracker for the people who read the tracker.

## What using it looks like

You talk to Claude as usual.

| You say | What happens |
|---|---|
| "status on garden" | Claude reads the note and leads with the next step, blockers and open questions. If the project is linked to a tracker, it also checks for changes there. |
| "update garden: the planting calendar merged" | Claude rewrites the note's current state, sets the next step and adds a dated log line. |
| "sync garden" | Claude shows a plan: what it would change in the tracker, and what changed there. Nothing is sent until you say yes. |
| "audit garden" | Claude compares the note with the repo's pull requests and releases and points out where the note is out of date. |
| "add a todo to renew the domain by the 30th" | Claude files a small todo note with a due date. You tick it off yourself. |
| "what's on my plate?" | Open todos with deadlines first, each project's next step, and tracker issues assigned to you that no project covers. |

You often don't have to ask. Every session is told to update a project's note when it opens or merges a pull request, finishes something or makes a decision.

At the start of a session Claude sees an index like this:

```
Tracked projects (notes in ~/Documents/projects; use the `project` skill):
- Garden Planner aliases: garden | repos: acme/garden-planner | open: ENG-1, ENG-2 | next: get the planting calendar reviewed and merged
- Tax prep (local only) aliases: taxes | repos: - | open: - | next: gather the 1099s
```

And a sync plan looks like this:

```
== Garden Planner  (tracked 2, live 3, since 2026-11-20T17:52)
  outbound transitions:
    - ENG-1: In Progress -> Done via 'set status Done'
  planned creates:
    - CREATE issue in team ENG: Email a weekly watering reminder
  comments to post: none
  inbound:
    - ENG-3: new in Linear (Todo, reporter Sam Rivera): Soil type picker
    - ENG-2: comment from Sam Rivera on 2026-11-21: should this cover first frost too?
  BLOCKED (skipped until fixed in the note): none
  CONFLICTS (left alone; settle each with `project resolve NAME KEY --keep tracker|note`): none
```

Reading it: the note tracks 2 issues and the tracker has 3 in this project. *Outbound* lines are what would be written to the tracker, *inbound* lines are what changed there, *BLOCKED* lists anything in the note that can't be carried out (say, a status the tracker doesn't have), and *CONFLICTS* lists issues that changed on both sides.

A few words used below:

- **vault**: the folder that holds your notes. Any folder works; an Obsidian vault works well.
- **profile**: a small settings file for this machine. It names the vault and your tracker.
- **linked**: a note that names a place in a tracker (for Linear, a team). A note with no link is **local-only**: a private record that is never synced.
- **connector**: an integration that lets Claude itself read and write a service such as Linear.

## A project note

Notes are plain markdown files, one per project, in the `projects/` folder of your vault. If the vault is a git repository, the tool commits each note or todo it changes, on its own, and pushes when the repository has a remote.

```markdown
---
title: Garden Planner
aliases: [garden]
status: active
linear_team: ENG
repos: [acme/garden-planner]
next: get the planting calendar reviewed and merged
stale_days: 7
last_synced: 2026-11-20T17:52:10-05:00
---
# Garden Planner

## Current state
- Sign-in and garden beds are live in production.
- garden-planner#12 (ENG-1) is open for review: the planting calendar.
- Chose a static frost-date table over a weather API: no key to manage, and good enough.

## Questions for me

## Open stories
<!-- jira:stories -->
| key | status | synced | summary | assignee |
|---|---|---|---|---|
| ENG-1 | In Progress | In Progress | Planting calendar | Sam Rivera |
| ENG-2 | Todo | Todo | Frost date lookup | Unassigned |
<!-- /jira:stories -->

## Planned
- [ ] Email a weekly watering reminder

## Comments to post

## Log
- 2026-11-20: note created from Linear (2 open issues)
```

| Part | What it's for |
|---|---|
| `next:` | The one next step. It's what "status" leads with. |
| `status:` | The project's own state, in your words. `done` or `archived` takes the project out of the session index and the report. |
| `aliases:` | Other names you call the project. Claude matches them in your prompts. |
| `repos:` | GitHub repositories, for `audit`. |
| `linear_team:` | The link to a tracker: here, every issue in Linear team ENG. Jira notes use `jira_epic` and `owns` instead. |
| `stale_days:` | `status` warns when a linked note hasn't been synced, or a note with `repos:` hasn't been audited, in this many days. |
| `## Current state` | What is true now, including plans and reasons that live nowhere else. No history. |
| `## Questions for me` | Comments other people left in the tracker since the last sync, for you to answer. |
| The table | The tracker issues this project covers. "Issue" and "story" mean the same thing here; the heading and the `jira:stories` markers keep their older names. |
| `## Planned` | New work. Each `- [ ]` line becomes a tracker issue at the next sync you approve. With no tracker, it's simply your list. |
| `## Comments to post` | `- ENG-1: text` lines that sync posts as comments. |
| `## Log` | Dated history, one line per event. |

You can edit a note by hand. Leave three things to the tool: the table's `synced` column, `last_synced` and `last_audited`. Closed issues stay in the table until you remove them with `project update NAME --drop KEY`.

## Todos

Not everything belongs to a project. A todo is one small note in the vault's `todo/` folder for something you need to do later: a renewal, a follow-up, a step only you can take.

```markdown
---
done: false
title: "Renew the domain"
area: chores
due: 2026-11-30
---
# Renew the domain

The registrar emailed on the 14th. Auto-renew is off since the card changed.
```

Claude writes these and never marks one done. You do that by changing `done: false` to `true`. A todo can have an *area* (a category such as `chores` or `health`), a due date and an `issue:` link to a tracker issue; all three are optional.

If you use Obsidian, a `Todos.base` file in the vault can show todos as tables, with a view per area (a filter such as `area == "chores"`). You create that file yourself, and its views then define the areas Claude chooses from. Without one, any area is accepted.

## How sync works

Sync only applies to a note that is linked to a tracker. For each issue in the table, the tool compares three values: the note's `status`, the note's `synced` (the tracker's status at the last sync) and the tracker's status now.

| What changed since the last sync | Result |
|---|---|
| Only the note | Outbound: the tracker issue moves to the note's status. |
| Only the tracker | Inbound: the note takes the tracker's status. |
| Both, to different statuses | Conflict: nothing changes until you pick a side. |
| Neither, or both to the same status | Nothing to do. |

The note is where you and Claude make changes, and sync publishes them. Changes other people make in the tracker flow back in.

Sync also carries:

- **New issues in the tracker** that fall in the note's scope: they are added to the table.
- **Comments from other people** since the last sync: they land under `## Questions for me`.
- **`## Planned` lines**: each becomes a new issue, assigned to you (the account your API key or connector belongs to), and moves into the table.
- **`## Comments to post` lines**: each is posted and removed.

What keeps this safe:

- `project sync NAME` only prints the plan. It takes `--apply` to write to the tracker and `--pull` to take inbound changes into the note without writing to the tracker.
- Claude is instructed to show you the plan and wait for your yes before `--apply`. That is a rule Claude follows, not a lock: the command itself doesn't ask.
- Each tracker write is recorded in the note before the next one starts. If a run fails halfway, running it again continues from where it stopped, and nothing already recorded is sent again.
- The tool refuses to rewrite a note it can't fully read (a mangled table row, git conflict markers), so a hand-editing slip can't silently lose a row.

## Install

You need Claude Code, Python 3.9 or later, git, and for `audit` the GitHub CLI (`gh`), signed in. It's written for macOS and Linux.

1. **Get the files.** The skill lives in a dotfiles repository; you only need this one folder linked into Claude Code's skills folder.

   ```bash
   git clone https://github.com/moui72/dotfiles ~/dev/dotfiles
   mkdir -p ~/.claude/skills ~/.local/bin
   ln -s ~/dev/dotfiles/claude/skills/project ~/.claude/skills/project
   ln -s ~/.claude/skills/project/scripts/project ~/.local/bin/project
   ```

2. **Check that the tool runs.** If your shell can't find `project`, add `~/.local/bin` to your `PATH`.

   ```bash
   project profile
   ```

   With no settings yet, it reports no tracker and a vault at `~/Documents`: notes go in `~/Documents/projects` and todos in `~/Documents/todo`. To put them elsewhere, do step 6 now, before creating a note.

3. **Register the hooks.** Hooks are commands Claude Code runs at set moments; these are what make sessions aware of your projects. Add this to `~/.claude/settings.json`, merging with any `hooks` you already have, then restart Claude Code.

   ```json
   {
     "hooks": {
       "SessionStart": [
         {"hooks": [{"type": "command", "command": "python3 ~/.claude/skills/project/hooks/project_context.py", "timeout": 10}]}
       ],
       "UserPromptSubmit": [
         {"hooks": [{"type": "command", "command": "python3 ~/.claude/skills/project/hooks/project_context.py", "timeout": 10}]}
       ],
       "Stop": [
         {"hooks": [{"type": "command", "command": "python3 ~/.claude/skills/project/hooks/project_stop.py", "timeout": 10}]}
       ]
     }
   }
   ```

4. **Create your first note.** Run one of these. A name or alias needs at least four characters to be matched in your prompts.

   ```bash
   # no tracker: a private record
   project init 'Garden Planner' --alias garden --repo acme/garden-planner

   # linked to a Linear team (needs an API key first; see Trackers)
   project init 'Garden Planner' --alias garden --repo acme/garden-planner --tracker linear --team ENG

   # linked to a Jira epic (needs your own client; see Trackers)
   project init 'Garden Planner' --alias garden --tracker jira --epic GP-1 --owns 'parent = GP-1'
   ```

   The command prints the note's path. For a linked note, the table starts with the open issues. With no API key but a Linear connector in Claude, ask Claude to create the note ("set up a project note for Linear team ENG") and it will fetch the issues itself.

5. **Try it.** Start a new Claude Code session and say "status on garden", then "update garden: ..." with whatever is true. Claude fills in the current state and the next step.

6. **Change the settings** (optional). Settings live in a *profile*, a JSON file at `~/.config/project-skill/profile.json`. It is per machine, so a work laptop and a personal one can differ.

   ```bash
   mkdir -p ~/.config/project-skill
   cp ~/.claude/skills/project/profile.example.json ~/.config/project-skill/profile.json
   ```

   | Key | Meaning | Default |
   |---|---|---|
   | `vault_dir` | The folder that holds `projects/` and `todo/`. | `~/Documents` |
   | `notes_dir` | Where project notes live, if not `<vault_dir>/projects`. | |
   | `tracker` | The default tracker for new and existing notes: `none`, `linear` or `jira`. | `none` |
   | `github_org` | The owner assumed when a note mentions a pull request as `repo#123`. | |
   | `issue_url` | A link template for issue keys in todos, such as `https://linear.app/acme/issue/{key}`. Without it, a todo's `--issue` must be a full URL. | |
   | `issue_field` | The frontmatter field a todo stores that link in. | `issue` |
   | `done_statuses` | Status names that count as finished. | Done, Canceled, Duplicate, Closed and similar |
   | `in_flight_statuses` | Status names that mean someone is working on it. `audit` flags these when no pull request exists. | In Progress, In Review |
   | `instructions` | A markdown file of your own conventions, which Claude reads before syncing. | |
   | `kick` | A shell command for `project kick`, such as refreshing a login. | |
   | `linear`, `jira` | Tracker settings; see below. | |

These environment variables override the profile when set: `OBSIDIAN_VAULT` (the vault), `PROJECT_NOTES_DIR`, `PROJECT_TRACKER`, and `PROJECT_SKILL_PROFILE` (the profile's path).

To uninstall, remove the two symlinks and the three hook entries. Your notes are ordinary files and stay where they are. Settings and scratch files are in `~/.config/project-skill`, `~/.cache/project-skill` and `~/.claude/state/project_stop`.

## Trackers

| Tracker | A note is linked by | What you need |
|---|---|---|
| none | (nothing) | Nothing. Notes, todos, audit and the report all work. |
| Linear | `linear_team`, and optionally `linear_project` | A personal API key, or a Linear connector in Claude. |
| Jira Cloud | `jira_epic`, `jira_project` and `owns` | Your own client code. See below. |

A note's link decides its tracker: a note with `linear_team` syncs with Linear on any machine. The profile's `tracker` is the default that `project init` uses; pass `--tracker` to choose another for one note. `tracker: none` in a note's frontmatter keeps it private even if it has a link. So one machine can hold projects from different trackers alongside private ones.

**Linear.** A note covers every issue in its team, or only one Linear project's issues if you also pass `--project 'Name'`. On a busy shared team, name a project, or the table will hold the whole team's open issues. Create a personal API key in Linear under Settings, Security & access. Then either set `LINEAR_API_KEY` in your shell, or save the key to `~/.config/project-skill/linear-api-key` and run `chmod 600` on it. To read it from a password manager instead, set `"linear": {"api_key_cmd": "your command"}` in the profile.

**Linear without a key.** If your Claude has a Linear connector, sync works with no API key. The tool can't use the connector itself, so Claude fetches the recent issues, hands them to the tool as a file, and makes the changes you approve. It is slower than a key and only works inside a Claude session.

**Jira.** The Jira backend expects a file named `_client.py` that you provide, in the folder named by the profile's `jira.client_dir`. It must supply a logged-in client from the `atlassian-python-api` package; `scripts/backends/jira.py` says exactly what. A Jira note covers the issues matched by `owns`, which is a JQL query such as `parent = KEY-1`. The automated tests cover Linear and not Jira.

## Commands

Claude runs these for you, and you can run them yourself. `NAME` is a note's title, file name or alias, or any part of one that matches a single project.

```bash
project list                                   # one line per project
project status NAME                            # the note, how it's linked, and staleness warnings
project report                                 # todos, every project's next step, your unclaimed issues
project init 'Title' [--alias A] [--repo owner/repo] [--tracker T] [--team KEY [--project P]]
project update NAME [--next TEXT] [--log TEXT] [--set KEY=STATUS] [--drop KEY]
project todo 'Title' [--area A] [--due YYYY-MM-DD] [--issue KEY]
project audit NAME [--since YYYY-MM-DD]        # read-only: the note against pull requests and releases
                                               # (--local: don't ask the tracker; use it when there's no API key)
project audit NAME --stamp                     # record that the note was brought up to date
project sync [NAME]                            # print the plan; with no NAME, for every linked note
project sync NAME --pull                       # take inbound changes; never writes to the tracker
project sync NAME --apply                      # carry out the plan: writes to the tracker
project resolve NAME KEY --keep tracker|note   # settle a conflict
project profile                                # the settings in effect
```

`project --help` lists the rest, including the connector-mode commands.

## What the hooks do

- **`hooks/project_context.py`** runs when a session starts and on each prompt. At the start it gives Claude the project index shown above and the rule to keep notes current at checkpoints. On a prompt, or when the session's git branch is named for an issue (`sam/eng-1-planting-calendar`), it adds one line pointing at the project's note. It reads only your local notes: no network, and nothing is sent anywhere.
- **`hooks/project_stop.py`** runs when Claude is about to finish a turn. If the session opened, merged or marked ready a pull request for a linked project and hasn't run a sync since, it asks Claude once to update the note and show you the sync plan.

Neither hook can fail a session: any error is printed and ignored. The index is one line per active project and appears in every session, whatever repository you're in.

## Limits

- It is one person's view. Issues created from `## Planned` are assigned to you, and nothing here manages other people's work.
- Titles and aliases shorter than four characters aren't matched in prompts, to avoid false hits.
- A pull request counts toward an issue only when the issue's key is in its title, branch name or the first line of its description.
- A merged pull request is treated as evidence that an issue is done, not proof. Claude is told to ask you before marking anything Done.
- A project has no archive command. Set `status: done` in its note to take it out of the index and the report, or move the file out of the folder.
- Notes sync between machines only through whatever you use for the folder, such as git.
- A sync reads every issue in the note's scope, so it is slow for a note that covers a very large team. Narrow it with a Linear project.

## Development

From the root of the dotfiles repository (needs `pytest`):

```bash
python3 -m pytest claude/skills/project/tests
```

The tests run the command-line tool, the Linear backend and connector mode against an in-memory fake of Linear. They need no key and no network.

| Path | Purpose |
|---|---|
| `SKILL.md` | What Claude reads: what each request means and the rules. |
| `scripts/project` | The command you run; a wrapper for `project.py`. |
| `scripts/project.py` | The command-line tool. |
| `scripts/notes.py` | The note format, shared by the tool and the hooks. |
| `scripts/skill_profile.py` | Loads the profile. |
| `scripts/backends/` | One module per tracker: `none.py`, `linear.py`, `jira.py`. `snapshot.py` is connector mode. To add a tracker, copy `linear.py`; `__init__.py` documents the interface. |
| `hooks/` | The session hooks. |
| `profile.example.json` | A profile to copy. |
| `tests/` | The tests. |
