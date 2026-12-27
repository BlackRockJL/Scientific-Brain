"""What a check has to show, from the faults the sleeps of December 2026 met in daily use.

- E1: a name both texts hold (a label, a class, a path, a short code, a formula) is a quote; the stricter rule had refused them.
- E2: a common word, or a number of two digits, shows no comparison: 38 of 138 quotes were bare numbers such as 42 or 18.
- E3: what is no file (a folder, a device, a path that is gone, the note itself) checks nothing, whatever the quote; a file in a
  listed folder does. A note with nothing else can be parked, so none is stuck between the two.
- E4: a source sb cannot read needs a quote the note states, and the log says that nobody looked it up.
- E5: a quote may begin with a minus, each one of a group.
- E6: a sleep checks ten old notes again, not fifty in passing (82 notes in 17 minutes, 4 of 7 sampled were wrong).
- E7: the agents name their model by alias, so a new version needs no edit; plan and sleeper ask for the main claim.
"""
import re
from pathlib import Path

import pytest
from helpers import add_note, init_vault, sb
from test_sleep_parts import listed_hot, plan, world

from scientific_brain.vault import Vault

PLUGIN = Path(__file__).resolve().parents[1] / "plugin"
NAMES = ["thm:a2", "lem:heat-kernel", "app:proofs", "HeatKernelStep", "Lib/Solver/StepRule", "M8.1", "abc3", "--exclusive",
         r"M_1,\dots,M_{2p+1}", r"k=o(h^{3/2})"]
SRC = "data/run.txt"
PHRASE = "wall temperature"


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    monkeypatch.setenv("SB_TODAY", "2026-11-08")


def vault(tmp_path, note="", source="", sources=SRC):
    """One note `n` that states `note`, and the file data/run.txt that states `source`; both speak of the wall temperature."""
    root = init_vault(tmp_path)
    add_note(root, "n", project="p", title="Cooling of a plate", cue="plate", gist=f"The {PHRASE} falls.", body=f"\nIt says {note} here.\n",
             extra={"sources": f"[{sources}]"})
    (root / "data").mkdir()
    (root / SRC).write_text(f"log\nthe {PHRASE} and {source} too\n", encoding="utf-8")
    return root


def verify(root, *quotes, via=SRC, slugs=("n",)):
    if not (root / ".sb" / "sleeping").exists():
        assert sb(root, "sleep", "begin")[0] == 0
    return sb(root, "sleep", "verified", *slugs, "--via", via, *(x for q in quotes for x in ("--quote", q)))


def is_checked(root, slug="n"):
    v = Vault(root)
    return bool(v.read(v.find(slug, ("notes",))).get("verified"))


def in_sleep(root):
    assert sb(root, "sleep", "begin")[0] == 0
    plan(root)


# ---- E1: names --------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("name", NAMES)
def test_a_name_both_texts_hold_is_a_quote(tmp_path, name):
    root = vault(tmp_path, name, name)
    code, _, err = verify(root, name)
    assert code == 0 and is_checked(root), err


@pytest.mark.parametrize("name", NAMES)
def test_a_name_only_the_note_holds_is_refused(tmp_path, name):
    root = vault(tmp_path, name, "nothing of it")
    code, _, err = verify(root, name)
    assert code == 2 and "is not in the file" in err and not is_checked(root), err


@pytest.mark.parametrize("name", ["thm:a2", "HeatKernelStep", "M8.1"])
def test_a_note_that_shares_only_a_name_with_its_source_is_checked_not_parked(tmp_path, name):
    """The stricter rule took the name for nothing, so sb let the note be parked although its source could be read."""
    root = vault(tmp_path, name, name)
    (root / SRC).write_text(f"{name}\n", encoding="utf-8")
    in_sleep(root)
    code, _, err = sb(root, "sleep", "unverifiable", "n", "the source says nothing")
    assert code == 2 and "has a source" in err
    assert verify(root, name)[0] == 0


# ---- E2: what shows nothing ---------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("weak", ["x", "plate", "Energie", "and/or", "CG/FFT", "42", "18", "7", "2026"])
def test_a_common_word_or_a_small_number_shows_nothing(tmp_path, weak):
    root = vault(tmp_path, weak, weak)
    code, _, err = verify(root, weak)
    assert code == 2 and "shows no comparison" in err and not is_checked(root), err


@pytest.mark.parametrize("quote", ["320", "1,37", "0.5795", "42 K", "18 normals"])
def test_a_longer_number_or_a_number_with_its_word_is_a_quote(tmp_path, quote):
    root = vault(tmp_path, quote, quote)
    code, _, err = verify(root, quote)
    assert code == 0, err


@pytest.mark.parametrize("note,source,quote", [("$9{,}5$ mT", "9,5 mT", "9,5 mT"), ("9.5 mT", "$9{,}5$~mT", "9,5 mT"),
                                               (r"$9{,}5\,$mT", "9.5 mT", "9.5 mT"), ("$H_a$ of the grain", "H_a of the grain", "H_a of the grain")])
def test_the_signs_of_tex_around_a_value_do_not_hide_it(tmp_path, note, source, quote):
    """Real case (sleep of 2026-12-27): the note states $9{,}5$ mT, its source 9,5 mT, and sb found the quote in neither form."""
    root = vault(tmp_path, note, source)
    code, _, err = verify(root, quote)
    assert code == 0 and is_checked(root), err


def test_without_the_signs_of_tex_another_value_is_still_another(tmp_path):
    root = vault(tmp_path, "$9{,}5$ mT", "$19{,}5$ mT")
    assert verify(root, "9,5 mT")[0] == 2 and not is_checked(root)


# ---- E3: what is no file --------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("entry", ["/dev/null", "data", "data/", ".", "data/gone.txt", "gone/", "Lauf: data/", "notes/p/n.md"])
@pytest.mark.parametrize("quote", ["x", PHRASE])
def test_what_is_no_file_checks_nothing(tmp_path, entry, quote):
    """Real case: `--via /dev/null --quote x` marked a note as checked."""
    root = vault(tmp_path, sources=entry)
    code, _, err = verify(root, quote, via=entry)
    assert code == 2 and not is_checked(root), err
    if quote == PHRASE:
        assert "sleep unverifiable" in err, err  # it says the way out


def test_a_file_in_a_listed_folder_is_a_source(tmp_path):
    root = vault(tmp_path, sources="data/")
    assert verify(root, PHRASE, via="data/")[0] == 2
    code, _, err = verify(root, PHRASE, via=SRC)
    assert code == 0 and is_checked(root), err


def test_a_file_outside_the_listed_folder_is_not(tmp_path):
    root = vault(tmp_path, sources="data/")
    (root / "other").mkdir()
    (root / "other" / "run.txt").write_text(PHRASE, encoding="utf-8")
    for way in ("other/run.txt", "data/../other/run.txt"):
        assert verify(root, PHRASE, via=way)[0] == 2, way
    assert not is_checked(root)


@pytest.mark.parametrize("entry", ["data/", "data/gone.txt", "/dev/null"])
def test_a_note_with_no_file_to_check_it_against_can_be_parked(tmp_path, entry):
    root = vault(tmp_path, sources=entry)
    (root / SRC).write_text("something else entirely\n", encoding="utf-8")
    in_sleep(root)
    code, _, err = sb(root, "sleep", "unverifiable", "n", "no file holds anything of it")
    assert code == 0, err
    assert "- n (new)" not in plan(root)


def test_a_folder_that_holds_something_of_the_note_is_no_reason_to_park(tmp_path):
    root = vault(tmp_path, sources="data/")
    in_sleep(root)
    code, _, err = sb(root, "sleep", "unverifiable", "n", "no time")
    assert code == 2 and "has a source" in err


# ---- E4: what sb cannot read ----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("entry", ["https://example.org/a", "10.1000/182", "a talk of last year", "data/scan.pdf"])
def test_a_source_sb_cannot_read_needs_a_quote_of_the_note_and_the_log_says_so(tmp_path, entry):
    root = vault(tmp_path, sources=entry)
    (root / "data" / "scan.pdf").write_bytes(b"%PDF\xff\xfe\x00")
    in_sleep(root)
    for bad in ([], ["x"], ["not in the note"]):
        code, _, err = verify(root, *bad, via=entry)
        assert code == 2 and not is_checked(root), (bad, err)
    code, _, err = verify(root, PHRASE, via=entry)
    assert code == 0 and is_checked(root), err
    assert Vault(root).rows("verified.tsv", 5)[-1][4] == f"unchecked: {PHRASE}"


def test_a_quote_sb_found_is_logged_as_it_is(tmp_path):
    root = vault(tmp_path)
    in_sleep(root)
    assert verify(root, PHRASE)[0] == 0
    assert Vault(root).rows("verified.tsv", 5)[-1][4] == PHRASE


# ---- E5: a minus in front --------------------------------------------------------------------------------------------------------

def test_each_quote_of_a_group_may_begin_with_a_minus(tmp_path):
    root = vault(tmp_path, "-0,551", "-0,551 and -0,772")
    add_note(root, "m", project="p", title="Heating of a rod", cue="rod", gist="It says -0,772 here.", extra={"sources": f"[{SRC}]"})
    code, _, err = verify(root, "-0,551", "-0,772", slugs=("n", "m"))
    assert code == 0 and is_checked(root) and is_checked(root, "m"), err


def test_a_quote_left_out_is_not_taken_from_the_next_option(tmp_path, capsys):
    root = vault(tmp_path)
    sb(root, "sleep", "begin")
    with pytest.raises(SystemExit):
        sb(root, "sleep", "verified", "n", "--quote", "--via", SRC)
    assert not is_checked(root)


# ---- E6: ten a sleep -------------------------------------------------------------------------------------------------------------

def test_a_sleep_checks_ten_old_notes_again(tmp_path):
    root = world(tmp_path, active=60)
    sb(root, "sleep", "begin")
    first = listed_hot(plan(root))
    assert len(first) == 10 and listed_hot(plan(root)) == first


def test_new_notes_are_not_counted_among_the_ten(tmp_path):
    root = world(tmp_path, verify=20, active=60)
    text = plan(root)
    assert "## 4. Verify: 20 new or changed, 10 to check again" in text


# ---- E7: what the agents are told --------------------------------------------------------------------------------------------------

def test_agents_name_their_model_by_alias():
    files = sorted(PLUGIN.rglob("*.md"))
    assert files
    for f in files:
        text = f.read_text(encoding="utf-8")
        assert not re.search(r"claude-(?:opus|sonnet|haiku|fable)-\d", text), f"{f.name} names a fixed version"
        for m in re.findall(r"(?m)^model: (.*)$", text):
            assert m in ("opus", "sonnet", "haiku", "inherit"), f"{f.name}: {m}"


def test_plan_and_sleeper_ask_for_the_main_claim(tmp_path):
    assert "main claim" in plan(world(tmp_path, active=3))
    assert "main claim" in (PLUGIN / "agents" / "sleeper.md").read_text(encoding="utf-8")


def test_core_notes_and_changed_notes_get_a_whole_check(tmp_path):
    """In the trial sleep of 2026-12-27 the ten notes checked again were right; two core notes and a changed one kept an outdated sentence
    under a fresh date: the plan asked to compare them with the newer notes only."""
    sleeper = (PLUGIN / "agents" / "sleeper.md").read_text(encoding="utf-8")
    core = sleeper[sleeper.index("**Core notes.**"):sleeper.index("4. **Condense.**")]
    assert "**Changed notes.**" in sleeper and "to its end" in core and "at its own source" in core and "stays unmarked" in core
    assert "also a changed one" in plan(world(tmp_path, verify=1))
