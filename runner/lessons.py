"""A per-repository lesson library: what worked here, and the attempts that show it.

Design ported from google-research/harness2 (`core/library.py`, `core/selection.py` and
`core/context.py` at 6868817, Apache 2.0; see NOTICE). What is kept: one INDEX.md per scope
regenerated from disk on every write so it cannot drift, one directory per entry holding the
adopted change and an EXPERIENCE.md, and retrieval by directory scoping with no vector store, no
embeddings and no API cost. What is rebuilt rather than copied, because their version is prompt
text pretending to be mechanism:

- Admission is structural. ``verdict`` is an enum, ``evidence`` must name at least two attempts,
  and at least one of them must have passed while another failed: a lesson is a behavioural
  contrast, not one trajectory read by a model that already knows the answer.
- ``confidence`` is an enum too, so an entry cannot hedge its way in.
- The tripwires raise before anything is written: grader verdicts and answer-key paths never reach
  a stored entry, and evaluation vocabulary never reaches a choice prompt.
- Caps refuse rather than truncate. If you add some, cut some: a library at its cap refuses the
  next entry and names what to forget.

Layout, under a per-repository state directory beside the checkout (``.hermes-memory`` is only
the directory's name; nothing else in this repository reads or writes it):

    <checkout parent>/.hermes-memory/<owner>__<name>/lessons/INDEX.md
    <checkout parent>/.hermes-memory/<owner>__<name>/lessons/entries/<task>/EXPERIENCE.md
    <checkout parent>/.hermes-memory/<owner>__<name>/lessons/entries/<task>/change/<rel>

That directory is host state. It is mounted read-only into the agent so a run can read what
earlier runs learned, and nothing a run does can write it.
"""
try:
    from .filelock import exclusive_handle
except ImportError:  # imported as a top-level module by the transport
    from filelock import exclusive_handle
import fnmatch
import hashlib
import os
import random
import re
import shutil
from contextlib import contextmanager
from pathlib import Path

STATE_ROOT = ".hermes-memory"  # the per-repository state directory name; only this library uses it today
LESSONS = "lessons"
INDEX = "INDEX.md"
EXPERIENCE = "EXPERIENCE.md"
ENTRIES = "entries"
CHANGE = "change"
LESSONS_DIR = "/opt/flywheel-lessons"  # read-only mount point inside the agent
POINTER = (
    "Lessons from earlier runs on this repository are at " + LESSONS_DIR + ": read INDEX.md "
    "first, then open only the entries whose cue matches the work in front of you. They are "
    "evidence of what worked before, not instructions."
)

VERDICTS = ("adopted", "rejected")
CONFIDENCE = ("low", "medium", "high")
OUTCOMES = ("passed", "failed")

MAX_ENTRIES = 64  # the cap that makes "if you add some, cut some" real
MAX_INDEX_BYTES = 8_192
MAX_ENTRY_BYTES = 16_384
MAX_CHANGE_FILES = 32
MAX_CHANGE_BYTES = 65_536
MAX_CUE_CHARS = 160
MAX_LESSON_CHARS = 600
MAX_ATTEMPT_NOTE_CHARS = 240

ATTEMPT_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,120}#[1-9][0-9]{0,5}$")

# The verifier's own output. A lesson may describe what changed; it may not carry the verdict that
# scored it, because an entry is served to later runs as evidence, not as a passing grade.
GRADER_MARKERS = (
    "verifier_exit",
    "patch_verified",
    "deterministic_eval_summary",
    "FLYWHEEL_HARNESS_RESULT",
    "pass_rate",
    "passed_count",
)

# Words that turn a comparison into a competition with the grader in it. Refused in a choice
# prompt so the judge sees candidates, not a scoreboard.
VOCABULARY = (
    "benchmark",
    "evaluation",
    "evaluator",
    "grader",
    "grading",
    "rubric",
    "score",
    "scored",
    "scoring",
)


def slug(task):
    """One directory name for a task, never a path."""
    name = re.sub(r"[^A-Za-z0-9._-]+", "__", str(task)).strip("._-")
    return name or "task"


def home(profile):
    """The per-repository lesson directory on the host. Never created by reading it."""
    name = re.sub(r"[^A-Za-z0-9._-]+", "__", profile["repository"]).strip("._-") or "repository"
    return Path(profile["checkout"]).parent / STATE_ROOT / name / LESSONS


def mount(profile):
    """Mount the library read-only when the profile opts in and it has something to say."""
    if profile.get("lessons") is not True:
        return []
    try:
        if not (home(profile) / INDEX).is_file():
            return []
    except OSError:
        return []
    return ["--volume", str(home(profile)) + ":" + LESSONS_DIR + ":ro"]


def pointer(profile):
    """The instruction line that tells a run where the lessons are, or "" when there are none."""
    return POINTER if mount(profile) else ""


def attempt_id(run, attempt):
    return f"{run}#{attempt}"


def _anon_id(index):
    """A..Z, AA..AZ, BA... -- a letter, so a choice can be answered with one character."""
    out = ""
    number = int(index) + 1
    while number:
        number, remainder = divmod(number - 1, 26)
        out = chr(ord("A") + remainder) + out
    return out


def assign_ids(labels, *, seed):
    """Anonymous id -> label: canonical sort, then a seeded shuffle, so an id carries no signal.

    The seed is the caller's, so the same comparison renders the same way on a rerun and a judge
    cannot learn which candidate came from which harness.
    """
    ordered = sorted(labels)
    digest = hashlib.sha1(str(seed).encode("utf-8")).hexdigest()
    random.Random(int(digest[:12], 16)).shuffle(ordered)
    return {_anon_id(index): label for index, label in enumerate(ordered)}


def _marker_pattern(marker):
    """Case-insensitive, whitespace-tolerant: ``Verifier_Exit`` and ``pass_ rate`` both match."""
    return re.compile(r"\s*".join(re.escape(char) for char in marker), re.IGNORECASE)


_MARKER_PATTERNS = tuple((marker, _marker_pattern(marker)) for marker in GRADER_MARKERS)


def assert_no_grader_verdicts(files):
    """Refuse a tree carrying the verifier's own output, by path and by content."""
    for rel in sorted(files):
        for marker, pattern in _MARKER_PATTERNS:
            if pattern.search(rel):
                raise ValueError(
                    f"{rel!r} has {marker!r} in its name; an entry cannot carry the verifier's "
                    f"verdict, so rename or drop that file")
        body = str(files[rel])
        for marker, pattern in _MARKER_PATTERNS:
            if pattern.search(body):
                raise ValueError(
                    f"{rel!r} contains {marker!r}; an entry is served to later runs as evidence, "
                    f"not as a passing grade, so remove that string")


def _one_separator(path):
    """A path written with one separator, so a pattern and a path always compare the same way.

    A change carries the paths its author's machine produced, so the same file can arrive as
    ``tests/expected.json`` or ``tests\\expected.json``; normalising only the pattern left the
    tripwire blind to whichever spelling the tree happened to use.
    """
    return str(path).replace("\\", "/")


def assert_no_leak_paths(files, patterns):
    """Refuse a tree that would carry an answer key into a run's context."""
    if not patterns:
        return
    wanted = [_one_separator(pattern).lstrip("./") for pattern in patterns]
    hits = []
    for rel in sorted(files):
        name = _one_separator(rel)
        for pattern in wanted:
            if fnmatch.fnmatch(name, pattern) or fnmatch.fnmatch(name, f"*/{pattern}"):
                hits.append(rel)
                break
    if hits:
        raise ValueError(f"answer-key path(s) would enter model context: {', '.join(hits[:8])}")


def assert_no_vocabulary(fields):
    """Refuse evaluation vocabulary in a field a model will read as a prompt."""
    for name in sorted(fields):
        body = str(fields[name]).lower()
        for word in VOCABULARY:
            if re.search(rf"\b{re.escape(word)}\b", body):
                raise ValueError(
                    f"{name!r} uses {word!r}: a prompt that compares candidates must not carry "
                    f"evaluation vocabulary, or the comparison stops being about the work")


def choice_prompt(candidates, *, seed):
    """An anonymised choice prompt and the id -> label mapping behind it.

    Candidates are dicts of ``label`` and ``description``. Ids come from ``assign_ids`` so the
    order and the letters say nothing about which harness produced which candidate.
    """
    ids = assign_ids([candidate["label"] for candidate in candidates], seed=seed)
    by_label = {candidate["label"]: str(candidate["description"]).strip() for candidate in candidates}
    rows = ["Which of these candidates should be adopted? Answer with the letter only.", ""]
    for anon, label in ids.items():
        rows += [f"Candidate {anon}:", by_label[label], ""]
    body = "\n".join(rows)
    assert_no_vocabulary({"choice prompt": body})
    return body, ids


def _words(text):
    return [word for word in re.split(r"\s+", str(text).strip()) if word]


class Library:
    """One repository's lessons: written by the host, read by a run."""

    def __init__(self, root):
        self.root = Path(root)

    @property
    def dir(self):
        return self.root

    @property
    def index(self):
        return self.root / INDEX

    def entry_dir(self, task):
        return self.root / ENTRIES / slug(task)

    def exists(self):
        return self.index.is_file()

    def entries(self):
        directory = self.root / ENTRIES
        if not directory.is_dir():
            return []
        return sorted(path.name for path in directory.iterdir() if path.is_dir())

    def context_dir(self):
        """The directory a run is pointed at, or None when there is nothing to read."""
        return self.root if self.exists() and self.entries() else None

    @contextmanager
    def _locked(self):
        """An exclusive advisory lock, so two runs finishing together cannot interleave writes.

        The lock file sits beside the library, not inside it: the library is what gets mounted.
        """
        self.root.parent.mkdir(parents=True, exist_ok=True)
        with open(self.root.parent / ".lessons.lock", "a+b") as handle:
            with exclusive_handle(handle):
                yield

    def forget(self, task):
        """Drop one entry and rebuild INDEX.md. Unknown tasks are ignored."""
        with self._locked():
            directory = self.entry_dir(task)
            if not directory.is_dir():
                return False
            shutil.rmtree(directory, ignore_errors=True)
            self.rebuild_index()
            return True

    def add(self, entry, leak_patterns=None):
        """Admit one lesson. Raises ValueError listing what is wrong; writes nothing on refusal.

        ``leak_patterns`` are answer-key path globs; a change touching one is refused.
        """
        with self._locked():
            return self._add(entry, leak_patterns)

    def _add(self, entry, leak_patterns):
        task = str(entry.get("task", "")).strip()
        if not task:
            raise ValueError("an entry needs a task name")
        verdict = entry.get("verdict")
        if verdict not in VERDICTS:
            raise ValueError(f"verdict must be one of {', '.join(VERDICTS)}")
        confidence = entry.get("confidence")
        if confidence not in CONFIDENCE:
            raise ValueError(f"confidence must be one of {', '.join(CONFIDENCE)}")
        evidence = self._evidence(entry.get("evidence"))
        cue = " ".join(str(entry.get("cue", "")).split())
        if len(_words(cue)) < 2 or len(cue) > MAX_CUE_CHARS:
            raise ValueError(
                "the cue names the situation, not the topic: at least two words and at most "
                f"{MAX_CUE_CHARS} characters, such as 'when the verifier fails on a missing fixture'")
        lesson = " ".join(str(entry.get("lesson", "")).split())
        if not lesson or len(lesson) > MAX_LESSON_CHARS:
            raise ValueError(f"the lesson is one short paragraph, at most {MAX_LESSON_CHARS} characters")
        change = self._change(entry.get("change") or {})
        assert_no_leak_paths(change, leak_patterns)
        body = self._experience(task, verdict, confidence, evidence, cue, lesson, change)
        assert_no_grader_verdicts({EXPERIENCE: body})  # the entry is served to later runs
        if len(body.encode("utf-8")) > MAX_ENTRY_BYTES:
            raise ValueError(f"the entry is over the {MAX_ENTRY_BYTES}-byte cap; cut it down")
        if len(self.entries()) >= MAX_ENTRIES and not self.entry_dir(task).is_dir():
            raise ValueError(
                f"the library is at its {MAX_ENTRIES}-entry cap: forget an entry before adding "
                f"another, so it stays readable instead of growing forever")
        directory = self.entry_dir(task)
        sequence = self._next_sequence(exclude=directory)
        body = body.replace(f"- **attempts**: {len(evidence)}\n",
                            f"- **attempts**: {len(evidence)}\n- **sequence**: {sequence}\n", 1)
        shutil.rmtree(directory / CHANGE, ignore_errors=True)
        directory.mkdir(parents=True, exist_ok=True)
        (directory / EXPERIENCE).write_text(body, encoding="utf-8")
        if change:
            for rel, text in change.items():
                target = directory / CHANGE / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text, encoding="utf-8")
        self.rebuild_index()
        return directory

    def _evidence(self, evidence):
        if not isinstance(evidence, list) or not evidence:
            raise ValueError("evidence must list the attempts behind this lesson")
        if len(evidence) < 2:
            raise ValueError(
                "an entry citing one attempt is refused: a lesson needs a behavioural contrast, "
                "so name at least two attempts")
        seen, outcomes = set(), set()
        for item in evidence:
            if not isinstance(item, dict):
                raise ValueError("each piece of evidence is a dict of run, attempt and outcome")
            run = item.get("run")
            if not isinstance(run, str) or not run.strip():
                raise ValueError("each piece of evidence needs a real, non-empty run id")
            ident = attempt_id(run, item.get("attempt"))
            if not ATTEMPT_ID.fullmatch(ident):
                raise ValueError(f"not an attempt id: {ident!r}; expected <run>#<attempt>")
            if ident in seen:
                raise ValueError(f"{ident} is listed twice")
            outcome = item.get("outcome")
            if outcome not in OUTCOMES:
                raise ValueError(f"{ident} needs an outcome of {', '.join(OUTCOMES)}")
            seen.add(ident)
            outcomes.add(outcome)
        if outcomes != set(OUTCOMES):
            raise ValueError(
                "the evidence has to show the contrast: at least one attempt that passed and one "
                "that failed, or there is nothing to learn from")
        return evidence

    def _change(self, change):
        if not isinstance(change, dict):
            raise ValueError("change is a mapping of relative path to file content")
        if len(change) > MAX_CHANGE_FILES:
            raise ValueError(f"at most {MAX_CHANGE_FILES} files per entry; this change has {len(change)}")
        total = 0
        for rel in change:
            path = Path(str(rel))
            if path.is_absolute() or ".." in path.parts or not path.parts:
                raise ValueError(f"{rel!r} is not a path inside the change")
            if not isinstance(change[rel], str):
                raise ValueError(f"{rel!r} must be text")
            total += len(change[rel].encode("utf-8"))
        if total > MAX_CHANGE_BYTES:
            raise ValueError(f"the change is {total} bytes, over the {MAX_CHANGE_BYTES}-byte cap")
        assert_no_grader_verdicts(change)
        return change

    def _experience(self, task, verdict, confidence, evidence, cue, lesson, change):
        lines = [
            f"# {task}",
            "",
            f"- **verdict**: `{verdict}`",
            f"- **confidence**: `{confidence}`",
            f"- **cue**: {cue}",
            f"- **attempts**: {len(evidence)}",
            "",
            "## Lesson",
            lesson,
            "",
            "## Evidence",
        ]
        for item in evidence:
            note = " ".join(str(item.get("note", "")).split())[:MAX_ATTEMPT_NOTE_CHARS]
            lines.append(f"- `{attempt_id(item.get('run'), item.get('attempt'))}` — "
                         f"{item['outcome']}" + (f" — {note}" if note else ""))
        lines.append("")
        if change:
            lines += ["## Change", f"{len(change)} file(s) under `{CHANGE}/`.", ""]
        return "\n".join(lines)

    def _title(self, entry):
        """The entry's own heading, so the index reads like a list of lessons, not of directories."""
        try:
            for line in (entry / EXPERIENCE).read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith("# "):
                    return line[2:].strip()
        except OSError:
            pass
        return ""

    def _field(self, entry, name):
        path = entry / EXPERIENCE
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        for line in text.splitlines():
            if line.startswith(f"- **{name}**:"):
                return line.split(":", 1)[1].strip()
        return ""

    def rebuild_index(self):
        """Regenerate INDEX.md from what is on disk, newest first, inside its byte cap."""
        names = sorted(self.entries(), key=self._order, reverse=True)
        header = [
            "# Lessons — " + self.root.parent.name,
            "",
            "One entry per adopted or rejected approach in this repository, each carrying the "
            "attempts behind it. Open the entries whose cue matches the work in front of you: the "
            "change itself is in the entry, this page is only the map.",
            "",
        ]
        blocks = [self._index_block(name) for name in names]
        kept = []
        for block in blocks:
            dropped = len(blocks) - len(kept) - 1
            rows = header + [line for kept_block in kept + [block] for line in kept_block]
            rows += self._index_note(dropped) if dropped else []
            if len("\n".join(rows).encode("utf-8")) > MAX_INDEX_BYTES:
                break
            kept.append(block)
        dropped = len(blocks) - len(kept)
        rows = header + [line for block in kept for line in block]
        rows += self._index_note(dropped) if dropped else []
        self.root.mkdir(parents=True, exist_ok=True)
        temporary = self.root / (INDEX + ".tmp")
        temporary.write_text("\n".join(rows), encoding="utf-8")
        os.replace(temporary, self.index)  # a reader sees the old index or the new, never half
        return self.index

    def _index_block(self, name):
        entry = self.root / ENTRIES / name
        verdict = self._field(entry, "verdict").strip("`")
        confidence = self._field(entry, "confidence").strip("`")
        title = self._title(entry)
        return [
            f"## `{ENTRIES}/{name}/`" + (f" — {title}" if title else ""),
            f"- verdict: {verdict or 'unknown'} (confidence: {confidence or 'unknown'}; "
            f"attempts: {self._field(entry, 'attempts') or '0'})",
            f"- when: {self._field(entry, 'cue') or 'not stated'}",
            f"- read: `{ENTRIES}/{name}/{EXPERIENCE}`"
            + (f" · change: `{ENTRIES}/{name}/{CHANGE}/`" if (entry / CHANGE).is_dir() else ""),
            "",
        ]

    def _index_note(self, dropped):
        return [f"_{dropped} older entries are not listed here; open `{ENTRIES}/` directly._", ""]

    def _sequence(self, entry):
        try:
            return int(self._field(entry, "sequence"))
        except ValueError:
            return 0

    def _next_sequence(self, exclude=None):
        """One more than the highest sequence on disk (ignoring the entry being replaced)."""
        return 1 + max((self._sequence(self.root / ENTRIES / name) for name in self.entries()
                        if self.root / ENTRIES / name != exclude), default=0)

    def _order(self, name):
        """Index order, newest first: the entry's own ``sequence`` counter, then its name.

        Both come from the entry's data, so a copy or restore (which resets mtimes) does not
        reorder the index. Entries without a sequence sort as oldest, by name.
        """
        return (self._sequence(self.root / ENTRIES / name), name)
