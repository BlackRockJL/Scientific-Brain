"""Self-tests of the everyday simulation (sim.Life and sim.Sleeper): each option does what it says, on tiny vaults."""
from datetime import date, datetime, timedelta

import pytest
import sim
from sim import Sleeper

from scientific_brain.vault import Vault

START = date(2026, 11, 2)


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    monkeypatch.setenv("SB_TODAY", "2026-11-01T12:00")


def queue_life(tmp_path, types, **kw):
    """A life whose verify queue holds one unchecked note per entry of types, oldest first (the order of the plan)."""
    life = sim.make_life(tmp_path, notes=10, **kw)
    for k, t in enumerate(types):
        life.note(t, day=START - timedelta(days=len(types) - k))
    return life


def sleep_of(tmp_path, types, sl, **kw):
    life = queue_life(tmp_path, types, **kw)
    return life, life.sleep(sl)


def const(**kw):
    return lambda d, day: dict(kw)


# ---- the sleeper ----------------------------------------------------------------------------------------------------

def test_default_sleeper_does_all_with_unit_cost(tmp_path):
    _, r = sleep_of(tmp_path, ["finding"] * 12, Sleeper("d"))
    assert r["verify_planned"] == r["listed"]["verify"] + r["listed"]["hot"] > 12  # the most active notes are listed too
    assert (r["verify_done"], r["verify_open"], r["units"], r["gave_up"]) == (r["verify_planned"], 0, r["verify_planned"], False)  # a
    # note to check again costs as a check does (sim since the review of 2026-11-30)
    assert r["verify_types"] == {"finding": 12} and r["dream"]["done"] == 0 and not r["idle"]


def test_cost_by_type_buys_fewer_derivations(tmp_path):
    types = ["derivation"] * 2 + ["finding"] * 10
    (tmp_path / "a").mkdir(), (tmp_path / "b").mkdir()
    _, flat = sleep_of(tmp_path / "a", types, Sleeper("flat", cap=6))
    _, dear = sleep_of(tmp_path / "b", types, Sleeper("dear", cap=6, cost={"derivation": 5}))
    assert flat["verify_types"] == {"derivation": 2, "finding": 4} and flat["units"] == 6
    assert dear["verify_types"] == {"derivation": 1, "finding": 1} and dear["units"] == 6  # the second one is skipped


def test_head_blocks_ends_the_phase_at_a_dear_item(tmp_path):
    types = ["finding"] * 2 + ["derivation"] + ["finding"] * 6
    sl = dict(cap=6, cost={"derivation": 5})
    _, skip = sleep_of(tmp_path, types, Sleeper("skips", **sl))
    assert skip["verify_done"] == 6 and "derivation" not in skip["verify_types"]
    (tmp_path / "b").mkdir()
    _, block = sleep_of(tmp_path / "b", types, Sleeper("blocks", head_blocks=True, **sl))
    assert block["verify_done"] == 2 and block["units"] == 2 and block["verify_open"] == block["verify_planned"] - 2


def test_give_up_on_a_long_list_leaves_verify_and_dream_open(tmp_path):
    life, r = sleep_of(tmp_path, ["finding"] * 30, Sleeper("gives up", give_up=(10, 3), dream=True))
    assert r["listed"]["verify"] == 30 and r["verify_planned"] > 30
    assert (r["verify_done"], r["verify_open"], r["gave_up"]) == (3, r["verify_planned"] - 3, True)
    assert r["dream"]["listed"] > 0 and r["dream"]["done"] == 0
    assert life.queues()["verify"] >= 27  # the notes it did not look at are still unchecked


def test_give_up_does_not_trigger_on_a_short_list(tmp_path):
    _, r = sleep_of(tmp_path, ["finding"] * 8, Sleeper("patient", give_up=(30, 3)))
    assert r["verify_planned"] <= 30 and r["verify_done"] == r["verify_planned"] and not r["gave_up"]


def test_verify_take_gets_list_length_and_units_left(tmp_path):
    calls = []

    def take(n, left):
        calls.append((n, left))
        return n // 6

    _, r = sleep_of(tmp_path, ["finding"] * 30, Sleeper("free", cap=20, verify_take=take))
    assert calls == [(r["verify_planned"], 20)] and r["verify_done"] == r["verify_planned"] // 6 == r["units"]


def test_dream_is_done_only_when_asked_and_when_verify_is_done(tmp_path):
    life, r = sleep_of(tmp_path, ["finding"] * 30, Sleeper("dreams", dream=True, link_share=1.0))
    dr = r["dream"]
    assert dr["listed"] > 0 and dr["done"] == dr["listed"] == dr["linked"] and r["units"] == r["verify_planned"] + dr["done"]
    linked = [n for n in (Vault(life.root).read(rel) for rel in sim.notes_dir(life.root).values()) if n.targets]
    assert len(linked) == 2 * dr["linked"]  # both notes of a pair got the link
    (tmp_path / "b").mkdir()
    _, plain = sleep_of(tmp_path / "b", ["finding"] * 30, Sleeper("plain"))
    assert plain["dream"]["listed"] > 0 and plain["dream"]["done"] == 0  # without the option nothing is dreamed


def test_a_sleep_without_work_is_marked_idle(tmp_path):
    life, r = sleep_of(tmp_path, ["finding"] * 3, Sleeper("idle", skip=("inbox", "condense", "forget", "verify")))
    assert r["idle"] and r["verify_done"] == 0 and life.recs[0]["units"] == 0


# ---- the day: sessions, sleep length, overlap, clock ----------------------------------------------------------------

def test_session_after_midnight_lies_on_the_next_date(tmp_path):
    life = sim.make_life(tmp_path, notes=5, sessions=["09:00", "24:30"])
    life.live(2, const(captures=2), Sleeper("d"))
    ats = [s["at"] for s in life.sessions]
    assert ats[:2] == [datetime(2026, 11, 2, 9, 0), datetime(2026, 11, 3, 0, 30)]
    assert ats[2] == datetime(2026, 11, 3, 9, 0) and len(ats) == 4 and life.hours == (9, 24)
    assert life.days[0]["date"] == START and life.at().date() == date(2026, 11, 4)  # the day ended after midnight


def test_sessions_as_a_function_of_the_day(tmp_path):
    life = sim.make_life(tmp_path, notes=5, sessions=lambda day: ["08:15"] if day.weekday() < 5 else ["10:00", "12:00", "18:45"])
    life.live(7, const(captures=3), Sleeper("d"))  # 2 November 2026 is a Monday
    assert [len(s) for s in (life.times(START + timedelta(days=k)) for k in range(7))] == [1, 1, 1, 1, 1, 3, 3]
    assert len(life.sessions) == 5 + 6 and life.sessions[0]["at"] == datetime(2026, 11, 2, 8, 15)


def test_long_sleep_ends_after_midnight(tmp_path):
    life = queue_life(tmp_path, ["finding"] * 6, sessions=["23:00"], sleep_minutes=150)
    r = life.sleep(Sleeper("d"))
    assert r["at"] == datetime(2026, 11, 2, 23, 0) and r["done_at"] == datetime(2026, 11, 3, 1, 30) and r["day"] == START
    assert Vault(life.root).rows("sleep.tsv", 3)[-1][0] == "2026-11-03T01:30"


def test_next_session_waits_for_a_running_sleep_to_end(tmp_path):
    life = queue_life(tmp_path, ["finding"] * 40, sessions=["09:00", "10:00"], sleep_minutes=180)
    life.live(1, const(captures=2), Sleeper("d"))
    assert [s["at"].hour for s in life.sessions] == [9, 12]  # the second one starts when the sleep ended


def test_overlap_session_calls_the_hook_during_the_sleep(tmp_path, monkeypatch):
    seen, orig = [], sim.run

    def spy(v, *a, **k):
        if a[:2] == ("hook", "session-start"):
            seen.append((v / ".sb" / "sleeping").exists())
        return orig(v, *a, **k)

    monkeypatch.setattr(sim, "run", spy)
    life = queue_life(tmp_path, ["finding"] * 6, overlap=(0,), overlap_work=dict(captures=2, news=1, edits=0, recalls=0))
    n = life.n
    r = life.sleep(Sleeper("d"), 1)
    ov = r["overlap"]
    assert seen == [True] and ov["due"] is False and r["at"] < ov["at"] < r["done_at"]
    assert life.n == n + 1 and life.queues()["inbox"] >= 2  # its capture and new note happened
    assert any(s.get("overlap") for s in life.sessions)


def test_without_overlap_no_second_session(tmp_path):
    _, r = sleep_of(tmp_path, ["finding"] * 3, Sleeper("d"))
    assert "overlap" not in r


def test_clock_shift_jumps_back_and_forward(tmp_path):
    life = sim.make_life(tmp_path, notes=5, sessions=["09:00"], clock_shift={1: -30, 2: 1})
    life.live(3, const(captures=1), Sleeper("d"))
    ats = [s["at"] for s in life.sessions]
    assert ats == [datetime(2026, 11, 2, 9, 0), datetime(2026, 11, 2, 3, 0), datetime(2026, 11, 4, 10, 0)]
    assert len(life.days) == 3


def test_notes_through_sb_new_and_the_edit_hook(tmp_path, monkeypatch):
    edits = []
    orig = sim.hook_edit
    monkeypatch.setattr(sim, "hook_edit", lambda v, p: edits.append(p) or orig(v, p))
    life = sim.make_life(tmp_path, notes=3, use_new=True, edit_hook=True)
    slug = life.note("finding")
    rows = Vault(life.root).rows("usage.tsv", 4)
    assert any(r[2] == "create" and r[3] == slug for r in rows)  # `sb new` logged the use; a written file would not
    life.work(edits=1)
    assert len(edits) == 2 and edits[0].name == f"{slug}.md"  # filled by `sb new`, then edited
    (tmp_path / "p").mkdir()
    plain = sim.make_life(tmp_path / "p", notes=3)
    s2 = plain.note("finding")
    assert not any(r[3] == s2 and r[2] == "create" for r in Vault(plain.root).rows("usage.tsv", 4))


# ---- measures ---------------------------------------------------------------------------------------------------------

def test_day_records_carry_queues_age_and_empty_sleeps(tmp_path):
    life = sim.make_life(tmp_path, notes=10, unchecked=40, inbox=7)
    life.live(3, const(captures=3, news=2), Sleeper("idle", skip=("inbox", "condense", "forget", "verify")))
    for d in life.days:
        assert {"q_inbox", "q_verify", "q_forget", "oldest", "empty", "sleeps"} <= set(d)
        assert d["oldest"] is None or d["oldest"] >= 0
    assert life.days[-1]["oldest"] >= 1  # nothing is ever verified, so the first unchecked notes age
    assert sum(d["empty"] for d in life.days) == sum(r["idle"] for r in life.recs) > 0
    assert sum(d["sleeps"] for d in life.days) == len(life.recs)
