"""Offline checks for the evaluator image's scoring command."""

from contextlib import redirect_stderr
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from evolve import score


class ScoreTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.base = root / 'base'
        self.seed = self.base / 'src/codecontext/generator.py'
        self.seed.parent.mkdir(parents=True)
        self.seed.write_text('# seed\n', encoding='utf-8')
        (self.base / '.git').mkdir()
        self.program = root / 'program.py'
        self.program.write_text('# candidate\n', encoding='utf-8')
        self.vocab = root / 'vocab'
        self.out = root / 'out'
        self.target = self.out / 'score.json'
        self.results = {
            'unit': 'o200k_base_tokens',
            'cases': [
                {'id': 'c01', 'arms': {'combined': {'found': 3, 'tokens': 300, 'expected': 5, 'status': 'ok'}}},
                {'id': 'c02', 'arms': {'combined': {'found': 2, 'tokens': 200, 'status': 'disabled'}}},
            ],
            'summary': {'arms': {'combined': {'found': 5, 'total_tokens': 500}}},
        }

    def invoke(self, *, status=0, write_results=True):
        calls = []

        def fake_suite(command, *, cwd, env):
            calls.append(cwd)
            self.assertNotEqual(cwd, self.base)
            self.assertTrue((cwd / '.git').is_dir())
            self.assertEqual((cwd / score.PROGRAM).read_text(), '# candidate\n')
            self.assertEqual(env['PYTHONPATH'], str(cwd / 'src'))
            suite_out = Path(command[5])
            self.assertEqual(command, ['python3', '-m', 'benchmarks.code_context', 'run', '--out', str(suite_out),
                                       '--tokenizer-cache', str(self.vocab), '--budget-scale', '0.5'])
            self.assertFalse(suite_out.exists())
            if write_results:
                suite_out.mkdir()
                (suite_out / 'results.json').write_text(json.dumps(self.results), encoding='utf-8')
            return subprocess.CompletedProcess(command, status)

        stderr = io.StringIO()
        with patch.multiple(score, BASE=self.base, VOCAB=self.vocab), redirect_stderr(stderr):
            code = score.main(['--budget-scale', '0.5', '--program', str(self.program), '--out', str(self.out)],
                              runner=fake_suite)
        tree, = calls
        self.assertFalse(tree.exists())
        self.assertEqual(self.seed.read_text(), '# seed\n')
        return code, stderr.getvalue()

    def test_writes_exact_combined_score_and_case_fields(self):
        self.assertEqual(self.invoke(), (0, ''))
        self.assertEqual(json.loads(self.target.read_text(encoding='utf-8')), {
            'unit': 'o200k_base_tokens', 'combined_score': 4.9995,
            'cases': [{'id': 'c01', 'found': 3, 'tokens': 300}, {'id': 'c02', 'found': 2, 'tokens': 200}],
        })

    def assert_failure(self, reason, **kwargs):
        code, stderr = self.invoke(**kwargs)
        self.assertEqual(code, 2)
        self.assertIn(reason, stderr)
        self.assertFalse(self.target.exists())

    def test_wrong_unit_is_not_a_score(self):
        self.results['unit'] = 'utf8_bytes'
        self.assert_failure("unit 'utf8_bytes'")

    def test_nonzero_exit_rejects_results_and_clears_stale_score(self):
        self.out.mkdir()
        self.target.write_text('{}', encoding='utf-8')
        self.assert_failure('exited with status 7', status=7)

    def test_missing_results_is_not_a_score(self):
        self.assert_failure('did not write results.json', write_results=False)

    def test_failed_combined_arm_is_not_a_score_even_if_suite_exits_zero(self):
        self.results['cases'][0]['arms']['combined']['status'] = 'error'
        self.assert_failure("case c01: combined arm status 'error'")

    def test_image_and_requirements_agree_on_pins(self):
        pins = (ROOT / 'evolve/requirements.txt').read_text(encoding='utf-8').splitlines()
        self.assertEqual(pins, [
            'openevolve @ git+https://github.com/algorithmicsuperintelligence/'
            'openevolve@73448d715968b3578d8458b16295e827edd2b6bf',
            'tiktoken==0.12.0',
            'pyyaml>=6.0',
        ])
        dockerfile = (ROOT / 'runner/images/evolve-evaluator.Dockerfile').read_text(encoding='utf-8').splitlines()
        self.assertEqual([line[2:] for line in dockerfile if line.startswith(('# openevolve ', '# tiktoken', '# pyyaml'))], pins)
        self.assertIn('COPY evolve/requirements.txt /opt/evolve/requirements.txt', dockerfile)
        self.assertIn('RUN pip install --no-cache-dir -r /opt/evolve/requirements.txt', dockerfile)


if __name__ == '__main__':
    unittest.main()
