"""Plugin wiring, rule texts and release number of the present-lines release.

Goals: SessionStart runs at every kind of start (no matcher), UserPromptSubmit calls `sb-hook.sh prompt` within 10 s, the
script hands the event and the payload to `sb hook` and keeps quiet for `prompt` without sb; an end-to-end run of the plugin
script against the real CLI says and keeps silent as the hooks do; `sb hook` knows `prompt`; RULES.md has a short `## Present`
section between Write and Reconsolidate with the question that decides push or pull, and the sleep section tells that a line
`was present until` is an instruction that ran out; the sleeper, the design notes and the README mention the feature; the
version is 0.4.0 in all four places.
"""
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import scientific_brain
from now_helpers import NEW_HEADER, START_HEADER, at, cap, init_vault, make_vault, sb  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]
PLUGIN, SRC = ROOT / "plugin", ROOT / "src"
HOOK = PLUGIN / "scripts" / "sb-hook.sh"
VERSION = "0.4.0"


def hooks():
    return json.loads((PLUGIN / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]


def flat(text):
    return " ".join(text.split())


# ---- hooks.json ------------------------------------------------------------------------------------------------------

def test_the_plugin_wires_three_events():
    assert set(hooks()) == {"PostToolUse", "SessionStart", "UserPromptSubmit"}


def test_session_start_has_no_matcher_so_it_runs_for_clear_and_compact_too():
    groups = hooks()["SessionStart"]
    assert len(groups) == 1 and "matcher" not in groups[0]
    (h,) = groups[0]["hooks"]
    assert h["type"] == "command" and h["command"].endswith("scripts/sb-hook.sh session-start") and h["timeout"] > 0


def test_the_prompt_event_calls_the_script_with_prompt_and_a_short_timeout():
    groups = hooks()["UserPromptSubmit"]
    assert len(groups) == 1 and not groups[0].get("matcher")
    (h,) = groups[0]["hooks"]
    assert h["type"] == "command" and "sb-hook.sh prompt" in h["command"] and h["timeout"] == 10
    assert h["command"].startswith('"${CLAUDE_PLUGIN_ROOT}"')


def test_the_after_edit_hook_is_unchanged():
    post = hooks()["PostToolUse"][0]
    assert set(post["matcher"].split("|")) == {"Write", "Edit", "MultiEdit"}
    assert "sb-hook.sh after-edit" in post["hooks"][0]["command"]


def test_every_hook_command_names_a_script_that_exists_and_runs():
    for groups in hooks().values():
        for g in groups:
            for h in g["hooks"]:
                m = re.search(r'/(scripts/[\w.-]+)', h["command"])
                assert m and (PLUGIN / m.group(1)).is_file() and os.access(PLUGIN / m.group(1), os.X_OK), h["command"]


def test_the_script_is_executable():
    assert HOOK.stat().st_mode & stat.S_IXUSR


def test_sb_hook_knows_the_prompt_event_and_names_the_others(capsys):
    from scientific_brain.cli import main
    with pytest.raises(SystemExit):
        main(["hook", "no-such-event"])
    err = capsys.readouterr().err
    assert "prompt" in err and "session-start" in err and "after-edit" in err


# ---- the script ------------------------------------------------------------------------------------------------------

@pytest.fixture
def fake_sb(tmp_path):
    """A directory with an `sb` that prints its arguments and the stdin it got."""
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "sb").write_text('#!/bin/sh\necho "ARGS: $*"\ncat\n')
    (bin_ / "sb").chmod(0o755)
    return bin_


@pytest.mark.parametrize("event", ["prompt", "session-start", "after-edit"])
def test_the_script_hands_the_event_and_the_payload_to_sb_hook(fake_sb, event):
    r = subprocess.run(["/bin/sh", str(HOOK), event], input='{"session_id": "S1"}', capture_output=True, text=True, timeout=20,
                       env={"PATH": f"{fake_sb}:/usr/bin:/bin"})
    assert r.returncode == 0 and r.stdout.splitlines() == [f"ARGS: hook {event}", '{"session_id": "S1"}'], (r.stdout, r.stderr)


@pytest.mark.parametrize("event,says", [("prompt", False), ("after-edit", False), ("session-start", True)])
def test_without_sb_on_the_path_only_the_session_start_speaks(tmp_path, event, says):
    empty = tmp_path / "empty"
    empty.mkdir()
    r = subprocess.run(["/bin/sh", str(HOOK), event], input='{"session_id": "S1"}', capture_output=True, text=True, timeout=20,
                       env={"PATH": str(empty)})
    assert r.returncode == 0 and r.stderr == ""
    assert ("not on PATH" in r.stdout) is says and (r.stdout == "") is (not says)


def run_with_sb(tmp_path, body, event):
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "sb").write_text(f"#!/bin/sh\n{body}\n")
    (bin_ / "sb").chmod(0o755)
    return subprocess.run(["/bin/sh", str(HOOK), event], input="{}", capture_output=True, text=True, timeout=20,
                          env={"PATH": f"{bin_}:/usr/bin:/bin"})


def test_a_failing_cli_never_blocks_a_prompt(tmp_path):
    r = run_with_sb(tmp_path, 'echo "usage: sb hook" >&2\nexit 2', "prompt")  # an older sb refusing `prompt`
    assert r.returncode == 0 and r.stderr == "" and r.stdout == ""


def test_the_prompt_text_of_the_cli_comes_through(tmp_path):
    r = run_with_sb(tmp_path, 'echo "named line"\necho noise >&2', "prompt")
    assert r.returncode == 0 and r.stdout == "named line\n" and r.stderr == ""


def test_other_events_keep_the_exit_code_of_the_cli(tmp_path):
    assert run_with_sb(tmp_path, "exit 2", "after-edit").returncode == 2


def test_the_plugin_script_and_the_real_cli_agree_from_start_to_prompt(tmp_path):
    v = init_vault(tmp_path)
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "sb").write_text(f'#!/bin/sh\nexec "{sys.executable}" -m scientific_brain.cli "$@"\n')
    (bin_ / "sb").chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_}:/usr/bin:/bin", "PYTHONPATH": str(SRC), "SB_VAULT": str(v), "SB_TODAY": "2026-12-04T12:00",
           "SB_NO_UPDATE": "1"}
    env.pop("CLAUDE_PLUGIN_ROOT", None)

    def run(event, payload="S1"):
        r = subprocess.run(["/bin/sh", str(HOOK), event], input=json.dumps({"session_id": payload}), capture_output=True, text=True,
                           timeout=60, env=env)
        assert r.returncode == 0, r.stderr
        return r.stdout

    assert run("session-start") == "" and run("prompt") == ""
    i, _ = cap(v, "gamma is busy", "--now")  # in this process, SB_TODAY of the test
    assert run("prompt") == f"{NEW_HEADER}\n- {i} until 2026-12-05 12:00: gamma is busy\n"
    assert run("prompt") == ""
    assert run("session-start", "S2") == f"{START_HEADER}\n- {i} until 2026-12-05 12:00: gamma is busy\n"
    assert run("session-start", "S1").startswith(START_HEADER) and run("prompt", "S1") == ""


# ---- texts -----------------------------------------------------------------------------------------------------------

def rules():
    return (SRC / "scientific_brain" / "RULES.md").read_text(encoding="utf-8")


def section(text, name):
    m = re.search(rf"^## {name}\n(.*?)(?=^## |\Z)", text, re.S | re.M)
    assert m, f"no section '## {name}'"
    return m.group(1)


def test_rules_has_the_present_section_between_write_and_reconsolidate():
    heads = re.findall(r"^## (.+)$", rules(), re.M)
    assert heads.count("Present") == 1
    assert heads.index("Write") < heads.index("Present") < heads.index("Reconsolidate")
    assert heads == ["Read", "Write", "Present", "Reconsolidate", "Sleep", "Never"]


def test_the_present_section_is_short():
    words = len(section(rules(), "Present").split())
    assert 40 <= words <= 200, words  # about 180 words at most


def test_the_present_section_asks_the_deciding_question():
    text = flat(section(rules(), "Present"))
    assert "must the next session know this before it does anything, whatever the topic?" in text.lower()  # a lead-in may lower the M
    assert "--now" in text and "sb now" in text


@pytest.mark.parametrize("needle", ["busy", "connection", "paper X", "Friday", "doubt", "date", "subagent", "CLAUDE.md"])
def test_the_present_section_covers_the_cases(needle):
    assert needle.lower() in section(rules(), "Present").lower()


def test_the_sleep_section_treats_an_expired_instruction_as_such():
    text = flat(section(rules(), "Sleep"))
    assert "was present until" in text and re.search(r"discard|drop|reject", text, re.I)


def test_sb_rules_prints_the_new_section_with_no_placeholder_left(tmp_path):
    code, out, err = sb(make_vault(tmp_path), "rules")
    assert code == 0 and "## Present" in out and not re.search(r"\{[a-z_]+\}", section(out, "Present"))


def test_the_sleeper_knows_the_suffix():
    text = flat((PLUGIN / "agents" / "sleeper.md").read_text(encoding="utf-8"))
    assert "was present until" in text


def test_the_design_notes_name_the_memory_and_the_files():
    text = (ROOT / "docs" / "design.md").read_text(encoding="utf-8")
    assert "Prospective memory" in text and "now.tsv" in text and "now-seen" in text


def test_the_readme_tells_how_to_capture_a_present_line_and_names_the_prompt_hook():
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "sb capture" in text and "--now" in text
    assert re.search(r"UserPromptSubmit|prompt hook|every prompt|each prompt", text, re.I)


# ---- version ---------------------------------------------------------------------------------------------------------

def test_the_version_is_the_same_in_all_four_places():
    py = re.search(r'^version = "(.+)"', (ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.M).group(1)
    plugin = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["version"]
    ref = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))["plugins"][0]["source"]["ref"]
    assert (py, scientific_brain.__version__, plugin, ref) == (VERSION, VERSION, VERSION, f"v{VERSION}")


def test_the_cli_reports_the_version(capsys):
    from scientific_brain.cli import main
    with pytest.raises(SystemExit) as e:
        main(["--version"])
    assert e.value.code == 0 and capsys.readouterr().out.strip() == f"sb {VERSION}"
