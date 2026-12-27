"""The three faults of the real sleep of 2026-11-29: parking refused for notes a later plan listed, vetoes with stock
reasons, and `verified` accepted for any note without naming what it was checked against."""
from datetime import date

import pytest
from helpers import add_note, init_vault, quote_args, sb

from scientific_brain import sleep, usage
from scientific_brain.vault import Vault

TODAY = date(2026, 11, 8)


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    monkeypatch.setenv("SB_TODAY", TODAY.isoformat())


def mk(root, slug, n, **kw):
    """A note whose words no other note shares; its source path does not exist, so it can be parked."""
    return add_note(root, slug, project="p", title=f"alpha{n}x beta{n}x", cue=f"gamma{n}x delta{n}x",
                    gist=f"Gist: epsilon{n}x.", **kw)


def verify_list(out: str) -> list:
    sec = out.split("## 4.")[1].split("## 5.")[0]
    return [ln[2:].split(" ")[0] for ln in sec.splitlines() if ln.startswith("- ") and ("(new" in ln or "(changed" in ln)]


def one_at_a_time(tmp_path, monkeypatch, *slugs):
    """A sleep whose plan has room for one note to check: the first plan lists one, a later plan the next."""
    monkeypatch.setattr(usage, "B0", 1)
    monkeypatch.setattr(usage, "B_MIN", 1)
    root = init_vault(tmp_path)
    for i, s in enumerate(slugs):
        mk(root, s, i)
    mk(root, "nb", 99, body="It bears on " + ", ".join(f"epsilon{i}x and alpha{i}x beta{i}x" for i in range(10)) + ".\n")  # a checked neighbour,
    # never on a list: it shares the gist word of each note, so a plan lists it under them to compare with (F7)
    assert sb(root, "sleep", "baseline")[0] == 0
    for i, s in enumerate(slugs):  # changed after the baseline: unchecked again
        p = root / "notes" / "p" / f"{s}.md"
        p.write_text(p.read_text(encoding="utf-8") + f"\nA change {i}.\n", encoding="utf-8")
    assert sb(root, "sleep", "begin")[0] == 0
    return root


# ---- 1. a note a later plan of the sleep listed can be parked ---------------------------------------------------------

def test_a_note_a_later_plan_listed_can_be_parked_and_one_never_listed_is_refused_with_advice(tmp_path, monkeypatch):
    """Real case: the first plan listed fifteen, later plans (with more room once the inbox was done) listed more and a
    note the sleeper created; `unverifiable` refused them all as 'not on this sleep's verify list'."""
    root = one_at_a_time(tmp_path, monkeypatch, "n1", "n2")
    (first,) = verify_list(sb(root, "sleep", "plan")[1])
    other = ({"n1", "n2"} - {first}).pop()
    assert sb(root, "sleep", "unverifiable", first, "no source states it")[0] == 0  # on the first plan's list
    assert other in verify_list(sb(root, "sleep", "plan")[1])  # the second plan lists the other note
    code, out, err = sb(root, "sleep", "unverifiable", other, "no source states it")
    assert code == 0, err
    assert sleep.parked(Vault(root), TODAY) == {first, other}
    mk(root, "late", 7)  # created during the sleep after the last plan: on no list
    code, _, err = sb(root, "sleep", "unverifiable", "late", "no source states it")
    assert code == 2 and "not on this sleep's verify lists" in err and "run `sb sleep plan` again" in err


def test_a_note_the_sleeper_created_can_be_verified_once_a_later_plan_lists_it(tmp_path, monkeypatch):
    root = one_at_a_time(tmp_path, monkeypatch, "n1")
    assert verify_list(sb(root, "sleep", "plan")[1]) == ["n1"]
    assert sb(root, "sleep", "verified", "n1", "--via", "nb", *quote_args(root, "nb", ["n1"]))[0] == 0
    mk(root, "late", 7)
    assert sb(root, "sleep", "verified", "late", "--via", "nb")[0] == 2  # no plan has shown it yet
    assert verify_list(sb(root, "sleep", "plan")[1]) == ["late"]
    assert sb(root, "sleep", "verified", "late", "--via", "nb", *quote_args(root, "nb", ["late"]))[0] == 0


# ---- 3. verified only for listed notes, and naming what they were checked against ----------------------------------

def test_verified_refuses_a_note_no_plan_of_the_sleep_listed(tmp_path, monkeypatch):
    """Real case: 38 notes marked verified, the plans listed fewer; `verified` took any note in notes/."""
    root = one_at_a_time(tmp_path, monkeypatch, "n1", "n2")
    (first,) = verify_list(sb(root, "sleep", "plan")[1])
    other = ({"n1", "n2"} - {first}).pop()
    code, _, err = sb(root, "sleep", "verified", first, other, "--via", "nb")
    assert code == 2 and f"{other} is not on this sleep's verify lists" in err
    assert "verified:" not in (root / "notes" / "p" / f"{first}.md").read_text(encoding="utf-8")  # all or nothing
    assert sb(root, "sleep", "verified", "nb", "--via", first)[0] == 2  # a checked note no plan listed either


def test_verified_names_a_source_or_a_neighbour_and_logs_it(tmp_path, monkeypatch):
    root = one_at_a_time(tmp_path, monkeypatch, "n1")
    (root / "data").mkdir()
    (root / "data" / "run.csv").write_text("x\n", encoding="utf-8")
    assert verify_list(sb(root, "sleep", "plan")[1]) == ["n1"]
    code, _, err = sb(root, "sleep", "verified", "n1")
    assert code == 2 and "needs --via" in err
    code, _, err = sb(root, "sleep", "verified", "n1", "--via", "n1")
    assert code == 2 and "against itself" in err
    code, _, err = sb(root, "sleep", "verified", "n1", "--via", "nowhere-note")
    assert code == 2 and "neither in the sources" in err
    code, _, err = sb(root, "sleep", "verified", "n1", "--via", "data/run.csv")  # a file, but not among the note's sources
    assert code == 2 and "add it to the sources: of n1 first" in err
    assert "verified:" not in (root / "notes" / "p" / "n1.md").read_text(encoding="utf-8")
    name = Vault(root).read("notes/p/n1.md").get("sources")[0]  # an entry of its sources:
    assert sb(root, "sleep", "verified", "n1", "--via", name, *quote_args(root, name, ["n1"]))[0] == 0
    assert sb(root, "sleep", "verified", "n1", "--via", "nb", *quote_args(root, "nb", ["n1"]))[0] == 0  # or a neighbour note (with a quote)
    rows = [r.split("\t") for r in (root / ".sb" / "verified.tsv").read_text(encoding="utf-8").splitlines()]
    assert [r[:3] for r in rows] == [[TODAY.isoformat(), "n1", name], [TODAY.isoformat(), "n1", "nb"]]


# ---- 2. a veto says why this note's content still holds ---------------------------------------------------------------

def test_a_stock_reason_given_for_another_note_is_refused(tmp_path):
    """Real case: 43 of 68 vetoes shared eight sentences such as 'part of the SW chain of findings'."""
    root = init_vault(tmp_path)
    mk(root, "sw-a", 1, extra={"title": "SW margin alpha1x"})
    mk(root, "sw-b", 2, extra={"title": "SW margin alpha2x"})
    assert sb(root, "sleep", "veto", "sw-a", "the SW margin is part of the running paper")[0] == 0
    code, _, err = sb(root, "sleep", "veto", "sw-b", "The SW margin is part of the running paper!")
    assert code == 2 and "the same reason was given for sw-a" in err
    with open(root / ".sb" / "usage.tsv", "a", encoding="utf-8") as f:  # used since: a second veto may follow (F3)
        f.write(f"{TODAY}\twork\tshow\tsw-a\n")
    assert sb(root, "sleep", "veto", "sw-a", "the SW margin is part of the running paper")[0] == 0  # the same note again
    assert sb(root, "sleep", "veto", "sw-b", "the SW margin alpha2x still holds after the patch")[0] == 0
    assert len((root / ".sb" / "vetoes.tsv").read_text(encoding="utf-8").splitlines()) == 3


@pytest.mark.parametrize("reason", ["linked as a reference by several live notes",
                                    "the main note [[main-note]] links to it",
                                    "main-note links to it and needs it"])
def test_a_reason_that_only_names_links_or_other_notes_is_refused(tmp_path, reason):
    """'The main note links to it' holds for every part note split off; it says nothing about whether the content holds."""
    root = init_vault(tmp_path)
    mk(root, "main-note", 1)
    mk(root, "part-note", 2)
    code, _, err = sb(root, "sleep", "veto", "part-note", reason)
    assert code == 2 and "names nothing of what part-note states" in err
    assert not (root / ".sb" / "vetoes.tsv").exists()


def test_a_reason_that_names_what_the_note_states_is_kept(tmp_path):
    root = init_vault(tmp_path)
    mk(root, "part-note", 2)
    assert sb(root, "sleep", "veto", "part-note", "the delta2x table still matches the current solver runs")[0] == 0
