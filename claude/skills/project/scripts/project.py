#!/usr/bin/env python3
"""project: one markdown note per project, optionally kept in step with an issue tracker.

The note is the source of truth; the tracker, if any, is the published view. `sync` is a dry run
unless --apply (writes to the tracker) or --pull (changes only the note) is given. Run
`project COMMAND --help` for a command's flags.

The tool owns the frontmatter, the managed issue table, and these sections: `## Planned`
(`- [ ] summary` becomes a new issue), `## Comments to post` (`- KEY: text` is posted),
`## Questions for me` (others' comments land here) and `## Log`. Settings come from the
per-machine profile (skill_profile.py); a note's own `tracker:` overrides the default tracker.
In connector mode an agent fetches the tracker's data and makes the writes (backends/snapshot.py).
"""
import argparse
import json
import os
import re
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import notes  # noqa: E402
import skill_profile  # noqa: E402
from backends import linked, load_backend, tracker_name  # noqa: E402

PROFILE = skill_profile.load()
PROJECTS = PROFILE["notes_dir"]
IN_FLIGHT = tuple(s.lower() for s in PROFILE["in_flight_statuses"])
CACHE = Path("~/.cache/project-skill").expanduser()  # scratch: the sync lock and connector-mode files
KEY_RE, BEGIN, END = notes.KEY_RE, notes.BEGIN, notes.END


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def today():
    return now_iso()[:10]


_BACKENDS = {}
CONNECTOR = {"snapshot": None, "results": None}  # set from --snapshot/--results: read the tracker from a file


def tracker(meta=None, name=None):
    """The backend for a note (its own `tracker:` or the profile's default), one instance per tracker.
    In connector mode it is the snapshot backend standing in for that tracker."""
    name = name or tracker_name(profile=PROFILE, meta=meta)
    via = (name, CONNECTOR["snapshot"], CONNECTOR["results"]) if name != "none" else (name, None, None)
    if via not in _BACKENDS:
        if via[1]:
            from backends import snapshot
            _BACKENDS[via] = snapshot.Backend(profile=PROFILE, real=name, snapshot=via[1], results=via[2])
        else:
            _BACKENDS[via] = load_backend(profile=PROFILE, name=name)
    return _BACKENDS[via]


def is_linked(meta):
    """A note with no link to its tracker is local-only, even when this machine has a tracker."""
    return linked(profile=PROFILE, meta=meta)


def is_closed(issue):
    """Closed, by the tracker's own word when the backend gives it, else by the profile's done_statuses."""
    return issue["closed"] if issue.get("closed") is not None else notes.is_closed(status=issue["status"], profile=PROFILE)


# ---------- note format (notes.py owns it; these add the tool's error handling) ----------

def parse_note(path):
    try:
        return notes.load(path)
    except notes.BadNote as e:
        sys.exit(str(e))


def stamp(meta, key, path="note"):
    try:
        return notes.when(meta=meta, key=key, path=path)
    except notes.BadNote as e:
        sys.exit(str(e))


def read_table(text):
    return notes.read_table(text)[0]


def check_writable(path):
    try:
        notes.check_writable(text=path.read_text(), path=path)
    except notes.BadNote as e:
        sys.exit(str(e))


def section_lines(body, name, pattern):
    """Lines of a section that match `pattern`, as (the raw line, its groups)."""
    m = re.search(rf"^## {re.escape(name)}\n(.*?)(?=^## |\Z)", body, re.S | re.M)
    return [(x.group(0), x.groups()) for x in re.finditer(pattern, m.group(1), re.M)] if m else []


def read_planned(body):
    """-> [(raw line, summary)]"""
    return [(raw, g[0].strip()) for raw, g in section_lines(body=body, name="Planned", pattern=r"^- \[ \] +(.+)$")]


def read_comments_to_post(body):
    """-> [(raw line, key, text)]"""
    return [(raw, g[0], g[1].strip()) for raw, g in
            section_lines(body=body, name="Comments to post", pattern=rf"^- ({KEY_RE}): +(.+)$")]


def set_row(text, key, **cols):
    rows = read_table(text)
    rows.setdefault(key, {"status": "", "synced": "", "summary": "", "assignee": None}).update(cols)
    return write_table(text, rows)


def edit_section(text, name, fn):
    pat = rf"^## {re.escape(name)}\n(.*?)(?=^## |\Z)"
    if not re.search(pat, text, re.S | re.M):
        text = text.rstrip("\n") + f"\n\n## {name}\n"
    m = re.search(pat, text, re.S | re.M)
    new = fn(m.group(1).strip("\n").splitlines())
    return text[: m.start(1)] + ("\n".join(new) + "\n\n" if new else "\n") + text[m.end(1):]


def add_line(text, name, line):
    return edit_section(text=text, name=name, fn=lambda ls: [*ls, line])


def drop_line(text, name, line):
    return edit_section(text=text, name=name, fn=lambda ls: [l for l in ls if l != line])


def set_meta(text, key, value):
    """Set a frontmatter key, adding it at the end of the frontmatter when it isn't there."""
    head, sep, rest = text.partition("\n---\n")
    if re.search(rf"^{key}:.*$", head, re.M):
        head = re.sub(rf"^{key}:.*$", lambda _: f"{key}: {value}", head, count=1, flags=re.M)
    else:
        head += f"\n{key}: {value}"
    return head + sep + rest


def all_notes():
    """Every project note. A markdown file with no frontmatter isn't one and is skipped."""
    return [p for p in sorted(PROJECTS.glob("*.md")) if notes.split(p.read_text()) is not None] if PROJECTS.exists() else []


def active_notes():
    return [p for p in all_notes() if notes.is_active(meta=parse_note(p)[0])]


def resolve(name):
    want = name.strip().lower()
    hits = []
    for p in all_notes():
        meta, _ = parse_note(p)
        names = [meta["title"], p.stem, meta.get("jira_epic", "")] + meta.get("aliases", [])
        if want in [n.lower() for n in names if n]:
            return p
        if any(want in n.lower() for n in names if n):
            hits.append(p)
    if len(hits) == 1:
        return hits[0]
    sys.exit(f"{'ambiguous' if hits else 'no project matches'} {name!r}: {[h.stem for h in hits] or [p.stem for p in all_notes()]}")


def git(path, *args):
    return subprocess.run(["git", "-C", str(path), *args], capture_output=True, text=True)


def commit_note(path, message, push=True):
    """Commit only this file, if it is in a git repo, and push when the repo has an upstream.
    push=False (unattended runs) leaves the commit for the next interactive push."""
    run = lambda *a: git(path.parent, *a)  # noqa: E731
    if run("rev-parse", "--is-inside-work-tree").returncode:
        return
    run("add", "--", str(path))
    if run("diff", "--cached", "--quiet", "--", str(path)).returncode == 0:
        return
    r = run("commit", "-m", message, "--", str(path))
    if r.returncode:
        print(f"commit failed (the note is saved, but uncommitted): {r.stderr.strip()}")
        return
    if not push or run("rev-parse", "--abbrev-ref", "@{u}").returncode:  # no upstream: a local-only notes repo
        return
    if run("push").returncode:
        if run("pull", "--rebase").returncode:
            run("rebase", "--abort")
            print(f"PUSH FAILED: the remote has changes that conflict with yours; the commit is local. Resolve in {path.parent}")
            return
        r = run("push")
        print("pushed after rebase" if r.returncode == 0 else f"PUSH FAILED: {r.stderr.strip()}")


def save_note(path, text, message):
    path.write_text(text)
    commit_note(path=path, message=message)


# ---------- plan ----------

def make_plan(tr, path):
    """Compare the note with the tracker. Reads only; `apply_plan` does the writing."""
    check_writable(path=path)
    meta, body = parse_note(path)
    since = stamp(meta=meta, key="last_synced", path=path) or sys.exit(f"{path}: no `last_synced` in the frontmatter")
    started = now_iso()  # before the fetch, so nothing that changes during it is skipped next time
    table = read_table(body)
    live = tr.owned(meta=meta)
    partial = getattr(tr, "partial", False)  # connector mode: `live` holds only what changed since the last sync
    epic = meta.get("jira_epic")
    plan = {"meta": meta, "path": str(path), "live": live, "started": started, "lines": {}, "transitions": [], "creates": [],
            "comments": [], "pull_status": [], "new_stories": [], "questions": [], "fyi": [], "conflicts": [], "blocked": []}
    same = lambda a, b: a.strip().lower() == b.strip().lower()  # noqa: E731

    for key, row in table.items():
        j = live.get(key)
        local_changed = not same(row["status"], row["synced"])
        if partial and (not j or (not local_changed and j["updated"] <= since)):
            # Not in the snapshot, or in it but not touched since the last sync (a reused snapshot):
            # the tracker's side is unchanged. A local change can't be pushed blind, though.
            if local_changed:
                plan["blocked"].append(f"{key}: changed in the note ({row['synced']} -> {row['status']}) but missing from the "
                                       "snapshot; fetch this issue too and add it")
            continue
        if not j:
            gone = f"{key}: no longer in this project's scope in {tr.name} (moved, archived or deleted); `update NAME --drop {key}` removes its row"
            if not notes.is_closed(status=row["status"], profile=PROFILE) and gone not in body:  # say it once
                plan["fyi"].append(gone)
            continue
        js = j["status"]
        remote_changed = not same(js, row["synced"])
        if local_changed and remote_changed and not same(row["status"], js):
            plan["conflicts"].append(f"{key}: note {row['status']!r}, {tr.name} {js!r}, last synced {row['synced']!r}")
        elif local_changed and not remote_changed:
            via = tr.transition_via(key=key, to=row["status"])
            if via:
                plan["transitions"].append({"key": key, "frm": row["synced"], "to": row["status"], "via": via})
            else:
                plan["blocked"].append(f"{key}: {tr.name} has no way to reach {row['status']!r} from {row['synced']!r} "
                                       "(check the status name)")
        elif remote_changed:
            plan["pull_status"].append({"key": key, "status": js, "frm": row["synced"]})
        if row.get("assignee") not in (None, "?") and row["assignee"] != j["assignee"]:
            plan["fyi"].append(f"{key}: assignee changed {row['assignee']} -> {j['assignee']}")

    for key, j in live.items():
        if key not in table and key != epic and not is_closed(issue=j):
            plan["new_stories"].append({"key": key, "status": j["status"], "summary": j["summary"],
                                        "reporter": j["reporter"], "assignee": j["assignee"]})
    # Scan every owned issue, closed ones included, but only those touched since the last
    # sync: a new comment bumps `updated`, so this skips most comment fetches.
    me = tr.me()
    for key, j in live.items():
        if j["updated"] <= since:
            continue
        for day, who, text in tr.comments_since(key=key, since=since, me=me):
            plan["questions"].append({"key": key, "day": day, "who": who, "text": text})

    existing = {i["summary"].strip().lower() for i in live.values()} | {r["summary"].strip().lower() for r in table.values()}
    for raw, s in read_planned(body):
        if re.match(rf"{KEY_RE}\b", s):
            plan["blocked"].append(f"planned {s!r}: starts with an issue key, so it isn't new work; move it out of ## Planned")
        elif s.lower() in existing or s in plan["creates"]:
            plan["blocked"].append(f"planned {s!r}: an issue with this exact summary already exists in this project")
        else:
            plan["creates"].append(s)
            plan["lines"]["create", s] = raw
    for raw, key, text in read_comments_to_post(body):
        if key in live or (partial and key in table):
            plan["comments"].append({"key": key, "text": text})
            plan["lines"]["comment", key, text] = raw
        else:
            plan["blocked"].append(f"comment on {key}: that issue isn't in this project's scope")
    return plan


def print_plan(plan, tr):
    meta = plan["meta"]
    print(f"== {meta['title']}  (tracked {len(read_table(Path(plan['path']).read_text()))}, live {len(plan['live'])}, since {meta['last_synced'][:16]})")
    sections = [
        ("outbound transitions", [f"{t['key']}: {t['frm']} -> {t['to']} via {t['via']!r}" for t in plan["transitions"]]),
        ("planned creates", [f"CREATE {tr.create_target(meta=meta)}: {s}" for s in plan["creates"]]),
        ("comments to post", [f"{c['key']}: {c['text']}" for c in plan["comments"]]),
        ("inbound", [f"{p['key']}: {tr.name} moved {p['frm']} -> {p['status']}" for p in plan["pull_status"]]
         + [f"{n['key']}: new in {tr.name} ({n['status']}, reporter {n['reporter']}): {n['summary']}" for n in plan["new_stories"]]
         + [f"{q['key']}: comment from {q['who']} on {q['day']}: {q['text']}" for q in plan["questions"]]
         + plan["fyi"]),
        ("BLOCKED (skipped until fixed in the note)", plan["blocked"]),
        ("CONFLICTS (left alone; settle each with `project resolve NAME KEY --keep tracker|note`)", plan["conflicts"]),
    ]
    for title, items in sections:
        print(f"  {title}: {'none' if not items else ''}")
        for i in items:
            print(f"    - {i}")


# ---------- apply ----------

def apply_plan(tr, path, plan, only, commit, pull_only=False, push=True):
    """Carry out a plan. Each tracker write is saved to the note before the next one, and a failure
    stops the run before `last_synced` moves, so a re-run picks up where this one stopped."""
    meta = plan["meta"]
    keys = set(only) if only else None
    done = []
    text = path.read_text
    save = path.write_text
    log = lambda t, line: add_line(text=t, name="Log", line=f"- {today()}: {line}")  # noqa: E731

    for t in ([] if pull_only else plan["transitions"]):
        if keys and t["key"] not in keys:
            continue
        tr.transition(key=t["key"], to=t["to"])
        save(log(set_row(text(), t["key"], synced=t["to"]), f"{t['key']} {t['frm']} -> {t['to']} (pushed to {tr.name})"))
        done.append(f"transitioned {t['key']} -> {t['to']}")

    for c in ([] if pull_only else plan["comments"]):
        if keys and c["key"] not in keys:
            continue
        tr.comment(key=c["key"], text=c["text"])
        save(log(drop_line(text=text(), name="Comments to post", line=plan["lines"]["comment", c["key"], c["text"]]),
                 f"commented on {c['key']}"))
        done.append(f"commented on {c['key']}")

    if not keys:  # a full run; --only stops after the named keys' outbound writes
        my_name = tr.my_name() if plan["creates"] and not pull_only else None
        for s in ([] if pull_only else plan["creates"]):
            made = tr.create(meta=meta, summary=s)
            t = set_row(drop_line(text=text(), name="Planned", line=plan["lines"]["create", s]), made["key"],
                        status=made["status"], synced=made["status"], summary=s, assignee=my_name)
            save(log(t, f"created {made['key']}: {s}"))
            done.append(f"created {made['key']}: {s}")

        t = text()
        for p in plan["pull_status"]:
            t = set_row(t, p["key"], status=p["status"], synced=p["status"])
            done.append(f"pulled {p['key']} -> {p['status']}")
        for n in plan["new_stories"]:
            t = set_row(t, n["key"], status=n["status"], synced=n["status"], summary=n["summary"], assignee=n["assignee"])
            done.append(f"adopted {n['key']}")
        for q in plan["questions"]:
            t = add_line(text=t, name="Questions for me", line=f"- [ ] {q['day']} {q['who']} on [{q['key']}]({tr.url(key=q['key'])}): {q['text']}")
            done.append(f"recorded comment from {q['who']} on {q['key']}")
        rows = read_table(t)
        for key, row in rows.items():
            j = plan["live"].get(key)
            if not j:
                continue
            row["assignee"] = j["assignee"]
            if row["status"].lower() == row["synced"].lower() == j["status"].lower():
                row["status"] = row["synced"] = j["status"]  # the tracker's spelling of the status
        t = write_table(t, rows)
        for f in plan["fyi"]:
            t = log(t, f)
            done.append(f"noted: {f}")
        # A snapshot is older than now: advance only to when it was taken, so nothing in between is skipped.
        save(set_meta(text=t, key="last_synced", value=getattr(tr, "as_of", None) or plan["started"]))

    if commit:
        commit_note(path=path, message=f"project: sync {meta['title']} ({len(done)} changes)", push=push)
    head = "applied (only the named keys; no creates or inbound, last_synced unchanged):" if keys else \
        f"pulled (no {tr.name} writes):" if pull_only else "applied:"
    print(head, *(done or ["nothing to change"]), sep="\n  - ")
    return done


def write_table(text, rows):
    head, rest = text.split(BEGIN, 1)
    return head + BEGIN + "\n" + notes.render_table(rows) + "\n" + END + rest.split(END, 1)[1]


# ---------- audit: note vs code ----------

def gh_json(*args):
    """A `gh` call's JSON, or None after printing why it failed (so a failure never reads as "nothing found")."""
    try:
        r = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        print(f"   gh {' '.join(args[:2])} failed: {e}")
        return None
    if r.returncode:
        print(f"   gh {' '.join(args[:2])} failed: {(r.stderr.strip().splitlines() or ['no output'])[-1]}")
        return None
    return json.loads(r.stdout or "null")


def pr_keys(pr, known):
    """The tracked issues a PR names in its title, branch, or the first line of its body."""
    first = next((l for l in (pr.get("body") or "").splitlines() if l.strip()), "")
    text = f"{pr['title']} {pr.get('headRefName', '')} {first}"
    found = {m.upper() for m in re.findall(r"(?<![A-Za-z0-9])([A-Za-z][A-Za-z0-9]*-\d+)(?![A-Za-z0-9])", text)}
    return sorted(found & set(known))


def cmd_audit(args):
    path = resolve(args.name)
    meta, body = parse_note(path)
    if args.stamp:
        save_note(path=path, text=set_meta(text=path.read_text(), key="last_audited", value=now_iso()),
                  message=f"project: audited {meta['title']}")
        print(f"stamped last_audited on {path.name}")
        return
    repos = meta.get("repos", [])
    since = args.since or (meta.get("last_audited") or meta.get("last_synced") or today())[:10]
    table = read_table(body)
    synced = is_linked(meta=meta) and not args.local
    issues = dict(table)
    if synced:  # the tracker's summaries, and its status for issues the note doesn't hold yet
        for k, j in tracker(meta=meta).owned(meta=meta).items():
            issues[k] = {"summary": j["summary"], "status": table[k]["status"] if k in table else j["status"]}
    print(f"== audit: {meta['title']}  (PRs merged since {since}; repos: {', '.join(repos) or 'none'})")
    if not repos:
        print("  no `repos:` in frontmatter; only the note-mention check runs")

    by_key, have_prs = {}, False
    fields = "number,title,headRefName,body,author,updatedAt,isDraft,mergedAt"
    for repo in repos:
        short = repo.split("/")[-1]
        opened = gh_json("pr", "list", "-R", repo, "--state", "open", "--limit", "100", "--json", fields)
        merged = gh_json("pr", "list", "-R", repo, "--state", "merged", "--search", f"merged:>={since}",
                         "--limit", "200", "--json", fields)
        if opened is None or merged is None:
            print(f"\n-- {repo}: could not read its PRs; nothing below covers this repo")
            continue
        have_prs = True
        print(f"\n-- {repo}: {len(opened)} open, {len(merged)} merged since {since}"
              + (" (list limits reached; there may be more)" if len(opened) == 100 or len(merged) == 200 else ""))
        rel = gh_json("release", "list", "-R", repo, "--limit", "1", "--json", "tagName,publishedAt")
        if rel:
            print(f"   latest release {rel[0]['tagName']} ({rel[0]['publishedAt'][:10]})")
        for state, prs in (("open", opened), ("merged", merged)):
            for pr in sorted(prs, key=lambda x: x["number"]):
                keys = pr_keys(pr=pr, known=issues)
                for k in keys:
                    by_key.setdefault(k, []).append((short, pr["number"], state))
                when = f"upd {pr['updatedAt'][:10]}" if state == "open" else f"merged {(pr.get('mergedAt') or '')[:10]}"
                print(f"   {state:6} {short}#{pr['number']}{' [draft]' if pr['isDraft'] else ''} {pr['title'][:80]} "
                      f"({pr['author']['login']}, {when}){' -> ' + ', '.join(keys) if keys else ''}")

    if have_prs:
        flags, quiet, openprs = [], [], []
        for k in sorted(issues, key=lambda x: (x.split("-")[0], int(x.split("-")[1]))):
            status = issues[k]["status"]
            if k == meta.get("jira_epic") or notes.is_closed(status=status, profile=PROFILE):
                continue
            prs = by_key.get(k, [])
            refs = lambda want: ", ".join(f"{r}#{n}" for r, n, s_ in prs if s_ == want)  # noqa: E731
            if refs("open"):
                openprs.append(f"{k} [{status}]: open {refs('open')}")
            elif prs:
                flags.append(f"{k} [{status}]: all PRs merged ({refs('merged')}): {issues[k]['summary'][:60]}")
            elif status.lower() in IN_FLIGHT:
                quiet.append(f"{k} [{status}]: in flight but no PR found: {issues[k]['summary'][:60]}")
        for title, items in (("OPEN ISSUES WHOSE PRs ARE ALL MERGED (candidates for Done)", flags),
                             ("open issues with an open PR", openprs),
                             ("in-flight issues with no PR found", quiet)):
            print(f"\n{title}: {'none' if not items else ''}")
            for i in items:
                print(f"  - {i}")

    # PR references in the note whose state contradicts nearby "open" wording.
    # `owner/repo#N` always counts; a bare `repo#N` takes its owner from `repos:`, else the profile's github_org.
    owners = {r.split("/")[-1]: r.split("/")[0] for r in repos if "/" in r}  # a bare `repo#N` belongs to the note's own repo
    print("\nNOTE PR REFERENCES:")
    states = {}
    for line in body.splitlines():
        line = re.sub(r"\]\([^)]*\)", "]", line)  # drop markdown link targets so wording stays close to the reference
        for m in re.finditer(r"\b(?:([\w.-]+)/)?([a-z][\w.-]+)#(\d+)\b", line):
            repo, num = m.group(2), m.group(3)
            owner = m.group(1) or owners.get(repo) or PROFILE["github_org"]
            if not owner:
                continue
            if (owner, repo, num) not in states:
                states[owner, repo, num] = gh_json("pr", "view", num, "-R", f"{owner}/{repo}", "--json", "state,mergedAt,title")
            v = states[owner, repo, num]
            if not v:
                continue
            win = line[max(0, m.start() - 60): m.end() + 60]  # wording near this reference only
            says_open = bool(re.search(r"\bopen\b", win, re.I)) and not re.search(r"\bopen(ed)? (PR )?(not|yet)|not open", win, re.I)
            says_merged = bool(re.search(r"\b(merged|released|deployed|done)\b", win, re.I))
            if v["state"] != "OPEN" and says_open:
                print(f"  {repo}#{num} is {v['state']} {(v.get('mergedAt') or '')[:10]}, but the note says open: ...{win.strip()}...")
            elif v["state"] == "OPEN" and says_merged and not says_open:
                print(f"  {repo}#{num} is still OPEN, but the note says merged/done: ...{win.strip()}...")
    print(f"  ({sum(1 for v in states.values() if v)} PR references checked)")
    print(f"\nNext: bring the note up to date with `project update {path.stem} ...`, "
          + ("run `sync` for the tracker plan, " if synced else "")
          + "then `audit --stamp`.")


# ---------- commands ----------

def cmd_update(args):
    """The routine edits to a note, made by the tool so the format stays right: next:, a Log line, status cells."""
    path = resolve(args.name)
    check_writable(path=path)
    meta, _ = parse_note(path)
    t, did = path.read_text(), []
    for change in args.set or []:
        key, sep, status = change.partition("=")
        key, status = key.strip().upper(), status.strip()
        if not sep or not status:
            sys.exit(f"--set takes KEY=STATUS (got {change!r})")
        if key not in read_table(t):
            sys.exit(f"{key} isn't in {path.stem}'s table")
        t = set_row(t, key, status=status)  # never the synced cell: sync compares the two
        did.append(f"{key} -> {status}")
    for key in [k.strip().upper() for k in args.drop or []]:
        rows = read_table(t)
        if key not in rows:
            sys.exit(f"{key} isn't in {path.stem}'s table")
        gone = rows.pop(key)
        t = add_line(text=write_table(t, rows), name="Log", line=f"- {today()}: dropped {key} from the table ({gone['status']}): {gone['summary']}")
        did.append(f"dropped {key}")
    if args.next is not None:
        t = set_meta(text=t, key="next", value=" ".join(args.next.split()))
        did.append("next")
    for line in args.log or []:
        t = add_line(text=t, name="Log", line=f"- {today()}: {' '.join(line.split())}")
        did.append("log")
    if not did:
        sys.exit("update: nothing to do; pass --next, --log, --set or --drop")
    if args.no_commit:
        path.write_text(t)
    else:
        save_note(path=path, text=t, message=f"project: update {meta['title']}")
    print(f"updated {path} ({', '.join(did)})" + (f". `project sync {path.stem}` shows the tracker plan."
                                                   if args.set and is_linked(meta=meta) else ""))


PROPOSAL_RE = r"^- \[ \] ({key}): (.+?) -> (.+?): (.*)$"


def find_proposal(body, key):
    s = re.search(r"^## Proposed status changes\n(.*?)(?=^## |\Z)", body, re.S | re.M)
    m = re.search(PROPOSAL_RE.format(key=re.escape(key)), s.group(1), re.M) if s else None
    if not m:
        sys.exit(f"no proposal for {key} under ## Proposed status changes")
    return m


def cmd_accept(args):
    """Accept a proposal: set the issue's status cell to its target; the next `sync` pushes it."""
    path = resolve(args.name)
    check_writable(path=path)
    meta, body = parse_note(path)
    t = path.read_text()
    m = find_proposal(body=body, key=args.key)
    target = m.group(3).strip()
    if args.key not in read_table(t):
        sys.exit(f"{args.key} isn't in the table")
    t = drop_line(text=set_row(t, args.key, status=target), name="Proposed status changes", line=m.group(0))
    save_note(path=path, text=add_line(text=t, name="Log", line=f"- {today()}: accepted proposal {args.key} -> {target}"),
              message=f"project: accept {args.key} -> {target}")
    print(f"{args.key} status cell -> {target!r}." + (f" Run `project sync {path.stem}` to see the tracker plan, then --apply."
                                                      if is_linked(meta=meta) else ""))


def cmd_reject(args):
    path = resolve(args.name)
    m = find_proposal(body=parse_note(path)[1], key=args.key)
    t = drop_line(text=path.read_text(), name="Proposed status changes", line=m.group(0))
    save_note(path=path, text=add_line(text=t, name="Log", line=f"- {today()}: rejected proposal {args.key} -> {m.group(3).strip()}"),
              message=f"project: reject proposal for {args.key}")
    print(f"dropped the proposal for {args.key}")


def cmd_resolve(args):
    """Settle a conflict: --keep tracker takes the tracker's status; --keep note pushes the note's on the next sync."""
    path = resolve(args.name)
    check_writable(path=path)
    t = path.read_text()
    row = read_table(t).get(args.key) or sys.exit(f"{args.key} isn't in the table")
    meta = parse_note(path)[0]
    if not is_linked(meta=meta):
        sys.exit(f"{path.stem} is local-only: there is no tracker status to resolve against")
    tr = tracker(meta=meta)
    js = tr.get(key=args.key)["status"]
    if args.keep == "tracker":
        t = set_row(t, args.key, status=js, synced=js)
        msg = f"took {tr.name}'s {js!r}"
    else:
        t = set_row(t, args.key, synced=js)
        msg = f"kept the note's {row['status']!r}; the next sync plans the move from {js!r}, for the user's yes"
    save_note(path=path, text=add_line(text=t, name="Log", line=f"- {today()}: resolved conflict on {args.key}: {msg}"),
              message=f"project: resolve conflict on {args.key}")
    print(f"{args.key}: {msg}")


def cmd_profile(args):
    print(f"profile file: {PROFILE['path'] or f'(none at {skill_profile.profile_path()}; defaults apply)'}")
    print("(`tracker` is the default; a note's own `tracker:` frontmatter overrides it)")
    for k in ("vault_dir", "notes_dir", "tracker", "issue_url", "issue_field", "github_org", "done_statuses", "in_flight_statuses", "instructions", "kick"):
        print(f"{k}: {PROFILE[k]}")


def cmd_kick(args):
    if not PROFILE["kick"]:
        sys.exit("no `kick` command in this machine's profile")
    sys.exit(subprocess.run(["bash", "-c", PROFILE["kick"]]).returncode)


def cmd_list(args):
    for p in all_notes():
        meta, _ = parse_note(p)
        print(f"{p.stem:30} {meta.get('status', '?'):16} next: {meta.get('next') or '-'}")


def link_text(meta):
    """How a note is tied to its tracker, in a few words."""
    if not is_linked(meta=meta):
        return "local only (no tracker link)"
    return f"{tracker_name(profile=PROFILE, meta=meta)} ({', '.join(f'{k}: {v}' for k, v in link_meta(meta=meta).items())})"


def stale_flags(meta, path="note"):
    """Why a note may be out of date: an old sync (linked notes) or an old or missing code audit (notes with repos)."""
    limit, now, flags = notes.stale_days(meta=meta), datetime.now().astimezone(), []
    synced = stamp(meta=meta, key="last_synced", path=path)
    if is_linked(meta=meta) and synced and (now - synced).days > limit:
        flags.append(f"synced {(now - synced).days}d ago")
    if meta.get("repos"):
        audited = stamp(meta=meta, key="last_audited", path=path)
        if not audited or (now - audited).days > limit:
            flags.append(f"audited {(now - audited).days}d ago" if audited else "never audited")
    return flags


def cmd_status(args):
    p = resolve(args.name)
    meta, body = parse_note(p)
    flags = stale_flags(meta=meta, path=p)
    print(p)
    print(f"status: {meta.get('status') or '?'} | tracker: {link_text(meta=meta)} | next: {meta.get('next') or '-'}"
          + (f"\n** STALE: {', '.join(flags)} (run `sync` or `audit`) **" if flags else ""))
    print(body)


# ---------- todos: notes in <vault_dir>/todo (the script owns the format) ----------

def todo_areas():
    """The closed area vocabulary: every area with its own view in Todos.base."""
    base = PROFILE["vault_dir"] / "Todos.base"
    return sorted(set(re.findall(r'area == "([^"]+)"', base.read_text()))) if base.exists() else []


def todo_issue(issue):
    """A bare key, or a Jira-style browse URL, becomes the profile's issue_url; any other URL is kept as given."""
    is_url = re.match(r"https?://", issue)
    if is_url and "/browse/" not in issue:
        return issue
    key = re.sub(r"[/?].*$", "", re.sub(r"^.*/browse/", "", issue)).upper()
    if not re.fullmatch(KEY_RE, key):
        sys.exit(f"todo: --issue must be a key like ABC-123 or a URL (got {issue!r})")
    if PROFILE["issue_url"]:
        return PROFILE["issue_url"].replace("{key}", key)
    if is_url:
        return issue
    sys.exit(f"todo: --issue {key}: no issue_url in this machine's profile; pass a full URL")


def cmd_todo(args):
    root = PROFILE["vault_dir"] / "todo"
    if args.list_areas:
        print("\n".join(todo_areas()))
        return
    title = " ".join((args.title or "").split())
    if not title:
        sys.exit("todo: a TITLE is required")
    issue = todo_issue(issue=args.issue) if args.issue else ""
    if args.due:
        try:
            ok = re.fullmatch(r"\d{4}-\d{2}-\d{2}", args.due) and date.fromisoformat(args.due)
        except ValueError:
            ok = False
        if not ok:
            sys.exit(f"todo: --due must be a real date as YYYY-MM-DD (got {args.due!r})")
    area, areas = (args.area or "").strip(), todo_areas()
    if re.search(r'[:"#\n]', area):
        sys.exit(f"todo: --area can't contain a colon, quote or # (got {area!r})")
    if area and areas and area not in areas:
        print(f"todo: WARNING area {area!r} has no view in Todos.base (known: {', '.join(areas) or 'none'}). "
              "It will show in Active only, until a view is added.", file=sys.stderr)
    slug = notes.slug(args.slug or title, limit=60)
    if not slug:
        sys.exit("todo: could not derive a file name from the title; pass --slug")
    path = root / f"{slug}.md"
    if root.is_dir() and any(p.name == path.name for p in root.rglob("*.md")):
        sys.exit(f"todo: refusing to overwrite existing todo: {slug}.md (pass a more specific --slug)")
    body = sys.stdin.read() if args.body == "-" else Path(args.body_file).expanduser().read_text() if args.body_file else ""
    lines = body.strip("\n").splitlines()
    if lines and lines[0].startswith("# "):  # the title heading is written here; drop a duplicate
        lines = "\n".join(lines[1:]).strip("\n").splitlines()
    quoted = title.replace("\\", "\\\\").replace('"', '\\"')
    head = ["---", "done: false", f'title: "{quoted}"'] + ([f"{PROFILE['issue_field']}: {issue}"] if issue else []) \
        + [f"area: {area}".rstrip(), f"due: {args.due or ''}".rstrip(), "---", f"# {title}"]
    note = "\n".join(head + ([""] + lines if lines else [])) + "\n"
    if args.dry_run:
        print(f"todo: would write {path}", file=sys.stderr)
        print(note, end="")
        return
    root.mkdir(parents=True, exist_ok=True)
    path.write_text(note)
    print(path)
    if not args.no_commit:
        commit_note(path=path, message=f"todo: add {slug}")


def read_todos():
    """Open todos in <vault_dir>/todo, or None when this machine keeps none. Open means `done: false`
    in the frontmatter, wherever the file sits."""
    root = PROFILE["vault_dir"] / "todo"
    if not root.is_dir():
        return None
    todos = []
    for folder, _, files in os.walk(root, followlinks=True):
        for name in files:
            path = Path(folder) / name
            parts = notes.split(path.read_text(errors="replace")) if name.endswith(".md") else None
            if not parts or parts[0].get("done") != "false":
                continue
            meta, title = parts[0], parts[0].get("title", "")
            if len(title) > 1 and title[0] == title[-1] == '"':
                title = title[1:-1].replace('\\"', '"').replace("\\\\", "\\")
            try:
                due = date.fromisoformat(meta.get("due", ""))
            except (TypeError, ValueError):
                due = None
            todos.append({"title": title or path.stem, "area": meta.get("area") or "(no area)", "due": due,
                          "issue": meta.get(PROFILE["issue_field"], ""), "path": path})
    return sorted(todos, key=lambda t: (t["area"], t["due"] or date.max, t["title"].lower(), str(t["path"])))


def vault_pull():
    """Bring the vault up to date before reading it, when that is safe: a git repo with an upstream and no local edits."""
    vault = PROFILE["vault_dir"]
    if git(vault, "rev-parse", "--abbrev-ref", "@{u}").returncode:
        return
    if git(vault, "status", "--porcelain").stdout.strip():
        print("vault: has uncommitted edits, not pulled")
    elif git(vault, "pull", "--rebase", "-q").returncode:
        git(vault, "rebase", "--abort")
        print("vault: PULL FAILED, reporting from local state")


def unclaimed(names, claimed):
    """Open issues assigned to the user, per tracker, that no project claims.
    -> [(tracker label, [issue] or None when the tracker can't be reached, why)]"""
    out = []
    for name in sorted(set(names) - {"none"}):
        try:
            tr = tracker(name=name)
            out.append((tr.name, sorted((i for i in tr.my_open() if i["key"] not in claimed), key=lambda i: i["key"]), ""))
        except (SystemExit, Exception) as e:  # no credential, no network: the rest of the output still stands
            out.append((name, None, str(e).split(". ")[0]))
    return out


def print_unclaimed(found):
    for label, issues, why in found:
        if issues is None:
            print(f"== {label}: not reachable ({why}). With a connector for it in this session, fetch the open issues "
                  "assigned to the user and leave out the keys in the project tables.")
            continue
        print(f"== {label}: {len(issues)} assigned to you, in no project")
        for i in issues:
            print(f"    - {i['key']} [{i['status']}] reporter {i['reporter']}: {i['summary']}")


def trackers_in_use(metas):
    return {tracker_name(profile=PROFILE, meta=None)} | {tracker_name(profile=PROFILE, meta=m) for m in metas if is_linked(meta=m)}


def cmd_report(args):
    if not args.offline:
        vault_pull()
    todos, now = read_todos(), date.today()
    if todos is None:
        print(f"== todos: none kept on this machine (no {PROFILE['vault_dir'] / 'todo'})")
    else:
        print(f"== todos: {len(todos)} open")
        area = None
        for t in todos:
            if t["area"] != area:
                area = t["area"]
                print(f"  {area}")
            days = (t["due"] - now).days if t["due"] else None
            due = ("" if days is None else f"** OVERDUE {-days}d ** " if days < 0 else "** due today ** " if days == 0
                   else f"** due in {days}d ** " if days <= 7 else f"due {t['due']} ")
            print(f"    - {due}{t['title']}" + (f" ({t['issue']})" if t["issue"] else "") + f"  [{t['path'].relative_to(PROFILE['vault_dir'])}]")
    loaded = [(p, *parse_note(p)) for p in active_notes()]
    print(f"== projects: {len(loaded)}")
    for p, meta, _ in loaded:
        flags = stale_flags(meta=meta, path=p)
        print(f"    - {meta['title']} [{meta.get('status') or '?'}]" + ("" if is_linked(meta=meta) else " (local only)")
              + f" next: {meta.get('next') or '-'}" + (f"  ** {', '.join(flags)} **" if flags else ""))
    if not args.offline:
        print_unclaimed(unclaimed(names=trackers_in_use(metas=[m for _, m, _ in loaded]),
                                  claimed={k for _, _, body in loaded for k in read_table(body)}))


LINK_FLAGS = {"jira": ("epic", "owns"), "linear": ("team", "project")}  # which `init` flags link a note to which tracker


def cmd_init(args):
    name = (args.tracker or PROFILE["tracker"]).strip().lower()
    wrong = [f"--{f}" for flags in LINK_FLAGS.values() for f in flags if getattr(args, f) and f not in LINK_FLAGS.get(name, ())]
    if wrong:
        sys.exit(f"init: {', '.join(wrong)} doesn't apply to tracker {name!r}; pass --tracker "
                 f"{' or '.join(t for t, fl in LINK_FLAGS.items() if wrong[0][2:] in fl)} to link this note")
    slug = notes.slug(args.name) or sys.exit("init: can't make a file name from that title; use some ASCII letters or digits")
    path = PROJECTS / f"{slug}.md"
    if path.exists():
        sys.exit(f"{path} exists; not overwriting")
    tr = tracker(name=name)  # backends connect lazily: with no link flags this contacts nothing
    extra = tr.init_meta(args=args)
    rows, status = {}, "active"
    if extra:
        meta = dict(line.split(": ", 1) for line in extra)
        status = tr.project_status(meta=meta)
        rows = {i["key"]: {"status": i["status"], "synced": i["status"], "summary": i["summary"], "assignee": i["assignee"]}
                for i in tr.open_owned(meta=meta)}
    now = getattr(tr, "as_of", None) if extra else None  # a snapshot is as old as its fetch
    now = now or now_iso()
    path.parent.mkdir(parents=True, exist_ok=True)
    pin = [f"tracker: {name}"] if args.tracker else []  # an explicit choice is recorded in the note
    head = [f"title: {args.name}", f"aliases: [{', '.join(args.alias or [])}]", f"status: {status}", *pin, *extra,
            *([f"repos: [{', '.join(args.repo)}]", f"last_audited: {now}"] if args.repo else []),
            "next: ", "stale_days: 7", f"last_synced: {now}"]
    origin = f"from {tr.name} ({len(rows)} open issues)" if extra else "(local only: no tracker link)"
    save_note(path=path, message=f"project: add {args.name}", text=(
        "---\n" + "\n".join(head) + f"\n---\n# {args.name}\n\n"
        f"## Current state\n\n## Questions for me\n\n## Open stories\n{BEGIN}\n{notes.render_table(rows)}\n{END}\n\n"
        f"## Planned\n\n## Comments to post\n\n## Log\n- {now[:10]}: note created {origin}\n"))
    print(f"created {path} {origin}")


LOCK_BUSY = 75  # EX_TEMPFAIL: the unattended job treats it as "skip this run"


def plan_json(plan, done):
    """The parts of a plan an upkeep dashboard reads (no raw tracker issues)."""
    keep = ("transitions", "creates", "comments", "pull_status", "new_stories", "questions", "fyi", "conflicts", "blocked")
    return {"title": plan["meta"]["title"], "path": plan["path"], "last_synced": plan["meta"].get("last_synced"),
            "applied": done, **{k: plan[k] for k in keep}}


class SyncLock:
    """Exclusive lock so two sessions can't apply a sync to the notes at the same moment."""

    def __enter__(self):
        import fcntl
        CACHE.mkdir(parents=True, exist_ok=True)
        self.fh = open(CACHE / "sync.lock", "w")
        try:
            fcntl.flock(self.fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.fh.close()
            print("another session is applying a project sync right now; run the dry run again in a moment", file=sys.stderr)
            sys.exit(LOCK_BUSY)
        return self

    def __exit__(self, *exc):
        self.fh.close()


def link_meta(meta):
    """The frontmatter keys that tie a note to its tracker."""
    return {k: v for k, v in meta.items() if k == "owns" or k.startswith(("linear_", "jira_"))}


def connector_writes(plan):
    """The tracker writes a plan wants, for the agent to make with the connector. Each is also the
    shape of its entry in the results file: the agent adds `ok` and what the tracker answered."""
    where = link_meta(meta=plan["meta"])
    return ([{"op": "transition", "key": t["key"], "to": t["to"], "ok": None, "status": None} for t in plan["transitions"]]
            + [{"op": "comment", "key": c["key"], "text": c["text"], "ok": None} for c in plan["comments"]]
            + [{"op": "create", "summary": s, "assignee": "me", "where": where, "ok": None, "key": None, "status": None}
               for s in plan["creates"]])


def cmd_snapshot(args):
    """Connector mode, step 1: say exactly what the agent should fetch for this note."""
    path = resolve(args.name)
    meta, body = parse_note(path)
    if not is_linked(meta=meta):
        sys.exit(f"{path.stem} is local-only: nothing to fetch")
    out = CACHE / f"{path.stem}.snapshot.json"  # scratch, kept out of the notes repo
    pending = sorted(k for k, r in read_table(body).items() if r["status"].lower() != r["synced"].lower())
    pending += [k for _, k, _ in read_comments_to_post(body) if k not in pending]
    print(json.dumps({
        "project": meta["title"], "tracker": tracker_name(profile=PROFILE, meta=meta), "scope": link_meta(meta=meta),
        "updated_after": meta["last_synced"],
        "also_fetch": pending,
        "fetch": ["the time right now, before fetching anything -> `fetched_at` (ISO 8601 with offset)",
                  "your own name in the tracker, spelled as it appears on your comments -> `me`",
                  "the status names of the team or project -> `statuses`",
                  "every issue in `scope` updated after `updated_after`, all pages, plus every key in `also_fetch` "
                  "(the note has changes waiting for those): key, title, status, assignee, creator, updatedAt, url -> `issues`",
                  "for each of those issues, its comments: createdAt, author, body -> that issue's `comments`"],
        "example": {"fetched_at": "2026-01-02T03:04:05-05:00", "me": "My Name", "statuses": ["Todo", "In Progress", "Done"],
                    "issues": [{"key": "ENG-1", "title": "...", "status": "Todo", "assignee": None, "creator": "Sam Rivera",
                                "updatedAt": "2026-01-02T03:00:00Z", "url": "https://...",
                                "comments": [{"createdAt": "2026-01-02T02:00:00Z", "author": "Sam Rivera", "body": "..."}]}]},
        "write_snapshot_to": str(out), "write_results_to": str(out.with_name(f"{path.stem}.results.json")),
        "then": f"project sync {path.stem} --snapshot {out}",
    }, indent=1))


def cmd_sync(args):
    if args.apply and args.pull:
        sys.exit("--apply already takes inbound changes; pass one of --apply or --pull")
    if args.only and not args.apply:
        sys.exit("--only goes with --apply")
    if args.apply and not args.name:
        sys.exit("--apply needs a project NAME (--pull may run across all projects)")
    if args.snapshot and not args.name:
        sys.exit("connector mode syncs one project at a time: name a project")
    if args.results and not (args.snapshot and args.apply):
        sys.exit("--results goes with --apply --snapshot")
    if args.json:  # the human-readable report goes to stderr; stdout carries only the JSON
        import contextlib
        with contextlib.redirect_stdout(sys.stderr):
            result = run_sync(args)
        print(json.dumps(result, indent=1))
    else:
        run_sync(args)


def run_sync(args):
    paths = [resolve(args.name)] if args.name else [p for p in active_notes() if is_linked(meta=parse_note(p)[0])]
    if args.name and not is_linked(meta=parse_note(paths[0])[0]):
        sys.exit(f"{paths[0].stem} is local-only: its frontmatter has no tracker link, so there is nothing to sync")
    names = trackers_in_use(metas=[parse_note(p)[0] for p in paths])
    if not args.name and names == {"none"}:
        sys.exit("no project is linked to a tracker: the notes are the only record, nothing to sync")
    out = {"generated": now_iso(), "mode": "pull" if args.pull else "apply" if args.apply else "dry-run",
           "projects": [], "unclaimed": None}
    claimed = {k for p in all_notes() for k in read_table(p.read_text())}
    for p in paths:
        tr = tracker(meta=parse_note(p)[0])
        plan = make_plan(tr=tr, path=p)
        print_plan(plan=plan, tr=tr)
        claimed |= set(plan["live"])
        done = []
        writes = connector_writes(plan=plan) if args.snapshot else []
        if writes and not (args.apply or args.pull):
            print("  connector mode: after the user's yes, make these writes with the tracker's connector, fill in each\n"
                  "  `ok` (and `status`, or `key` and `status` for a create) from what the tracker answered, save the list\n"
                  "  as the results file, then run `sync NAME --apply --snapshot FILE --results RESULTS`:")
            print(json.dumps(writes, indent=1))
        if args.apply or args.pull:
            try:
                with SyncLock():
                    plan = make_plan(tr=tr, path=p)  # re-plan under the lock: another session may have just synced
                    done = apply_plan(tr=tr, path=p, plan=plan, only=[k.strip().upper() for k in (args.only or "").split(",") if k.strip()],
                                      commit=not args.no_commit, pull_only=args.pull, push=not args.no_push)
            except RuntimeError as e:  # a tracker write failed: everything before it is saved in the note
                sys.exit(f"STOPPED at a failed tracker write: {e}\nEarlier writes are recorded in the note and last_synced is "
                         "unchanged. Fix the cause, then run the dry run again and re-apply what remains.")
            finally:
                if args.results:  # used up: a leftover file must never vouch for the next sync's writes
                    Path(args.results).expanduser().unlink(missing_ok=True)
        out["projects"].append(plan_json(plan=plan, done=done))
    if not args.name:
        found = unclaimed(names=names, claimed=claimed)
        print_unclaimed(found)
        out["unclaimed"] = [{"key": i["key"], "status": i["status"], "summary": i["summary"], "reporter": i["reporter"]}
                            for _, issues, _ in found for i in issues or []]
    return out


def main():
    ap = argparse.ArgumentParser(prog="project", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="COMMAND")
    sub.add_parser("profile", help="show this machine's settings").set_defaults(fn=cmd_profile)
    sub.add_parser("list", help="one line per project").set_defaults(fn=cmd_list)
    s = sub.add_parser("status", help="print a note, with staleness warnings")
    s.add_argument("name"); s.set_defaults(fn=cmd_status)
    rp = sub.add_parser("report", help="open todos, every project's next step, and your tracker issues in no project")
    rp.add_argument("--offline", action="store_true", help="skip the tracker and the vault pull")
    rp.set_defaults(fn=cmd_report)
    i = sub.add_parser("init", help="create a note")
    i.add_argument("name"); i.add_argument("--alias", action="append", help="another name for the project; repeatable")
    i.add_argument("--repo", action="append", help="owner/repo for `audit`; repeatable")
    i.add_argument("--tracker", help="use this tracker for the note instead of the profile's default (none, jira, linear)")
    i.add_argument("--team", help="Linear: the team key"); i.add_argument("--project", help="Linear: only this project's issues")
    i.add_argument("--epic", help="Jira: the epic key"); i.add_argument("--owns", help="Jira: JQL for the project's issues")
    i.add_argument("--snapshot", help="connector mode: seed the table from this file (all open issues in scope)")
    i.set_defaults(fn=cmd_init)
    up = sub.add_parser("update", help="set next:, add a Log line, change status cells; commits the note")
    up.add_argument("name"); up.add_argument("--next", help="the new `next:` line")
    up.add_argument("--log", action="append", help="a Log line; today's date is added. Repeatable")
    up.add_argument("--set", action="append", metavar="KEY=STATUS", help="change an issue's status cell. Repeatable")
    up.add_argument("--drop", action="append", metavar="KEY", help="remove an issue's row (the tracker isn't touched). Repeatable")
    up.add_argument("--no-commit", action="store_true", help="save the note but don't commit it"); up.set_defaults(fn=cmd_update)
    td = sub.add_parser("todo", help="write a todo note to <vault_dir>/todo")
    td.add_argument("title", nargs="?"); td.add_argument("--area", help="a category; see --list-areas"); td.add_argument("--issue", "--jira", help="a tracker key or a URL")
    td.add_argument("--due", help="YYYY-MM-DD"); td.add_argument("--slug", help="file name, when the title's is taken")
    td.add_argument("--body-file", help="markdown for the body"); td.add_argument("--body", choices=["-"], help="read the body from stdin")
    td.add_argument("--dry-run", action="store_true", help="print the note; write nothing")
    td.add_argument("--no-commit", action="store_true", help="write the file but don't commit it")
    td.add_argument("--list-areas", action="store_true", help="print the areas that have a view in Todos.base (none: any area is fine)"); td.set_defaults(fn=cmd_todo)
    y = sub.add_parser("sync", help="compare notes with the tracker; a dry run unless --apply or --pull")
    y.add_argument("name", nargs="?")
    y.add_argument("--apply", action="store_true", help="carry out the plan: WRITES to the tracker")
    y.add_argument("--pull", action="store_true", help="take inbound changes into the note; never writes to the tracker")
    y.add_argument("--only", help="with --apply: outbound writes for these comma-separated keys only")
    y.add_argument("--no-commit", action="store_true", help="save the note but don't commit it")
    y.add_argument("--no-push", action="store_true", help="commit the note locally but don't push (unattended runs)")
    y.add_argument("--json", action="store_true", help="print the plan and what was applied as JSON on stdout")
    y.add_argument("--snapshot", help="connector mode: read the tracker from this file instead of its API")
    y.add_argument("--results", help="connector mode: outcomes of the writes the agent made, for --apply")
    y.set_defaults(fn=cmd_sync)
    n = sub.add_parser("snapshot", help="connector mode: print what to fetch for a project")
    n.add_argument("name"); n.set_defaults(fn=cmd_snapshot)
    r = sub.add_parser("resolve", help="settle a sync conflict on one issue")
    r.add_argument("name"); r.add_argument("key"); r.add_argument("--keep", choices=["tracker", "note", "local"], required=True,
                                                                 help="whose status wins (`local` is an older name for `note`)")
    r.add_argument("--snapshot", help="connector mode: read the tracker's status from this file")
    r.set_defaults(fn=cmd_resolve)
    u = sub.add_parser("audit", help="read-only: compare a note with the PRs and releases in its repos")
    u.add_argument("name"); u.add_argument("--since", help="YYYY-MM-DD; default: the last audit, else the last sync")
    u.add_argument("--stamp", action="store_true", help="record that the note was brought up to date")
    u.add_argument("--local", action="store_true", help="use the note's table and don't ask the tracker")
    u.set_defaults(fn=cmd_audit)
    for verb, fn in (("accept", cmd_accept), ("reject", cmd_reject)):
        a = sub.add_parser(verb, help=f"{verb} a line under ## Proposed status changes")
        a.add_argument("name"); a.add_argument("key"); a.set_defaults(fn=fn)
    sub.add_parser("kick", help="run the profile's `kick` command").set_defaults(fn=cmd_kick)
    args = ap.parse_args()
    CONNECTOR.update(snapshot=getattr(args, "snapshot", None), results=getattr(args, "results", None))
    args.fn(args)


if __name__ == "__main__":
    main()
