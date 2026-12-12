"""The per-repository lesson library: admission, the index, the tripwires and retrieval."""
import json
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from runner import hermes_coding, lessons
from runner.hermes_coding import coding_artifact, validate_profile
from runner.lessons import Library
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

    def test_an_answer_key_path_is_refused(self):
        with self.assertRaises(ValueError) as caught:
            lessons.assert_no_leak_paths({"tests/expected.json": "{}"}, ["expected.json"])
        self.assertIn("answer-key", str(caught.exception))
        lessons.assert_no_leak_paths({"tests/other.json": "{}"}, ["expected.json"])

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
        profile = validate_profile({**base_profile(root), "agent": "hermes"}, root)
        self.assertEqual(lessons.mount(profile), [])
        self.assertEqual(lessons.pointer(profile), "")
        Library(lessons.home(profile)).add(adopted())
        self.assertEqual(lessons.mount(profile),
                         ["--volume", str(lessons.home(profile)) + ":" + lessons.LESSONS_DIR + ":ro"])
        self.assertIn(lessons.LESSONS_DIR, lessons.pointer(profile))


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

    def test_a_description_with_grader_words_is_refused(self):
        with self.assertRaises(ValueError) as caught:
            lessons.choice_prompt([dict(label="a", description="Wins on the benchmark score.")], seed="x")
        self.assertIn("evaluation vocabulary", str(caught.exception))


class RunIntegrationTests(unittest.TestCase):
    """The mount and the pointer reach the agent through the launcher, not by assertion."""

    def test_a_run_is_pointed_at_the_lessons_and_mounts_them_read_only(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        profile = validate_profile({**base_profile(root), "agent": "hermes"}, root)
        Library(lessons.home(profile)).add(adopted())
        contexts, argvs = self.scripted(root, profile)
        self.assertIn(lessons.LESSONS_DIR, contexts[0]["instruction"])
        self.assertNotIn(lessons.LESSONS_DIR, contexts[0]["brief"])
        started = " ".join(" ".join(argv) for argv in argvs)
        self.assertIn(str(lessons.home(profile)) + ":" + lessons.LESSONS_DIR + ":ro", started)

    def test_a_repository_without_lessons_is_told_nothing(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        profile = validate_profile({**base_profile(root), "agent": "hermes"}, root)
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


RUBRIC = json.dumps({"items": [{"id": "scope", "passed": True, "reason": "all paths in scope"}]})


if __name__ == "__main__":
    unittest.main()
