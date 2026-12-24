"""SQLite log contract checks; run with python3 tests/evolve_log.py."""

import builtins
from contextlib import closing
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from evolve import log
from evolve.spec import Evaluator, Gate, Spec


DIGEST = "d" * 64
BLOCK_BEFORE = "return 'old'\n"
BLOCK_AFTER = "return 'café'\n"
PATCH = f"-{BLOCK_BEFORE}+{BLOCK_AFTER}"
SPEC = Spec(
    "owner/name", "a" * 40, "candidate.py",
    Evaluator("registry.example/evaluator@sha256:" + "b" * 64,
              ["score"], "utf8_bytes", 10, 3),
    Gate(["check"], True), "maximize", {"candidates": 5},
)


class LogTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "evolve-log-test.sqlite"

    def open(self, **kwargs):
        job = log.open_job(self.path, SPEC, evaluator_digest=DIGEST, **kwargs)
        self.addCleanup(job.close)
        return job

    def test_candidate_rows_and_durable_readback(self):
        job = self.open(job_id="search", now=1.0)
        scores = (3.5, 1.0, 2.5)
        cases = ({"id": "heavy", "found": 2, "tokens": 34},
                 {"id": "light", "found": 7, "tokens": 12})

        with self.assertRaises(TypeError):
            job.candidate(None, status="error", block_before="", block_after="", patch="")
        self.assertIsNone(job.best())
        self.assertEqual(job.candidate(
            parent=None, status="rejected", block_before="", block_after="", patch="", score=0,
        ), 1)
        self.assertEqual(job.candidate(
            parent=1, status="gate_failed", block_before="", block_after="", patch="", score=99,
        ), 2)
        self.assertIsNone(job.best())
        self.assertEqual(job.candidate(
            parent=1, status="error", block_before="", block_after="", patch="", score=None,
        ), 3)
        self.assertEqual(job.candidate(
            parent=1, status="out_of_scope", block_before="", block_after="", patch="",
        ), 4)
        self.assertEqual(job.candidate(
            parent=1, status="accepted", block_before=BLOCK_BEFORE, block_after=BLOCK_AFTER,
            patch=PATCH, score=2.5, scores=scores, cases=cases, model_calls=1,
            prompt_tokens=20, completion_tokens=10, wall_seconds=1.25, note="kept",
        ), 5)

        rows = job.rows()
        self.assertEqual([row["ordinal"] for row in rows], [1, 2, 3, 4, 5])
        self.assertEqual([row["score"] for row in rows], [0, 99, None, None, 2.5])
        self.assertEqual(job.best(), rows[4])
        winner = rows[4]
        self.assertEqual(winner["job"], job.id)
        self.assertEqual(winner["parent"], 1)
        self.assertEqual(winner["block_before"], BLOCK_BEFORE)
        self.assertEqual(winner["block_after"], BLOCK_AFTER)
        self.assertEqual(winner["block_hash"], hashlib.sha256(winner["block_after"].encode()).hexdigest())
        self.assertEqual(winner["patch_hash"], hashlib.sha256(PATCH.encode()).hexdigest())
        self.assertEqual(json.loads(winner["scores_json"]), list(scores))
        self.assertEqual(json.loads(winner["cases_json"]), list(cases))
        self.assertEqual(
            [winner[key] for key in ("model_calls", "prompt_tokens", "completion_tokens", "wall_seconds", "note")],
            [1, 20, 10, 1.25, "kept"],
        )

        # The second connection must see the committed rows before the writer closes.
        def persisted_rows():
            with closing(sqlite3.connect(self.path)) as db:
                self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "wal")
                db.row_factory = sqlite3.Row
                return [dict(row) for row in db.execute(
                    "SELECT * FROM evolve_candidates WHERE job = ? ORDER BY ordinal", (job.id,),
                )]

        self.assertEqual(persisted_rows(), rows)
        self.assertIsNone(log.read_jobs(self.path)[0]["finished_at"])
        job.finish("budget")
        jobs = log.read_jobs(self.path)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0], {
            "id": "search", "created_at": 1.0, "finished_at": jobs[0]["finished_at"],
            "stop_reason": "budget", "repository": SPEC.repository, "base_revision": SPEC.base_revision,
            "program": SPEC.program, "unit": SPEC.evaluator.unit, "evaluator_digest": DIGEST,
            "spec_json": json.dumps(SPEC.as_dict()), "budget_json": json.dumps(SPEC.budget),
        })
        self.assertGreaterEqual(jobs[0]["finished_at"], winner["created_at"])
        job.close()
        self.assertEqual(log.read_jobs(self.path), jobs)
        self.assertEqual(persisted_rows(), rows)

    def test_refusals_do_not_consume_ordinals_or_change_finished_job(self):
        job = self.open()
        args = dict(parent=None, block_before="", block_after="", patch="")
        for status in ("accepted", "rejected", "gate_failed"):
            with self.subTest(status=status), self.assertRaisesRegex(log.LogError, "score"):
                job.candidate(status=status, **args)
        for status in ("out_of_scope", "error"):
            with self.subTest(status=status), self.assertRaisesRegex(log.LogError, "null score"):
                job.candidate(status=status, score=0, **args)
        with self.assertRaisesRegex(log.LogError, "status"):
            job.candidate(status="unknown", **args)
        with self.assertRaisesRegex(log.LogError, "finite score"):
            job.candidate(status="accepted", score=float("nan"), **args)
        with closing(sqlite3.connect(self.path)) as db:
            missing = log.Job(db, "missing")
            with self.assertRaisesRegex(log.LogError, "job.*does not exist"):
                missing.candidate(status="error", **args)
            with self.assertRaisesRegex(log.LogError, "job.*does not exist"):
                missing.finish("error")
        self.assertEqual(job.rows(), [])
        self.assertEqual(job.candidate(status="error", **args), 1)
        with self.assertRaisesRegex(log.LogError, "stop_reason"):
            job.finish("completed")
        self.assertIsNone(log.read_jobs(self.path)[0]["stop_reason"])
        job.finish("pause")
        finished = log.read_jobs(self.path)
        with self.assertRaisesRegex(log.LogError, "already finished"):
            job.finish("drift")
        self.assertEqual(log.read_jobs(self.path), finished)

    def test_best_ranks_accepted_rows_by_score(self):
        job = self.open()
        for status, score in (("accepted", -2), ("accepted", -1), ("rejected", 20),
                              ("accepted", -1), ("accepted", -3)):
            job.candidate(parent=None, status=status, block_before="", block_after="",
                          patch="", score=score)
        self.assertEqual(job.best(), job.rows()[1])

    def test_read_jobs_newest_first_with_job_local_ordinals(self):
        for name, when, reason in (("first", 1.0, "no_improvement"),
                                   ("newest", 3.0, "drift"), ("middle", 2.0, "error")):
            job = self.open(job_id=name, now=lambda: when)
            self.assertEqual(job.candidate(
                parent=None, status="error", block_before="", block_after="", patch="",
            ), 1)
            job.finish(reason)
            self.assertEqual(len(job.rows()), 1)
        rows = log.read_jobs(self.path)
        self.assertEqual([row["id"] for row in rows], ["newest", "middle", "first"])
        self.assertEqual([row["finished_at"] for row in rows], [3.0, 2.0, 1.0])

    def test_log_uses_only_stdlib_and_no_network_or_subprocess(self):
        module_spec = importlib.util.spec_from_file_location("isolated_evolve_log", log.__file__)
        module = importlib.util.module_from_spec(module_spec)
        real_import = builtins.__import__

        def stdlib_only(name, globals=None, locals=None, fromlist=(), level=0):
            if globals is module.__dict__:
                self.assertEqual(level, 0, f"relative import: {name}")
                self.assertIn(name.split(".")[0], sys.stdlib_module_names)
            return real_import(name, globals, locals, fromlist, level)

        def forbidden(*args, **kwargs):
            self.fail("log attempted network or subprocess activity")

        with patch("builtins.__import__", stdlib_only), patch.object(socket, "socket", forbidden), \
                patch.object(subprocess, "Popen", forbidden), patch.object(os, "system", forbidden), \
                patch.object(os, "posix_spawn", forbidden, create=True):
            module_spec.loader.exec_module(module)
            with closing(module.open_job(self.path, SPEC, evaluator_digest=DIGEST)) as job:
                job.candidate(parent=None, status="accepted", block_before="", block_after="",
                              patch="", score=1)
                self.assertEqual(job.best()["score"], 1)
                self.assertEqual(len(job.rows()), 1)
                job.finish("budget")
                self.assertEqual(module.read_jobs(self.path)[0]["stop_reason"], "budget")


if __name__ == "__main__":
    unittest.main()
