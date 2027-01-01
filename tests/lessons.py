"""The per-repository lesson library: admission, the index, the tripwires and retrieval."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from intake.store import db
from runner import hermes_coding, lessons
from runner.hermes_coding import coding_artifact, validate_profile
from runner.lessons import Library
from runner.sessions import initialize
from tests.mini_swe_agent import PATCH, base_profile


def adopted(**extra):
    entry = dict(
        task="fix the fixture",
        verdict="adopted",
        confidence="high",
        evidence=[dict(run="run-a", attempt=1, outcome="failed", note="missed the fixture"),
                  dict(run="run-a", attempt=2, outcome="passed", note="added it")],
        cue="when the verifier fails on a missing fixture",
        lesson="Add the fixture the check reads before changing the code it exercises.",
        change={"tests/fixture.py": "FIXTURE = 1\n"},
    )
    entry.update(extra)
    return entry


class LibraryTests(unittest.TestCase):
    def library(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        return Library(root / "acme__fixture" / lessons.LESSONS)

    def test_an_entry_carries_its_lesson_evidence_and_change(self):
        library = self.library()
        directory = library.add(adopted())
        body = (directory / lessons.EXPERIENCE).read_text(encoding="utf-8")
        self.assertIn("- **verdict**: `adopted`", body)
        self.assertIn("run-a#1", body)
        self.assertIn("run-a#2", body)
        self.assertEqual((directory / lessons.CHANGE / "tests/fixture.py").read_text(), "FIXTURE = 1\n")
        self.assertTrue(library.exists())
        self.assertIn("when the verifier fails on a missing fixture",
                      library.index.read_text(encoding="utf-8"))

    def test_the_lesson_paragraph_reaches_the_entry(self):
        # The lesson is what a later run reads; nothing checked it survived the write.
        library = self.library()
        directory = library.add(adopted())
        body = (directory / lessons.EXPERIENCE).read_text(encoding="utf-8")
        self.assertIn("Add the fixture the check reads before changing the code it exercises.", body)

    def test_each_evidence_line_carries_its_outcome(self):
        # The passed/failed contrast is the reason an entry exists at all.
        library = self.library()
        directory = library.add(adopted())
        body = (directory / lessons.EXPERIENCE).read_text(encoding="utf-8")
        self.assertIn("- `run-a#1` — failed", body)
        self.assertIn("- `run-a#2` — passed", body)

    def test_a_rejected_verdict_is_a_lesson_too(self):
        library = self.library()
        library.add(adopted(verdict="rejected"))
        self.assertIn("rejected", library.index.read_text(encoding="utf-8"))

    def test_the_verdict_is_an_enum(self):
        with self.assertRaises(ValueError) as caught:
            self.library().add(adopted(verdict="probably fine"))
        self.assertIn("verdict must be one of", str(caught.exception))

    def test_confidence_is_an_enum(self):
        with self.assertRaises(ValueError) as caught:
            self.library().add(adopted(confidence="pretty sure"))
        self.assertIn("confidence must be one of", str(caught.exception))

    def test_an_entry_citing_one_attempt_is_refused(self):
        one = [dict(run="run-a", attempt=1, outcome="passed")]
        with self.assertRaises(ValueError) as caught:
            self.library().add(adopted(evidence=one))
        self.assertIn("behavioural contrast", str(caught.exception))

    def test_evidence_needs_a_pass_and_a_fail(self):
        both_passed = [dict(run="run-a", attempt=1, outcome="passed"),
                       dict(run="run-a", attempt=2, outcome="passed")]
        with self.assertRaises(ValueError) as caught:
            self.library().add(adopted(evidence=both_passed))
        self.assertIn("contrast", str(caught.exception))

    def test_a_malformed_or_repeated_attempt_id_is_refused(self):
        for evidence in ([dict(run="run a", attempt=1, outcome="passed"),
                          dict(run="run-a", attempt=2, outcome="failed")],
                         [dict(run="run-a", attempt=1, outcome="passed"),
                          dict(run="run-a", attempt=1, outcome="failed")]):
            with self.assertRaises(ValueError):
                self.library().add(adopted(evidence=evidence))

    def test_a_topic_is_not_a_cue(self):
        with self.assertRaises(ValueError) as caught:
            self.library().add(adopted(cue="fixtures"))
        self.assertIn("situation", str(caught.exception))

    def test_the_index_is_rebuilt_from_what_is_on_disk(self):
        library = self.library()
        library.add(adopted())
        library.add(adopted(task="second lesson", cue="when a second lesson is added"))
        library.index.write_text("stale", encoding="utf-8")
        library.rebuild_index()
        self.assertIn("fix the fixture", library.index.read_text(encoding="utf-8"))
        shutil.rmtree(library.entry_dir("second lesson"))
        library.rebuild_index()
        self.assertNotIn("second lesson", library.index.read_text(encoding="utf-8"))

    def test_the_index_row_carries_the_entrys_own_fields(self):
        # The index is the one page a run reads first, so it has to say what the entry says.
        # Asserted as a block, not as loose substrings: a decorated or reordered line is a
        # different page even when the words are all still in it.
        library = self.library()
        library.add(adopted())
        text = library.index.read_text(encoding="utf-8")
        block = ("## `entries/fix__the__fixture/` — fix the fixture\n"
                 "- verdict: adopted (confidence: high; attempts: 2)\n"
                 "- when: when the verifier fails on a missing fixture\n"
                 "- read: `entries/fix__the__fixture/EXPERIENCE.md`"
                 " · change: `entries/fix__the__fixture/change/`\n")
        self.assertIn(block, text)

    def test_forget_drops_the_entry_and_its_row(self):
        library = self.library()
        library.add(adopted())
        self.assertTrue(library.forget("fix the fixture"))
        self.assertFalse(library.forget("fix the fixture"))
        self.assertEqual(library.entries(), [])
        self.assertNotIn("fix the fixture", library.index.read_text(encoding="utf-8"))

    def test_the_index_stays_inside_its_byte_cap_and_says_what_it_dropped(self):
        library = self.library()
        for index in range(60):
            library.add(adopted(task=f"lesson {index}", cue="when a lesson is added to fill the index "
                                "and the cue is long enough to matter for the page budget", change={}))
        text = library.index.read_text(encoding="utf-8")
        self.assertLessEqual(len(text.encode("utf-8")), lessons.MAX_INDEX_BYTES)
        self.assertIn("older entries are not listed", text)

    def test_a_grader_verdict_never_enters_an_entry(self):
        for change, marker in (({"notes.md": "verifier_exit: 0\n"}, "verifier_exit"),
                               ({"patch_verified.json": "{}\n"}, "patch_verified")):
            with self.assertRaises(ValueError) as caught:
                self.library().add(adopted(change=change))
            self.assertIn(marker, str(caught.exception))

    def test_the_grader_summary_marker_is_refused_on_its_own(self):
        # The marker the mutation run could drop without any test noticing.
        with self.assertRaises(ValueError) as caught:
            self.library().add(adopted(change={"notes.md": "deterministic_eval_summary: 0.9\n"}))
        self.assertIn("deterministic_eval_summary", str(caught.exception))

    def test_a_low_confidence_lesson_is_admitted_and_recorded(self):
        # Every other admitting test uses "high", so "low" was never exercised.
        library = self.library()
        directory = library.add(adopted(confidence="low"))
        body = (directory / lessons.EXPERIENCE).read_text(encoding="utf-8")
        self.assertIn("`low`", body)

    def test_an_answer_key_path_is_refused(self):
        with self.assertRaises(ValueError) as caught:
            lessons.assert_no_leak_paths({"tests/expected.json": "{}"}, ["expected.json"])
        self.assertIn("answer-key", str(caught.exception))
        lessons.assert_no_leak_paths({"tests/other.json": "{}"}, ["expected.json"])

    def test_an_answer_key_pattern_matches_whatever_separator_it_uses(self):
        # A change carries the paths its author's machine produced, so one file can arrive as
        # either spelling. Normalising one side only left the tripwire blind to the other.
        cases = (
            ({"tests/expected.json": "{}"}, ["tests/expected.json"]),
            ({"tests\\expected.json": "{}"}, ["tests/expected.json"]),
            ({"tests/expected.json": "{}"}, ["tests\\expected.json"]),
            ({"tests\\expected.json": "{}"}, ["tests\\expected.json"]),
            ({"tests\\golden/expected.json": "{}"}, ["tests/golden\\expected.json"]),
        )
        for files, patterns in cases:
            with self.subTest(files=files, patterns=patterns):
                with self.assertRaises(ValueError) as caught:
                    lessons.assert_no_leak_paths(files, patterns)
                self.assertIn("answer-key", str(caught.exception))

    def test_add_enforces_the_answer_key_tripwire(self):
        library = self.library()
        with self.assertRaises(ValueError) as caught:
            library.add(adopted(change={"tests/expected.json": "{}"}), leak_patterns=["expected.json"])
        self.assertIn("answer-key", str(caught.exception))
        self.assertEqual(library.entries(), [])
        library.add(adopted(change={"tests/other.json": "{}"}), leak_patterns=["expected.json"])

    def test_a_missing_or_blank_run_id_is_refused(self):
        for run in (None, "", "  ", 7):
            evidence = [dict(run=run, attempt=1, outcome="failed"),
                        dict(run="run-a", attempt=2, outcome="passed")]
            library = self.library()
            with self.assertRaises(ValueError) as caught:
                library.add(adopted(evidence=evidence))
            self.assertIn("run id", str(caught.exception))
            self.assertEqual(library.entries(), [])

    def test_grader_markers_match_any_case_and_spacing(self):
        for text in ("Verifier_Exit: 0", "pass_ rate=1", "PASS_RATE", "pass _ rate", "Patch_Verified"):
            with self.assertRaises(ValueError):
                self.library().add(adopted(change={"notes.md": text}))
        with self.assertRaises(ValueError):
            self.library().add(adopted(change={"Verifier_Exit.txt": "x"}))

    def test_every_grader_marker_is_refused_on_its_own(self):
        # Each marker by itself: a list that loses one entry is a tripwire with a hole in it.
        markers = ("verifier_exit", "patch_verified", "deterministic_eval_summary",
                   "FLYWHEEL_HARNESS_RESULT", "pass_rate", "passed_count")
        for marker in markers:
            with self.subTest(marker=marker):
                with self.assertRaises(ValueError) as caught:
                    self.library().add(adopted(change={"notes.md": f"{marker}: 1\n"}))
                self.assertIn(marker, str(caught.exception))
        self.assertEqual(sorted(markers), sorted(lessons.GRADER_MARKERS))

    def test_the_index_is_replaced_atomically_and_locked_writes_leave_no_temp(self):
        library = self.library()
        library.add(adopted())
        with unittest.mock.patch("runner.lessons.os.replace", wraps=lessons.os.replace) as replace:
            library.add(adopted(task="second lesson", cue="when a second lesson is added"))
        replace.assert_called_once()
        self.assertEqual(Path(replace.call_args[0][1]), library.index)
        self.assertFalse((library.dir / (lessons.INDEX + ".tmp")).exists())
        self.assertTrue((library.dir.parent / ".lessons.lock").exists())
        self.assertFalse((library.dir / ".lessons.lock").exists())

    def test_index_order_comes_from_the_entries_not_mtime(self):
        library = self.library()
        for name in ("alpha", "beta", "gamma"):
            library.add(adopted(task=name, cue=f"when {name} happens again"))
        def order():
            text = library.index.read_text(encoding="utf-8")
            return sorted(("alpha", "beta", "gamma"), key=lambda n: text.index(f"entries/{n}/"))
        self.assertEqual(order(), ["gamma", "beta", "alpha"])
        for offset, name in enumerate(("gamma", "beta", "alpha")):  # scramble mtimes
            os.utime(library.entry_dir(name) / lessons.EXPERIENCE, (1000 + offset, 1000 + offset))
        library.rebuild_index()
        self.assertEqual(order(), ["gamma", "beta", "alpha"])
        library.add(adopted(task="alpha", cue="when alpha happens again"))  # re-adding makes it newest
        self.assertEqual(order()[0], "alpha")

    def test_index_order_follows_the_sequence_not_the_name(self):
        # Names that sort against their insertion order, so alphabetical order cannot pass for
        # newest-first: alpha goes in first, zulu second, and the index has to say zulu first.
        library = self.library()
        library.add(adopted(task="alpha", cue="when alpha happens again"))
        library.add(adopted(task="zulu", cue="when zulu happens again"))
        self.assertEqual(library._sequence(library.entry_dir("alpha")), 1)
        self.assertEqual(library._sequence(library.entry_dir("zulu")), 2)
        text = library.index.read_text(encoding="utf-8")
        self.assertLess(text.index("entries/zulu/"), text.index("entries/alpha/"))
        library.add(adopted(task="alpha", cue="when alpha happens again"))  # re-adding makes it newest
        self.assertEqual(library._sequence(library.entry_dir("alpha")), 3)
        text = library.index.read_text(encoding="utf-8")
        self.assertLess(text.index("entries/alpha/"), text.index("entries/zulu/"))

    def test_an_entry_without_a_sequence_sorts_as_the_oldest(self):
        # An entry written before the counter existed has no sequence line and must not jump.
        library = self.library()
        library.add(adopted())
        experience = library.entry_dir("fix the fixture") / lessons.EXPERIENCE
        experience.write_text("\n".join(line for line in experience.read_text(encoding="utf-8").splitlines()
                                        if "**sequence**" not in line), encoding="utf-8")
        self.assertEqual(library._sequence(library.entry_dir("fix the fixture")), 0)

    def test_a_path_outside_the_change_is_refused(self):
        for rel in ("../escape.txt", "/etc/passwd"):
            with self.assertRaises(ValueError):
                self.library().add(adopted(change={rel: "x"}))

    def test_the_change_caps_refuse_rather_than_truncate(self):
        too_many = {f"file{index}.py": "x" for index in range(lessons.MAX_CHANGE_FILES + 1)}
        with self.assertRaises(ValueError) as caught:
            self.library().add(adopted(change=too_many))
        self.assertIn("files per entry", str(caught.exception))
        too_big = {"one.py": "x" * (lessons.MAX_CHANGE_BYTES + 1)}
        with self.assertRaises(ValueError) as caught:
            self.library().add(adopted(change=too_big))
        self.assertIn("byte cap", str(caught.exception))

    def test_the_library_refuses_past_its_entry_cap_and_names_the_way_out(self):
        library = self.library()
        for index in range(lessons.MAX_ENTRIES):
            library.add(adopted(task=f"lesson {index}", cue="when a lesson fills the library", change={}))
        with self.assertRaises(ValueError) as caught:
            library.add(adopted(task="one too many", cue="when the library is full", change={}))
        self.assertIn("forget an entry", str(caught.exception))
        library.forget("lesson 0")
        library.add(adopted(task="one too many", cue="when the library is full", change={}))

    def test_retrieval_is_a_directory_and_empty_when_there_is_nothing(self):
        library = self.library()
        self.assertIsNone(library.context_dir())
        library.add(adopted())
        self.assertEqual(library.context_dir(), library.dir)

    def test_the_mount_is_read_only_and_only_there_when_there_are_lessons(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        profile = validate_profile({**base_profile(root), "agent": "hermes", "lessons": True}, root)
        self.assertEqual(lessons.mount(profile), [])
        self.assertEqual(lessons.pointer(profile), "")
        Library(lessons.home(profile)).add(adopted())
        self.assertEqual(lessons.mount(profile),
                         ["--volume", str(lessons.home(profile)) + ":" + lessons.LESSONS_DIR + ":ro"])
        self.assertIn(lessons.LESSONS_DIR, lessons.pointer(profile))

    def test_the_state_directory_carries_the_repositorys_own_name(self):
        # Two repositories must not share one memory directory, and the layout an existing
        # single-repository deployment already has must not move.
        one = lessons.home({"checkout": "/srv/one", "repository": "acme/one"})
        two = lessons.home({"checkout": "/srv/two", "repository": "acme/two"})
        self.assertEqual(one, Path("/srv") / lessons.STATE_ROOT / "acme__one" / lessons.LESSONS)
        self.assertEqual(two.parts[-2], "acme__two")
        self.assertNotEqual(one, two)


class OptInTests(unittest.TestCase):
    def test_the_switch_is_a_validated_boolean_off_by_default(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        self.assertIs(validate_profile(base_profile(root), root)["lessons"], False)
        for bad in ("true", 1, None, [], {}):
            with self.assertRaises(hermes_coding.CodingError):
                validate_profile({**base_profile(root), "lessons": bad}, root)

    def test_off_mounts_and_points_at_nothing_even_when_a_library_exists(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        profile = validate_profile({**base_profile(root), "agent": "hermes"}, root)
        Library(lessons.home(profile)).add(adopted())
        self.assertEqual(lessons.mount(profile), [])
        self.assertEqual(lessons.pointer(profile), "")
        contexts, argvs = RunIntegrationTests().scripted(root, profile)
        self.assertNotIn(lessons.LESSONS_DIR, contexts[0]["instruction"])
        self.assertNotIn(lessons.LESSONS_DIR, " ".join(" ".join(argv) for argv in argvs))


class SelectionTests(unittest.TestCase):
    def test_assign_ids_is_a_stable_permutation_that_names_nothing(self):
        labels = ["hermes", "goose", "pi"]
        first = lessons.assign_ids(labels, seed="issue-12|2")
        self.assertEqual(sorted(first.values()), sorted(labels))
        self.assertEqual(first, lessons.assign_ids(list(reversed(labels)), seed="issue-12|2"))
        self.assertNotEqual(first, lessons.assign_ids(labels, seed="issue-12|3"))
        for anon in first:
            self.assertRegex(anon, r"^[A-Z]+$")
            self.assertNotIn(anon.lower(), [label.lower() for label in labels])

    def test_a_choice_prompt_carries_no_evaluation_vocabulary(self):
        body, ids = lessons.choice_prompt(
            [dict(label="hermes", description="Adds a fixture before changing the code."),
             dict(label="goose", description="Edits the check instead.")], seed="issue-12")
        self.assertEqual(sorted(ids.values()), ["goose", "hermes"])
        self.assertNotIn("hermes", body)
        self.assertNotIn("goose", body)
        for word in ("benchmark", "evaluation", "grader", "rubric", "score"):
            self.assertNotIn(word, body.lower())

    def test_every_evaluation_word_is_refused_on_its_own(self):
        # One word per prompt: a list that loses an entry is a prompt that can carry a scoreboard.
        words = ("benchmark", "evaluation", "evaluator", "grader", "grading", "rubric",
                 "score", "scored", "scoring")
        for word in words:
            with self.subTest(word=word):
                with self.assertRaises(ValueError) as caught:
                    lessons.choice_prompt([dict(label="a", description=f"Wins on the {word}.")], seed="x")
                self.assertIn(word, str(caught.exception))
        self.assertEqual(sorted(words), sorted(lessons.VOCABULARY))

    def test_the_choice_prompt_lists_every_candidate(self):
        # A prompt that lists one candidate is a prompt that compares nothing.
        body, ids = lessons.choice_prompt(
            [dict(label="hermes", description="Adds a fixture before changing the code."),
             dict(label="goose", description="Edits the check instead.")], seed="issue-12")
        self.assertIn("Adds a fixture before changing the code.", body)
        self.assertIn("Edits the check instead.", body)
        for anon in ids:
            self.assertIn(f"Candidate {anon}:", body)

    def test_benchmark_alone_is_refused_in_a_choice_prompt(self):
        # One vocabulary word, and no second one to hide behind: dropping "benchmark" from the
        # list used to leave this prompt accepted, because the only test sentence that carried it
        # also carried "score".
        with self.assertRaises(ValueError) as caught:
            lessons.choice_prompt([dict(label="a", description="Wins the benchmark.")], seed="x")
        self.assertIn("benchmark", str(caught.exception))

    def test_a_hostile_task_name_becomes_one_safe_directory_name(self):
        # slug() is the only thing between a task title and a directory name, and the tests only
        # ever passed it a name that was already safe.
        for task in ("../../etc/passwd", "a/b", "..", "   ", "x" * 300):
            with self.subTest(task=task):
                name = lessons.slug(task)
                self.assertNotIn("/", name)
                self.assertNotIn("..", name)
                self.assertTrue(name)
        self.assertEqual(lessons.slug("../../etc/passwd"), "etc__passwd")
        self.assertEqual(lessons.slug(".."), "task")

    def test_a_description_with_grader_words_is_refused(self):
        with self.assertRaises(ValueError) as caught:
            lessons.choice_prompt([dict(label="a", description="Wins on the benchmark score.")], seed="x")
        self.assertIn("evaluation vocabulary", str(caught.exception))


class RunIntegrationTests(unittest.TestCase):
    """The mount and the pointer reach the agent through the launcher, not by assertion."""

    def test_a_run_is_pointed_at_the_lessons_and_mounts_them_read_only(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        profile = validate_profile({**base_profile(root), "agent": "hermes", "lessons": True}, root)
        Library(lessons.home(profile)).add(adopted())
        contexts, argvs = self.scripted(root, profile)
        self.assertIn(lessons.LESSONS_DIR, contexts[0]["instruction"])
        self.assertNotIn(lessons.LESSONS_DIR, contexts[0]["brief"])
        started = " ".join(" ".join(argv) for argv in argvs)
        self.assertIn(str(lessons.home(profile)) + ":" + lessons.LESSONS_DIR + ":ro", started)

    def test_a_repository_without_lessons_is_told_nothing(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        profile = validate_profile({**base_profile(root), "agent": "hermes", "lessons": True}, root)
        contexts, argvs = self.scripted(root, profile)
        self.assertNotIn(lessons.LESSONS_DIR, contexts[0]["instruction"])
        self.assertNotIn(lessons.LESSONS_DIR, " ".join(" ".join(argv) for argv in argvs))

    def scripted(self, root, profile):
        contexts, argvs = root / "contexts.jsonl", root / "argv.jsonl"
        engine = root / "engine"
        engine.write_text("#!" + sys.executable + f"""
import json, sys
from pathlib import Path
a = sys.argv[1:]
if a[0] != 'run': sys.exit(0)
Path({str(argvs)!r}).open('a').write(json.dumps(a)+"\\n")
stage = a[a.index('--name')+1].rsplit('-',1)[1]
if stage == 'agent':
    Path({str(contexts)!r}).open('a').write(json.dumps(json.load(sys.stdin))+"\\n")
    Path({str(root/'workspace.patch')!r}).write_text({PATCH!r}, encoding='utf-8')
    print('FLYWHEEL_HARNESS_RESULT ' + json.dumps(dict(exit_code=0, timed_out=False, error='', wall_seconds=1,
        meter=dict(requests=0, errors=0, prompt_tokens=0, completion_tokens=0, cached_tokens=0, model_seconds=0))))
if stage in ('diff','measure'): sys.stdout.buffer.write(Path({str(root/'workspace.patch')!r}).read_bytes())
if stage == 'verify': Path({str(root/'verified')!r}).touch()
if stage == 'rubric': print({RUBRIC!r})
""")
        engine.chmod(0o755)
        job = dict(run_id="run", attempt=1, lease_id="claim", instruction="Do the thing", brief="b",
                   feedback="", previous=None)
        coding_artifact(dict(profile, container_engine=str(engine)), job, None)
        return ([json.loads(line) for line in contexts.read_text().splitlines()],
                [json.loads(line) for line in argvs.read_text().splitlines()])


FAILING = "diff --git a/value b/value\n--- a/value\n+++ b/value\n@@ -1 +1 @@\n-before\n+after\n"
PASSING = FAILING + ("diff --git a/tests/fixture.py b/tests/fixture.py\n--- /dev/null\n"
                     "+++ b/tests/fixture.py\n@@ -0,0 +1 @@\n+FIXTURE = 1\n")


def rubric(passed):
    items = [dict(id="scope", passed=True, reason="all paths in scope"),
             dict(id="citations", passed=True, reason="no citations needed"),
             dict(id="size", passed=passed, reason="under the limit" if passed else "over the limit")]
    return json.dumps(dict(items=items, passed=passed))


class FakeSession:
    """The parts of WorkerSession the coding path uses, with a real attempt table behind them."""

    def __init__(self, path, rid, attempt):
        self.path, self.rid, self.attempt = path, rid, attempt

    def check(self):
        pass

    def turn(self):
        return [], 0

    def freeze(self, through):
        return True

    def save(self, candidate, body):
        with db(self.path) as c:
            c.execute("INSERT OR REPLACE INTO coding_attempts(run,attempt,lease,phase,candidate,body_hash) "
                      "VALUES(?,?,?,?,?,?)",
                      (self.rid, self.attempt, "claim", "finished", json.dumps(candidate),
                       hashlib.sha256(body.encode()).hexdigest()))
        return "evidence"


class DefaultOffProducerTests(unittest.TestCase):
    """Without the switch a fail-then-pass leaves no directory, no mount and no pointer."""

    def test_nothing_is_captured_mounted_or_pointed_at(self):
        case = ProducerTests("test_a_failed_attempt_then_a_passing_one_becomes_a_lesson")
        case.setUp()
        self.addCleanup(shutil.rmtree, case.root, True)
        case.profile = validate_profile({**base_profile(case.root), "agent": "hermes"}, case.root)
        case.attempt(1, FAILING, rubric_passed=False)
        case.attempt(2, PASSING, rubric_passed=True)
        self.assertFalse(lessons.home(case.profile).exists())
        self.assertFalse(lessons.home(case.profile).parent.exists())
        self.assertEqual(lessons.mount(case.profile), [])
        self.assertEqual(lessons.pointer(case.profile), "")


class ProducerTests(unittest.TestCase):
    """The pipeline's own fail-then-pass is the only thing that admits a lesson."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.profile = validate_profile({**base_profile(self.root), "agent": "hermes", "lessons": True}, self.root)
        self.hub = self.root / "hub.sqlite"
        initialize(self.hub)

    def attempt(self, number, patch, rubric_passed):
        engine = self.root / f"engine{number}"
        engine.write_text("#!" + sys.executable + f"""
import json, sys
from pathlib import Path
a = sys.argv[1:]
if a[0] != 'run': sys.exit(0)
stage = a[a.index('--name')+1].rsplit('-',1)[1]
if stage == 'agent':
    sys.stdin.read()
    Path({str(self.root/'patch')!r}).write_text({patch!r}, encoding='utf-8')
    print('FLYWHEEL_HARNESS_RESULT ' + json.dumps(dict(exit_code=0, timed_out=False, error='', wall_seconds=1,
        meter=dict(requests=0, errors=0, prompt_tokens=0, completion_tokens=0, cached_tokens=0, model_seconds=0))))
if stage in ('diff','measure'): sys.stdout.buffer.write(Path({str(self.root/'patch')!r}).read_bytes())
if stage == 'rubric':
    print({rubric(rubric_passed)!r})
    sys.exit(0 if {rubric_passed!r} else 1)
""")
        engine.chmod(0o755)
        job = dict(run_id="run-1", attempt=number, lease_id="claim", instruction="Do the thing",
                   brief="b", feedback="", previous=None)
        return coding_artifact(dict(self.profile, container_engine=str(engine)), job,
                               FakeSession(self.hub, "run-1", number))

    def test_a_failed_attempt_then_a_passing_one_becomes_a_lesson(self):
        self.attempt(1, FAILING, rubric_passed=False)
        self.assertFalse(lessons.home(self.profile).exists())  # nothing to contrast yet
        self.attempt(2, PASSING, rubric_passed=True)
        library = Library(lessons.home(self.profile))
        entry = library.entry_dir("run run-1")
        body = (entry / lessons.EXPERIENCE).read_text(encoding="utf-8")
        self.assertIn("run-1#1", body)
        self.assertIn("run-1#2", body)
        self.assertIn("failed at the rubric", body)
        self.assertIn("tests/fixture.py", body)  # the difference between the two attempts
        self.assertEqual((entry / lessons.CHANGE / "change.diff").read_text(encoding="utf-8"), PASSING)
        self.assertIn("when a first attempt fails at the rubric on this repository",
                      library.index.read_text(encoding="utf-8"))
        self.assertTrue(lessons.mount(self.profile))
        self.assertIn(lessons.LESSONS_DIR, lessons.pointer(self.profile))

    def test_a_passing_attempt_with_nothing_before_it_records_nothing(self):
        self.attempt(1, PASSING, rubric_passed=True)
        self.assertFalse(lessons.home(self.profile).exists())

    def test_a_refused_lesson_never_fails_the_run(self):
        self.attempt(1, FAILING, rubric_passed=False)
        with unittest.mock.patch.object(lessons.Library, "add", side_effect=ValueError("refused")):
            artifact = self.attempt(2, PASSING, rubric_passed=True)
        self.assertTrue(artifact["tests_passed"])
        self.assertFalse(lessons.home(self.profile).exists())

    def test_the_failure_class_comes_from_the_recorded_scores(self):
        failed_tests = dict(passed=False, scores=dict(tests=dict(passed=False)))
        failed_rubric = dict(passed=False, scores=dict(tests=dict(passed=True)))
        self.assertEqual(hermes_coding._failed_at(failed_tests), "the independent check")
        self.assertEqual(hermes_coding._failed_at(failed_rubric), "the rubric")
        self.assertIsNone(hermes_coding._failed_at(dict(passed=True)))
        self.assertIsNone(hermes_coding._failed_at(None))

    def test_the_patch_headers_are_read_not_guessed(self):
        self.assertEqual(hermes_coding._touched(PASSING), {"value", "tests/fixture.py"})
        self.assertEqual(hermes_coding._touched(""), set())



RUBRIC = json.dumps({"items": [{"id": "scope", "passed": True, "reason": "all paths in scope"}]})


if __name__ == "__main__":
    unittest.main()
