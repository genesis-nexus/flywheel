"""Propose full-program mutations using Flywheel's desktop ChatGPT seats."""

from difflib import SequenceMatcher
from http.client import HTTPException
import json
from pathlib import Path
import subprocess
from threading import Lock
import time
from types import SimpleNamespace

from runner import account_pool, subscription_transport as transport

from .engine import Proposal, blocks_of, splice


class ProposalError(RuntimeError):
    """The bridge did not return a countable text completion."""


class SeatsUnavailable(RuntimeError):
    def __init__(self, summary):
        self.summary = summary
        super().__init__(summary or "No coder account is available")


def _post(account, payload):
    status, _, body = transport.desktop(
        transport.connection("chatgpt", account), "POST", "/chatgpt/v1/chat/completions",
        json.dumps(payload).encode("utf-8"),
    )
    return status, body


def _completion(body):
    try:
        data = body if isinstance(body, dict) else json.loads(body)
        usage = data["usage"]
        prompt = usage.get("prompt_tokens", usage.get("input_tokens"))
        completion = usage.get("completion_tokens", usage.get("output_tokens"))
        if any(type(n) is not int or n < 0 for n in (prompt, completion)):
            raise ValueError("invalid token counts")
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        raise ProposalError("Desktop completion has no usable token usage") from exc
    try:
        text = data["choices"][0]["message"]["content"]
        if not isinstance(text, str):
            raise TypeError("content is not text")
    except (IndexError, KeyError, TypeError) as exc:
        raise ProposalError("Desktop completion has no text") from exc
    return text, prompt, completion


class Seats:
    """Lease one coder account at a time and return the bridge's measured usage."""

    def __init__(self, accounts, model, *, post=None, pool=None, lease, max_wait=600, reasoning_effort=None):
        self.model = model
        # A caller that asks for a reasoning effort gets it on every completion. Left unset, the request is built
        # exactly as before, so a bridge that does not forward the field sees the body it has always seen.
        self.reasoning_effort = reasoning_effort
        self.pool = account_pool.Pool(accounts) if pool is None else pool
        self.post = _post if post is None else post
        self.lease = lease
        self.max_wait = max_wait
        self._lock = Lock()

    def _probe(self, account):
        if self.post is _post:
            return account_pool.bridge_answers("chatgpt", account, self.model)
        try:
            messages = [{"role": "user", "content": transport.PROBE_PROMPT}]
            status, _ = self.post(account, {"model": self.model, "messages": messages})
            return 200 <= status < 300
        except (OSError, ValueError, HTTPException):
            return False

    def _unavailable(self):
        try:
            summary = self.pool.summary()
        except account_pool.AccountsUnavailable as exc:
            summary = str(exc)
        return SeatsUnavailable(summary)

    def complete(self, messages):
        payload = {"model": self.model, "messages": messages}
        if self.reasoning_effort:
            payload["reasoning_effort"] = self.reasoning_effort
        with self._lock:
            tried = set()
            remaining = self.max_wait
            while True:
                started = time.monotonic()
                try:
                    account = self.pool.acquire_wait(
                        self.lease, skip=tried, max_wait=remaining, probe=self._probe,
                    )
                except account_pool.AccountsUnavailable as exc:
                    raise self._unavailable() from exc
                if account is None:
                    raise self._unavailable()
                remaining = max(0, remaining - (time.monotonic() - started))
                try:
                    status, body = self.post(account, payload)
                    if 200 <= status < 300:
                        return _completion(body)
                    if status not in (401, 403, 429) and not 500 <= status < 600:
                        raise ProposalError(f"Desktop completion returned HTTP {status}")
                    error = json.dumps(body) if isinstance(body, dict) else body
                    self.pool.rest(account, status, transport.reset_window(error))
                    tried.add(account)
                except (OSError, ValueError, HTTPException) as exc:
                    raise ProposalError("Desktop completion request failed") from exc
                finally:
                    self.pool.release(account, self.lease)


def _library():
    from openevolve.config import Config, DatabaseConfig, PromptConfig
    from openevolve.database import Program, ProgramDatabase
    from openevolve.prompt.sampler import PromptSampler
    from openevolve.utils import code_utils

    return SimpleNamespace(
        Config=Config, Program=Program, ProgramDatabase=ProgramDatabase, DatabaseConfig=DatabaseConfig,
        PromptSampler=PromptSampler, PromptConfig=PromptConfig, code_utils=code_utils,
    )


class _PopulationProgram(SimpleNamespace):
    """Fallback for library stand-ins that do not expose Program."""

    def to_dict(self):
        return vars(self).copy()


def _changed_lines(before, after):
    diff = SequenceMatcher(None, before.splitlines(keepends=True), after.splitlines(keepends=True), autojunk=False)
    return sum(i2 - i1 + j2 - j1 for tag, i1, i2, j1, j2 in diff.get_opcodes() if tag != "equal")


class Proposer:
    def __init__(self, spec, *, base, seats, db_path, cap_lines=80):
        self.seed = subprocess.run(
            ["git", "-C", str(base), "show", f"{spec.base_revision}:{spec.program}"],
            check=True, stdout=subprocess.PIPE,
        ).stdout.decode("utf-8")
        self.seats, self.cap_lines = seats, cap_lines
        self.db_path = Path(db_path)
        library = _library()
        self.program = getattr(library, "Program", _PopulationProgram)
        self.config = library.Config(
            database=library.DatabaseConfig(num_islands=1),
            prompt=library.PromptConfig(num_top_programs=1, num_diverse_programs=1, include_artifacts=False),
            full_rewrite_probability=0.0,
        )
        self.db_config = self.config.database
        self.db = library.ProgramDatabase(self.db_config)
        if self.db_path.exists():
            self.db.load(str(self.db_path))
        self.sampler = library.PromptSampler(self.config.prompt)
        self.parse_rewrite = library.code_utils.parse_full_rewrite

    def _program_text(self, text):
        return splice(self.seed, blocks_of(text))

    def _sync(self, history):
        for row in history:
            ordinal = row["ordinal"]
            program_id = str(ordinal)
            score = row["score"]
            if score is None or row["status"] not in ("accepted", "rejected") or program_id in self.db.programs:
                continue
            parent_id = str(row.get("parent"))
            # The job log, not the database's default population limit, determines what is retained.
            size = len(self.db.programs) + 1
            if size > getattr(self.db_config, "population_size", size):
                self.db_config.population_size = size
            self.db.add(self.program(
                id=program_id, code=self._program_text(row["block_after"]), language="python",
                metrics={"combined_score": score}, parent_id=parent_id if parent_id in self.db.programs else None,
                iteration_found=ordinal,
            ), iteration=ordinal)
            self.db.save(str(self.db_path))

    def propose(self, block, *, history) -> Proposal:
        self._sync(history)
        parent = self._program_text(block)
        # OpenEvolve provides examples, but the engine always chooses the parent.
        inspirations = self.db.sample(num_inspirations=1)[1] if self.db.programs else []
        scores = [row["score"] for row in history if row["status"] == "accepted"
                  and row["score"] is not None and row["block_after"] == block]
        prompt = self.sampler.build_prompt(
            current_program=parent, parent_program=parent,
            program_metrics={"combined_score": max(scores)} if scores else {},
            previous_programs=[], top_programs=[program.to_dict() for program in inspirations[:1]],
            diverse_programs=[],
            language="python", evolution_round=len(history), diff_based_evolution=False,
        )
        messages = [
            {"role": "system", "content": prompt["system"]},
            {"role": "user", "content": prompt["user"] + (
                "\n\nReturn the complete program in a Python code block. Only edit lines between the "
                f"EVOLVE-BLOCK markers. Add and remove at most {self.cap_lines} lines total."
            )},
        ]
        text, prompt_tokens, completion_tokens = self.seats.complete(messages)
        rewrite = self.parse_rewrite(text) or text
        try:
            before, after = blocks_of(parent), blocks_of(rewrite)
            # Leave mismatched region counts for the engine to reject.
            if len(before) == len(after) and sum(
                _changed_lines(old, new) for old, new in zip(before, after)
            ) > self.cap_lines:
                rewrite = parent
        except ValueError:
            pass  # The engine records malformed markers as out of scope.
        return Proposal(rewrite, model_calls=1, prompt_tokens=prompt_tokens, completion_tokens=completion_tokens)
