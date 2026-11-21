"""The ways a note, a tracker or a run can be slightly wrong, and what the tool does about each."""
import importlib
import re
import subprocess
import sys

import pytest

from test_linear import SCRIPTS, cli, cli_no_default, fake  # noqa: F401  (fixtures)


def engine(cli, edit=lambda t: t):
    cli("init", "Engine", "--team", "ENG")
    note = cli.notes / "engine.md"
    note.write_text(edit(note.read_text()))
    return note


# ---------- writes to the tracker happen once ----------

def test_a_queued_comment_with_odd_spacing_is_posted_once(cli, fake):
    note = engine(cli, lambda t: t.replace("## Comments to post\n", "## Comments to post\n- ENG-2:   shipped it  \n")
                  .replace("## Planned\n", "## Planned\n- [ ]   Two spaces\n"))
    cli("sync", "engine", "--apply", "--no-commit")
    cli("sync", "engine", "--apply", "--no-commit")
    assert fake.comments == {"uuid-ENG-2": ["shipped it"]}
    assert [i["title"] for i in fake.issues.values()].count("Two spaces") == 1
    assert "shipped it" not in note.read_text().split("## Log")[0] and "- [ ]" not in note.read_text()


def test_a_planned_line_naming_an_issue_is_not_new_work(cli, fake, capsys):
    engine(cli, lambda t: t.replace("## Planned\n", "## Planned\n- [ ] ENG-1: follow up\n"))
    capsys.readouterr()
    cli("sync", "engine")
    out = capsys.readouterr().out
    assert "planned creates: none" in out and "starts with an issue key" in out


# ---------- a note the tool can't read safely is never rewritten ----------

def test_a_row_that_cant_be_read_stops_the_sync_before_anything_is_written(cli, fake):
    note = engine(cli, lambda t: t.replace("| ENG-1 | Todo | Todo | First |", "| ENG-1 | In Progress | Todo | First | extra | cell |"))
    before = note.read_text()
    with pytest.raises(SystemExit, match="can't read this table row"):
        cli("sync", "engine", "--apply", "--no-commit")
    assert note.read_text() == before and fake.issues["ENG-1"]["state"]["name"] == "Todo"


def test_a_pipe_in_a_summary_survives(cli, fake):
    fake.add(key="ENG-5", title="a | b", state="Todo")
    note = engine(cli)
    assert "| ENG-5 | Todo | Todo | a \\| b |" in note.read_text()
    note.write_text(note.read_text().replace("| ENG-5 | Todo | Todo |", "| ENG-5 | Done | Todo |"))
    cli("sync", "engine", "--apply", "--no-commit")
    assert "| ENG-5 | Done | Done | a \\| b |" in note.read_text() and fake.issues["ENG-5"]["state"]["name"] == "Done"


def test_a_note_without_its_table_markers_is_refused_before_any_tracker_write(cli, fake):
    engine(cli, lambda t: t.replace("<!-- jira:stories -->\n", "").replace("## Planned\n", "## Planned\n- [ ] Brand new\n"))
    with pytest.raises(SystemExit, match="exactly one managed table"):
        cli("sync", "engine", "--apply", "--no-commit")
    assert "Brand new" not in [i["title"] for i in fake.issues.values()]


def test_stray_files_and_hand_edited_frontmatter_dont_break_commands(cli_no_default, capsys):
    cli = cli_no_default
    cli("init", "Motor")
    (cli.notes / "Untitled.md").write_text("")                      # Obsidian's new-note default
    note = cli.notes / "motor.md"
    text = re.sub(r"last_synced: .*", "last_synced: 2026-11-01", note.read_text())   # a date, not a timestamp
    note.write_text(text.replace("aliases: []", "aliases:\n  - engine room\n").replace("stale_days: 7", "stale_days: a week")
                    .replace("title: Motor\n", ""))
    capsys.readouterr()
    for argv in (("list",), ("report", "--offline"), ("status", "engine room")):
        cli(*argv)
    out = capsys.readouterr().out
    assert "Untitled" not in out and "motor [active] (local only)" in out and "tracker: local only" in out
    note.write_text(note.read_text().replace("last_synced: 2026-11-01", "last_synced: last week"))
    with pytest.raises(SystemExit, match="`last_synced: last week` isn't a timestamp"):
        cli("status", "motor")


# ---------- the three-way compare ----------

def test_conflicts_are_reported_left_alone_and_settled_with_resolve(cli, fake, capsys):
    note = engine(cli, lambda t: t.replace("| ENG-1 | Todo | Todo |", "| ENG-1 | Done | Todo |"))
    fake.issues["ENG-1"]["state"] = {"name": "Canceled", "type": "canceled"}
    capsys.readouterr()
    cli("sync", "engine", "--apply", "--no-commit")
    assert "ENG-1: note 'Done', Linear 'Canceled', last synced 'Todo'" in capsys.readouterr().out
    assert "| ENG-1 | Done | Todo |" in note.read_text() and fake.issues["ENG-1"]["state"]["name"] == "Canceled"
    cli("resolve", "engine", "ENG-1", "--keep", "note")
    assert "| ENG-1 | Done | Canceled |" in note.read_text()
    cli("sync", "engine", "--apply", "--no-commit")
    assert fake.issues["ENG-1"]["state"]["name"] == "Done" and "| ENG-1 | Done | Done |" in note.read_text()


def test_status_names_compare_without_case_and_settle_on_the_trackers_spelling(cli, fake, capsys):
    note = engine(cli, lambda t: t.replace("| ENG-1 | Todo | Todo |", "| ENG-1 | done | Todo |"))
    cli("sync", "engine", "--apply", "--no-commit")
    assert fake.issues["ENG-1"]["state"]["name"] == "Done"
    capsys.readouterr()
    cli("sync", "engine", "--apply", "--no-commit")
    assert "inbound: none" in capsys.readouterr().out and "| ENG-1 | Done | Done |" in note.read_text()


def test_a_status_the_tracker_doesnt_have_is_blocked_not_guessed(cli, fake, capsys):
    engine(cli, lambda t: t.replace("| ENG-1 | Todo | Todo |", "| ENG-1 | Shipped | Todo |"))
    capsys.readouterr()
    cli("sync", "engine")
    assert "ENG-1: Linear has no way to reach 'Shipped'" in capsys.readouterr().out


def test_closed_comes_from_the_tracker_not_from_a_list_of_names(cli, fake):
    fake.states["Won't Fix"], fake.types["Won't Fix"] = "s-wont", "canceled"   # not in the profile's done_statuses
    fake.add(key="ENG-6", title="Dropped", state="Won't Fix")
    note = engine(cli)
    cli("sync", "engine", "--pull", "--no-commit")
    assert "ENG-6" not in note.read_text()


def test_an_issue_that_left_the_project_is_noted_once(cli, fake):
    note = engine(cli)
    del fake.issues["ENG-2"]
    for _ in range(3):
        cli("sync", "engine", "--pull", "--no-commit")
    assert note.read_text().count("ENG-2: no longer in this project's scope") == 1


def test_flag_combinations_that_mean_nothing_are_refused(cli, fake):
    engine(cli)
    for argv, why in ((("--apply", "--pull"), "one of"), (("--only", "ENG-1"), "goes with --apply"),
                      (("--pull", "--only", "ENG-1"), "goes with --apply")):
        with pytest.raises(SystemExit, match=why):
            cli("sync", "engine", *argv)
    with pytest.raises(SystemExit, match="--epic doesn't apply to tracker 'linear'"):
        cli("init", "Other", "--epic", "X-1")


# ---------- update: the routine edits, made by the tool ----------

def test_update_sets_next_logs_and_moves_a_status_cell(cli, fake, capsys):
    note = engine(cli)
    cli("update", "engine", "--next", "ship  the thing", "--log", "PR #4 merged", "--set", "eng-1=In Progress", "--no-commit")
    text = note.read_text()
    assert "\nnext: ship the thing\n" in text and "| ENG-1 | In Progress | Todo |" in text
    assert re.search(r"- \d{4}-\d\d-\d\d: PR #4 merged\n", text)
    with pytest.raises(SystemExit, match="ENG-99 isn't in"):
        cli("update", "engine", "--set", "ENG-99=Done")
    with pytest.raises(SystemExit, match="nothing to do"):
        cli("update", "engine")


def test_init_records_repos_and_folds_accents_in_the_file_name(cli_no_default):
    cli_no_default("init", "Über cool", "--repo", "acme/uber", "--alias", "uber")
    text = (cli_no_default.notes / "uber-cool.md").read_text()
    assert "repos: [acme/uber]" in text and "aliases: [uber]" in text
    with pytest.raises(SystemExit, match="can't make a file name"):
        cli_no_default("init", "日本語")


# ---------- git: only the note is committed, and the tree is left clean ----------

def test_sync_and_update_commit_only_their_note_and_leave_the_tree_clean(cli, fake, monkeypatch, tmp_path):
    for k, v in (("GIT_AUTHOR_NAME", "T"), ("GIT_AUTHOR_EMAIL", "t@x.test"), ("GIT_COMMITTER_NAME", "T"), ("GIT_COMMITTER_EMAIL", "t@x.test"),
                 ("GIT_CONFIG_GLOBAL", "/dev/null"), ("GIT_CONFIG_SYSTEM", "/dev/null"), ("HOME", str(tmp_path))):
        monkeypatch.setenv(k, v)
    cli.notes.mkdir()
    git = lambda *a: subprocess.run(["git", "-C", str(cli.notes), *a], capture_output=True, text=True, check=True).stdout  # noqa: E731
    git("init", "-q")
    (cli.notes / "unrelated.txt").write_text("the user's own edit")
    engine(cli)
    cli("update", "engine", "--log", "did a thing")
    cli("sync", "engine", "--pull")                 # nothing inbound: still stamps last_synced, and commits it
    cli("sync", "engine", "--apply")
    assert git("status", "--porcelain").strip() == "?? unrelated.txt"
    assert "project: update Engine" in git("log", "--format=%s") and "unrelated" not in git("log", "--name-only")


# ---------- hooks ----------

def test_hooks_match_lowercase_branch_names_and_agree_with_the_cli(cli, fake):
    engine(cli, lambda t: t.replace("| ENG-2 | In Progress | In Progress |", "| ENG-2 | Canceled | Canceled |"))
    sys.path.insert(0, str(SCRIPTS.parent / "hooks"))
    sys.modules.pop("project_context", None)
    ctx = importlib.import_module("project_context")
    projs = ctx.projects()
    assert projs[0]["keys"] == ["ENG-1"]             # closed rows are hidden, by the profile's done_statuses
    for text in ("tyler/eng-1-first-thing", "feature/ENG-1_fix", "see ENG-1."):
        assert ctx.matches(text=text, projs=projs)[0][1] == ["ENG-1"]
    assert not ctx.matches(text="utf-8 and covid-19", projs=projs)


# ---------- small rules the docs promise ----------

def test_a_link_key_alone_links_a_note_whatever_the_default_tracker(cli_no_default, fake, capsys):
    cli = cli_no_default
    cli("init", "Engine", "--tracker", "linear", "--team", "ENG")
    note = cli.notes / "engine.md"
    note.write_text(note.read_text().replace("tracker: linear\n", ""))      # as in the README's example note
    capsys.readouterr()
    cli("status", "engine")
    assert "tracker: linear (linear_team: ENG)" in capsys.readouterr().out
    cli("sync", "engine")
    assert "== Engine" in capsys.readouterr().out


def test_a_finished_project_leaves_the_report_and_sync_all(cli, fake, capsys):
    note = engine(cli, lambda t: t.replace("status: active", "status: done"))
    capsys.readouterr()
    cli("report", "--offline")
    cli("list")
    out = capsys.readouterr().out
    assert "== projects: 0" in out and "engine" in out.split("== projects: 0")[1]   # `list` still shows it
    assert note.exists()


def test_update_can_drop_a_row_and_says_so_in_the_log(cli, fake):
    note = engine(cli)
    cli("update", "engine", "--drop", "eng-2", "--no-commit")
    text = note.read_text()
    assert "| ENG-2 |" not in text and "dropped ENG-2 from the table (In Progress): Second" in text


def test_a_failed_tracker_write_stops_with_a_plain_message(cli, fake, monkeypatch):
    from backends import linear
    note = engine(cli, lambda t: t.replace("| ENG-1 | Todo | Todo |", "| ENG-1 | Done | Todo |")
                  .replace("| ENG-2 | In Progress | In Progress |", "| ENG-2 | Done | In Progress |"))
    real = linear.Backend.transition

    def flaky(self, key, to):
        if key == "ENG-2":
            raise RuntimeError("ENG-2: forbidden")
        real(self, key=key, to=to)
    monkeypatch.setattr(linear.Backend, "transition", flaky)
    stamp = re.search(r"last_synced: .*", note.read_text()).group(0)
    with pytest.raises(SystemExit, match="STOPPED at a failed tracker write: ENG-2: forbidden"):
        cli("sync", "engine", "--apply", "--no-commit")
    after = note.read_text()
    assert "| ENG-1 | Done | Done |" in after and "| ENG-2 | Done | In Progress |" in after and stamp in after


def test_a_new_note_with_repos_starts_audited_and_todo_makes_its_folder(cli_no_default, capsys):
    cli = cli_no_default
    cli("init", "Motor", "--repo", "acme/motor")
    capsys.readouterr()
    cli("status", "motor")
    assert "STALE" not in capsys.readouterr().out
    cli("todo", "First thing", "--area", "anything", "--no-commit")          # no Todos.base: any area, no warning
    io_ = capsys.readouterr()
    assert (cli.vault / "todo" / "first-thing.md").exists() and "WARNING" not in io_.err
