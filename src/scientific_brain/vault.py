"""Vault location, configuration, notes and the strict frontmatter subset."""
from __future__ import annotations

import contextlib
import errno
import functools
import os
import re
import stat
import threading
import time
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path

try:
    import fcntl
except ImportError:  # not POSIX: the vault lock is skipped
    fcntl = None

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib

LISTKEYS = {"sources", "superseded_by"}
SLUG = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*\Z")  # \Z: "$" would accept a trailing newline
WIKI = re.compile(r"\[\[([^\[\]\n]+)\]\]")  # no '[' inside: a run of '[[' stays linear
ITEM = re.compile(r'(\s*"[^"]*"\s*|[^,"]*)(?:,|$)')  # blanks belong to one branch only: no backtracking over a long run
KEY = re.compile(r"([a-z_][a-z0-9_]*):(?:\s+(.*))?$")
LOCATIONS = ("notes", "archive")
TEMP = re.compile(r"\..+\.[0-9a-f]{8}\.tmp\Z")  # name of a temporary file of write_atomic
DEFAULTS = {"projects": [], "folder_map": {}, "source_roots": [], "bibtex": [],
            "index": {"skip_sections": []},
            "update": {"auto": True}}
# Fixed by design, not settable: how search and condensing match, inbox and promotion limits. What a note may hold depends on the
# vault's writing style, so [limits] title_words, body_words and links set it per vault (min_coverage stays fixed).
# What depends on the vault (stability of notes, sleep budget) is learned from its logs, see usage.py.
LIMITS = {"title_words": 16, "body_words": 600, "links": 8, "min_coverage": 0.5}
LIFECYCLE = {"inbox_wait_days": 30, "new_per_day": 3, "condense_coverage": 0.6, "max_promotion_rate": 0.25, "dream_pairs": 5}
# Logs under .sb/ by (column of the date, leading fields that must be filled); a row failing this is junk and no row.
ROWFORM = {"usage.tsv": (0, 4), "vetoes.tsv": (0, 2), "sleep.tsv": (0, 1), "seeds.tsv": (0, 3), "listed.tsv": (0, 2), "again.tsv": (0, 2),
           "condense.tsv": (0, 2), "unrelated.tsv": (0, 3), "unverifiable.tsv": (0, 2), "verified.tsv": (0, 3), "renames.tsv": (2, 3), "inbox-done.tsv": (1, 3),
           "now.tsv": (1, 2)}
OUTCOME = re.compile(r"(wait|dropped|expired|note:.+)\Z")  # third column of inbox-done.tsv: a row cut off inside it is no booking
_DAYS = {}  # text -> whether it opens with a calendar day (YYYY-MM-DD, then end, T or blank)
PER_VAULT = ("title_words", "body_words", "links")  # the keys of [limits] that sb.toml sets
RETIRED = ("activation", "lifecycle")  # sb.toml sections of sb <= 0.2.1; read no more, reported by check


class SbError(Exception):
    pass


class ParseError(SbError):
    def __init__(self, where: str, msg: str):
        super().__init__(f"{where}: {msg}")
        self.where, self.msg = where, msg


def clean(s) -> str:
    """One line: tabs, line breaks and runs of blanks become a single space."""
    return " ".join(str(s).split())


def nfc(s: str) -> str:
    return unicodedata.normalize("NFC", s)


def read_raw(path) -> str:
    """Text of a note exactly as stored (UTF-8, line endings kept); a file that cannot be read is an SbError."""
    try:
        with open(path, encoding="utf-8", newline="") as f:
            return f.read()
    except (OSError, UnicodeError) as e:
        raise SbError(f"{path}: cannot read file: {e}") from e


_WRITES = [0]  # counts write_atomic calls; the parsed notes are dropped when it changed
_PARSED, _PARSED_MAX, _SETTLE_NS = {}, 20000, 2_000_000_000  # (vault root, rel) -> (file identity, Note)


def write_new(path, text: str):
    """Create path with text, never half and never over an existing file: the text goes to a temporary file in the same
    folder, which is then linked to the name (os.link fails if the name exists) and removed. A file system without hard
    links gets the exclusive open of the name instead. FileExistsError if path exists."""
    _WRITES[0] += 1
    path = Path(path)
    tmp = path.with_name(f".{path.name}.{os.urandom(4).hex()}.tmp")  # matches TEMP
    try:
        with open(tmp, "x", encoding="utf-8", newline="") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.link(tmp, path)
        except FileExistsError:
            raise
        except OSError as e:
            if e.errno not in (errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EXDEV, errno.EMLINK, errno.ENOSYS):
                raise
            with open(path, "x", encoding="utf-8", newline="") as f:  # no hard links here: exclusive, removed if cut
                try:
                    f.write(text)
                except BaseException:
                    f.close()
                    path.unlink(missing_ok=True)
                    raise
    finally:
        with contextlib.suppress(OSError):
            os.unlink(tmp)


def write_atomic(path, text: str, mode=None):
    """Replace path by text via a temporary file in the same folder and os.replace, so a failed write leaves the old file
    whole. Line endings are written as given. The file keeps its mode (a new one gets mode, if given); a file without
    write permission is not replaced, as writing it in place would fail too."""
    _WRITES[0] += 1
    real = Path(os.path.realpath(path))  # through a symlink, not over it
    try:
        st = os.stat(real)
    except FileNotFoundError:
        st = None
    if st is not None and not os.access(real, os.W_OK):
        raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(path))
    tmp = real.with_name(f".{real.name}.{os.urandom(4).hex()}.tmp")  # matches TEMP
    try:
        with open(tmp, "x", encoding="utf-8", newline="") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        if (m := stat.S_IMODE(st.st_mode) if st is not None else mode) is not None:
            os.chmod(tmp, m)
        os.replace(tmp, real)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _is_day(t: str) -> bool:
    ok = _DAYS.get(t)
    if ok is None:
        try:
            date.fromisoformat(t[:10])
            ok = len(t) == 10 or t[10] in "T "
        except ValueError:
            ok = False
        if len(_DAYS) < 10000:
            _DAYS[t] = ok
    return ok


def unquote(v: str) -> str:
    return v[1:-1] if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'" else v


def quote(v: str) -> str:
    return '"%s"' % v.replace('"', "'") if v and (v[0] in "[\"'" or v != v.strip()) else v


def parse_value(key: str, v: str, where: str):
    if v.startswith("["):
        if not v.endswith("]"):
            raise ParseError(where, "unclosed list, expected [a, b]")
        val, inner, pos = [], v[1:-1], 0
        while True:  # every item is "quoted" or free of quotes; anything else is an error, not a dropped item
            m = ITEM.match(inner, pos)
            if not m:
                raise ParseError(where, f"bad list item near {inner[pos:pos + 20]!r}")
            if (x := unquote(m[1].strip())):
                val.append(x)
            if not m[0].endswith(","):
                break
            pos = m.end()
    else:
        val = unquote(v)
    if (key in LISTKEYS) != isinstance(val, list):
        raise ParseError(where, f"'{key}' expects " + ("a list [a, b]" if key in LISTKEYS else "a single value"))
    return val


def parse_frontmatter(text: str, name: str):
    """Return (meta, key->line, body, first body line)."""
    lines = text.split("\n")
    if lines[0].rstrip() != "---":
        if lines[0].startswith("\ufeff"):
            raise ParseError(f"{name}:1", "file must start with '---', not with a byte order mark (BOM)")
        raise ParseError(f"{name}:1", "file must start with '---'")
    meta, where = {}, {}
    for i in range(1, len(lines)):
        ln, n = lines[i].rstrip(), i + 1
        if ln == "---":
            return meta, where, "\n".join(lines[i + 1:]), n + 1
        if not ln:
            continue
        m = KEY.match(ln)
        if not m:
            raise ParseError(f"{name}:{n}", f"expected 'key: value', got {ln[:40]!r}")
        if m[1] in meta:
            raise ParseError(f"{name}:{n}", f"duplicate key '{m[1]}'")
        meta[m[1]], where[m[1]] = parse_value(m[1], (m[2] or "").strip(), f"{name}:{n}"), n
    raise ParseError(f"{name}:{len(text.rstrip().splitlines())}", "frontmatter is not closed with '---'")


@dataclass
class Note:
    rel: str            # path relative to the vault, posix
    meta: dict
    lines: dict
    body: str
    body_line: int
    raw: str

    @property
    def location(self): return self.rel.split("/")[0]
    @property
    def slug(self): return self.rel.rsplit("/", 1)[1][:-3]
    @property
    def folder(self): return nfc(self.rel.split("/")[1])  # a folder from an NFD file system names the same project
    def get(self, k, d=""): return self.meta.get(k, d)

    @functools.cached_property
    def gist(self):
        para = []
        for ln in self.body.split("\n"):
            if ln.strip():
                para.append(ln.strip())
            elif para:
                break
        return re.sub(r"^Gist:\s*", "", " ".join(para), flags=re.I)

    @functools.cached_property
    def targets(self):
        return list(dict.fromkeys(t.strip() for t in WIKI.findall(self.body)))

    @property
    def headings(self):
        return set(re.findall(r"^##[ \t]+(.+?)[ \t]*$", self.body, flags=re.M))


class Listing(Mapping):
    """The result of Vault.scan: rel path -> (mtime_ns, size), the stat read on first use of an entry."""

    def __init__(self, entries: dict):
        self._e, self._st = entries, {}

    def __getitem__(self, rel):
        if rel not in self._st:
            st = self._e[rel].stat()
            self._st[rel] = (st.st_mtime_ns, st.st_size)
        return self._st[rel]

    def __iter__(self):
        return iter(self._e)

    def items(self):
        st = self._st
        for rel, e in self._e.items():
            if rel not in st:
                try:
                    x = e.stat()
                except OSError:  # gone since the listing
                    continue
                st[rel] = (x.st_mtime_ns, x.st_size)
            yield rel, st[rel]

    def __len__(self):
        return len(self._e)

    def __contains__(self, rel):
        return rel in self._e


_HELD = threading.local()  # vault root -> depth of Vault.locked() in this thread


class Vault:
    def __init__(self, root: Path):
        self.root = root.resolve()
        try:
            user = tomllib.loads((self.root / "sb.toml").read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
            raise SbError(f"{self.root / 'sb.toml'}: {e}")
        for k, default in DEFAULTS.items():
            val = user.get(k, default)
            bad = (not isinstance(val, type(default)) or isinstance(val, bool)
                   or (k == "index" and not all(isinstance(x, list) and all(isinstance(s, str) for s in x) for x in val.values()))
                   or (k == "update" and not all(isinstance(x, bool) for x in val.values()))
                   or (isinstance(default, list) and not all(isinstance(x, str) for x in val))
                   or (k == "folder_map" and not all(isinstance(x, str) for x in val.values())))
            if bad:
                raise SbError(f"{self.root / 'sb.toml'}: '{k}' has the wrong type or a non-numeric value")
        self.cfg = {k: (DEFAULTS[k] | user.get(k, {}) if isinstance(DEFAULTS[k], dict) else user.get(k, DEFAULTS[k]))
                    for k in DEFAULTS}
        self.cfg["limits"], self.cfg["lifecycle"] = dict(LIMITS), dict(LIFECYCLE)
        lim = user.get("limits")
        for k in PER_VAULT if isinstance(lim, dict) else ():
            if k in lim:
                val = lim[k]
                if not isinstance(val, int) or isinstance(val, bool) or val < 1:
                    raise SbError(f"{self.root / 'sb.toml'}: '[limits] {k}' has the wrong type or is not above 0")
                self.cfg["limits"][k] = val
        other = [x for x in lim if x not in PER_VAULT] if isinstance(lim, dict) else None  # keys of [limits] that are not read
        self.ignored = (["[limits]" + (" " + ", ".join(other) if other is not None else "")] if other != [] and "limits" in user else []) + [
            f"[{k}]" + (" " + ", ".join(user[k]) if isinstance(user[k], dict) else "") for k in RETIRED if k in user]
        self.sb_dir = self.root / ".sb"

    def scan(self, loc: str) -> "Listing":
        """rel path -> (mtime_ns, size) for <loc>/<project>/*.md. The names are listed at once; a file is stat-ed only
        when its entry is asked for, so a caller that only walks the paths pays no stat per file."""
        out, base = {}, self.root / loc
        if base.is_dir():
            for d in os.scandir(base):
                if d.is_dir() and not d.name.startswith("."):
                    head = f"{loc}/{d.name}/"
                    for f in os.scandir(d.path):
                        name = f.name
                        if name.endswith(".md") and name[0] != ".":
                            if f.is_symlink():
                                try:
                                    f.stat()
                                except OSError:  # dangling symlink
                                    continue
                            out[head + name] = f
        return Listing(out)

    @contextlib.contextmanager
    def locked(self):
        """Exclusive lock of the vault (flock on .sb/lock) for a short read-modify-write; other sessions wait for it.
        Nested use in one thread does not wait on itself. Without fcntl (not POSIX) or a lock file that cannot be opened
        (read-only vault, a file system without locks) it runs unlocked, as before."""
        held = _HELD.__dict__.setdefault("roots", {})
        key, f = str(self.root), None
        if not held.get(key) and fcntl is not None:
            try:
                self.sb_dir.mkdir(exist_ok=True)
                f = open(self.sb_dir / "lock", "a")
                fcntl.flock(f, fcntl.LOCK_EX)
            except OSError:
                if f is not None:
                    f.close()
                f = None
        held[key] = held.get(key, 0) + 1
        try:
            yield
        finally:
            held[key] -= 1
            if f is not None:
                f.close()  # closing the file releases the lock

    def ignore_lock(self):
        """A .gitignore written by `sb init` before the lock existed (it ignores .sb/index.sqlite) gets .sb/lock as well,
        once; any other is left alone."""
        p = self.root / ".gitignore"
        try:
            text = p.read_text(encoding="utf-8")
            lines = [x.strip() for x in text.splitlines()]
            if any(x.startswith(".sb/index.sqlite") for x in lines) and ".sb/lock" not in lines:
                with open(p, "a", encoding="utf-8") as f:
                    f.write("\n" * (not text.endswith("\n")) + ".sb/lock\n")
        except (OSError, UnicodeError):
            pass

    def temp_files(self) -> list:
        """Relative paths of temporary files that write_atomic left behind (a killed process) in .sb/ and the project folders."""
        dirs = [self.sb_dir] + [d for loc in LOCATIONS if (self.root / loc).is_dir() for d in (self.root / loc).iterdir()]
        return sorted(f.relative_to(self.root).as_posix() for d in dirs if d.is_dir() for f in d.iterdir() if TEMP.match(f.name))

    def append(self, name: str, *fields):
        """Append one tab-separated line to .sb/<name> (the logs are never rewritten); a failed write cuts the file back."""
        self.sb_dir.mkdir(exist_ok=True)
        line = ("\t".join(clean(x) for x in fields) + "\n").encode("utf-8")
        with open(self.sb_dir / name, "a+b") as f:
            size = f.seek(0, 2)
            if size and (f.seek(-1, 2), f.read(1))[1] != b"\n":  # a row cut off (crash, editor) stays apart
                line = b"\n" + line
            try:
                f.write(line)
                f.flush()
            except OSError:  # no space left: no half row stays behind
                with contextlib.suppress(OSError):
                    f.truncate(size)
                raise

    def rows(self, name: str, n: int, tail=False) -> list:
        """Lines of .sb/<name> as lists of exactly n fields (missing ones empty; columns of a later release are cut off,
        with tail the last field keeps them); no file means no rows. Junk lines (see ROWFORM) are no rows. A command asks for the
        same log many times, so the rows are kept while the file stands as it was read; they are the caller's to read, not to change."""
        path, key = self.sb_dir / name, (name, n, tail)
        try:
            st = path.stat()
            mark = st.st_mtime_ns, st.st_size, st.st_ino
            if (hit := self.__dict__.setdefault("_rows", {}).get(key)) and hit[0] == mark:
                return list(hit[1])
            lines = path.read_text(encoding="utf-8", errors="replace").split("\n")
        except OSError:
            return []
        out, form = [], ROWFORM.get(name)
        col, need = form or (0, 0)
        for ln in lines:
            if not ln.strip():
                continue
            f = ln.split("\t")
            if form:
                if len(f) < need or "" in f[:need] or not _is_day(f[col]) or (name == "inbox-done.tsv" and not OUTCOME.match(f[2])):
                    continue
            r = ln.split("\t", n - 1) if tail else f[:n]
            out.append(r + [""] * (n - len(r)) if len(r) < n else r)
        self._rows[key] = mark, out
        return list(out)

    def find(self, slug: str, locs=LOCATIONS):
        """Relative path of the note with this slug (notes first), or None; file names compare in NFC."""
        return next(iter(self.find_all(slug, locs)), None)

    def find_all(self, slug: str, locs=LOCATIONS) -> list:
        """Relative paths of all notes with this slug (check calls more than one an error), notes first."""
        end = f"/{nfc(slug)}.md"
        if "/" in slug:  # a path-like name can match across the project folder
            return [rel for loc in locs for rel in self.scan(loc) if nfc(rel).endswith(end)]
        name, out = end[1:], []
        for loc in locs:  # as scan, but only the files of this name are looked at
            base = self.root / loc
            if base.is_dir():
                for d in os.scandir(base):
                    if d.is_dir() and not d.name.startswith("."):
                        for f in os.scandir(d.path):
                            if (f.name == name or nfc(f.name) == name) and not f.name.startswith("."):
                                if f.is_symlink():
                                    try:
                                        f.stat()
                                    except OSError:  # dangling symlink
                                        continue
                                out.append(f"{loc}/{d.name}/{f.name}")
        return out

    def read(self, rel: str) -> Note:
        """The parsed note. A file is parsed once per process while its mtime, size and inode stay and no write_atomic ran
        (every note write of sb goes through it); a file changed in the last two seconds is never kept, as a clock with
        coarse ticks could give a later change the same mtime. A Note is never changed after it is made."""
        if _PARSED.get("gen") != _WRITES[0] or len(_PARSED) > _PARSED_MAX:
            _PARSED.clear()
            _PARSED["gen"] = _WRITES[0]
        path, ck = f"{self.root}/{rel}", (str(self.root), rel)
        try:
            st = os.stat(path)
            key = (st.st_mtime_ns, st.st_size, st.st_ino)
        except OSError:
            key = None
        if key is not None and (hit := _PARSED.get(ck)) and hit[0] == key:
            return hit[1]
        try:  # as read_raw: a lone CR stays, so the hash of a note is the same however it was read
            raw = read_raw(path).replace("\r\n", "\n")
        except SbError as e:
            raise ParseError(f"{rel}:1", f"cannot read file: {e.__cause__}")
        meta, lines, body, bl = parse_frontmatter(raw, rel)
        note = Note(rel, meta, lines, body, bl, raw)
        if key is not None and time.time_ns() - key[0] > _SETTLE_NS:
            _PARSED[ck] = (key, note)
        else:
            _PARSED.pop(ck, None)
        return note

    def bib(self) -> dict:
        """Citation key -> {title, author, year} from the configured BibTeX files."""
        out = {}
        for f in self.cfg["bibtex"]:
            p = self.root / f
            if not p.is_file():
                continue
            text = p.read_text(encoding="utf-8", errors="replace")
            ms = list(re.finditer(r"@(\w+)\s*\{\s*([^,\s]*)", text))
            for i, m in enumerate(ms):
                if m[1].lower() in ("string", "comment", "preamble") or not re.match(r"\s*,", text[m.end():]):
                    continue
                chunk = text[m.end():ms[i + 1].start() if i + 1 < len(ms) else len(text)]
                d = {}
                for fm in re.finditer(r'\b(title|author|year)\s*=\s*', chunk, flags=re.I):
                    val = _bibvalue(chunk, fm.end())
                    if val is not None:
                        d[fm[1].lower()] = " ".join(val.split())
                out[m[2]] = d
        return out


def _bibvalue(t: str, i: int):
    """Value at t[i]: {braced, any depth}, "quoted" or a bare number; None if it is none of these."""
    if t.startswith("{", i):
        depth = 0
        for j in range(i, len(t)):
            depth += (t[j] == "{") - (t[j] == "}")
            if not depth:
                return t[i + 1:j]
        return None
    if t.startswith('"', i):
        j = t.find('"', i + 1)
        return t[i + 1:j] if j > 0 else None
    m = re.match(r"\d+", t[i:])
    return m[0] if m else None


def find_vault(start=None) -> Vault:
    env = os.environ.get("SB_VAULT")
    if env:
        if not (Path(env) / "sb.toml").is_file():
            raise SbError(f"SB_VAULT={env} has no sb.toml")
        return Vault(Path(env))
    here = Path(start or os.getcwd()).resolve()
    for d in (here, *here.parents):
        if (d / "sb.toml").is_file():
            return Vault(d)
    raise SbError("no vault found: set SB_VAULT or run inside a directory below an sb.toml")
