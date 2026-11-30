"""Shared test helpers: demo vault copy, in-process CLI runner, note writer."""
import contextlib
import io
import os
import re
import shutil
from pathlib import Path

from scientific_brain.cli import main
from scientific_brain.vault import Vault

DEMO = Path(__file__).resolve().parents[1] / "examples" / "vault"


def make_vault(tmp_path) -> Path:
    dst = tmp_path / "vault"
    shutil.copytree(DEMO, dst)
    return dst


def sb(vault, *args):
    """Run the CLI in-process; returns (exit code, stdout, stderr)."""
    out, err, old = io.StringIO(), io.StringIO(), os.environ.get("SB_VAULT")
    os.environ["SB_VAULT"] = str(vault)
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(list(args))
    finally:
        if old is None:
            os.environ.pop("SB_VAULT")
        else:
            os.environ["SB_VAULT"] = old
    return code, out.getvalue(), err.getvalue()


def add_note(vault, slug, loc="notes", project="heat", type="finding", title="A title", cue="a cue",
             gist="Gist: a gist.", body="", extra=None, drop=()):
    """Write a valid note (override fields via arguments, remove keys via drop)."""
    fields = {"title": title, "type": type, "project": project, "created": "2026-11-01", "updated": "2026-11-01",
              "cue": cue}
    if type in ("finding", "derivation"):
        fields["sources"] = "[src/ftcs.py]"
    if type == "source":
        fields["ref"] = "morton-mayers-2005"
    if loc == "archive":
        fields.update({"archived": "2026-11-02", "archived_why": "faded"})
    fields.update(extra or {})
    text = "---\n" + "".join(f"{k}: {x}\n" for k, x in fields.items() if k not in drop) + "---\n\n" + gist + "\n"
    if type == "decision":
        text += "\n## Rejected\n- nothing\n"
    if type == "question":
        text += "\n## Depends on\n- nothing\n"
    path = Path(vault) / loc / project / f"{slug}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text + body, encoding="utf-8")
    return path


def init_vault(tmp_path, name="v") -> Path:
    """An empty vault made by `sb init`."""
    root = Path(tmp_path) / name
    code, _, err = sb(root, "init", str(root))
    assert code == 0, err
    return root


def write_log(vault, name, *rows):
    """Replace .sb/<name> with the given rows (tuples or ready-made lines); returns the path."""
    path = Path(vault) / ".sb" / name
    path.parent.mkdir(exist_ok=True)
    path.write_text("".join(("\t".join(map(str, r)) if isinstance(r, (tuple, list)) else r) + "\n" for r in rows), encoding="utf-8")
    return path


def via(vault, *slugs) -> str:
    """What `sb sleep verified --via` may name for slugs since F7: an entry of a note's sources, a neighbour the running
    sleep's plan listed under it, or before a plan a note it links to or that links to it; the first that fits all of
    slugs, else one that fits the first, else a note outside slugs (which sb refuses)."""
    vt = Vault(Path(vault))
    try:
        marker = (vt.sb_dir / "sleeping").read_text(encoding="utf-8").split("\n")
    except OSError:
        marker = []
    planned = any(ln.startswith("planday\t") for ln in marker)
    notes = {}
    for rel in vt.scan("notes"):
        try:
            notes[rel.rsplit("/", 1)[1][:-3]] = vt.read(rel)
        except Exception:  # a broken note is skipped, as sb skips it
            pass

    def fits(s):
        n = notes.get(s)
        out = [x for x in (n.get("sources") or []) if x and x != "TODO"] if n else []
        if planned:
            out += [ln.split("\t")[1].partition("|")[2] for ln in marker
                    if ln.startswith("via\t") and ln.split("\t")[1].partition("|")[0] == s]
        elif n:
            out += sorted(n.targets) + sorted(o for o, m in notes.items() if s in m.targets)
        return out
    ways = [fits(s) for s in slugs if s in notes] or [[]]
    common = [x for x in ways[0] if all(x in w for w in ways[1:])]
    return (common or ways[0] or sorted(set(notes) - set(slugs)) or ["none"])[0]


def quote_args(vault, name, slugs) -> list:
    """`--quote` arguments for `sleep verified <slugs> --via <name>`, one per note: what a sleeper that looked would quote, a
    number or word of the note that stands in what `name` is (found by sb's own check); [] where sb reads nothing. Where the
    source file holds nothing of the note, the title is added to it first: the figures the note reports are in its source."""
    from scientific_brain import sleep
    vt, out = Vault(Path(vault)), []
    for s in slugs:
        try:
            n = vt.read(vt.find(s, ("notes",)))
            w = sleep.witness(vt, n, name)
        except Exception:  # noqa: BLE001  (no such note, a note sb cannot read: sb says so itself)
            return []
        if w is None:
            return []
        text = sleep.note_text(n)
        for attempt in (0, 1):
            words = sleep.NUMBER.findall(text) + re.findall(r"\w[\w.,-]*\w|\w", text)
            hit = None
            for c in words:
                try:
                    sleep.check_quote(vt, s, n, name, c)
                except Exception:  # noqa: BLE001  (SbError: this candidate is not in both)
                    continue
                hit = c
                break
            if hit or attempt or w[0] != "file":
                break
            with open(w[1], "a", encoding="utf-8") as f:
                f.write(f"\n# {n.get('title')} {n.get('cue')}\n")
        out += ["--quote", hit or (words[0] if words else "x")]  # a quote sb refuses where nothing fits
    return out


def vargs(vault, *slugs) -> list:
    """`--via <name> [--quote ...]` for the notes: the way `via` names (an entry of the sources, a neighbour) and the quotes
    sb wants where it can read that."""
    name = via(vault, *slugs)
    return ["--via", name, *quote_args(vault, name, slugs)]
