"""Run a budgeted evolve search using an injected proposer and evaluator."""

from dataclasses import dataclass
from pathlib import Path
import subprocess
import tempfile
import time

from .evaluator import EvaluationError, InstrumentError
from .log import Job
from .spec import BLOCK_END, BLOCK_START, Spec, _region_spans


@dataclass(frozen=True)
class Proposal:
    """Replacement text containing marked regions, with actual usage."""

    block: str
    model_calls: int
    prompt_tokens: int
    completion_tokens: int


@dataclass(frozen=True)
class Outcome:
    stop_reason: str
    best_ordinal: int | None
    candidates: int
    model_calls: int
    prompt_tokens: int
    completion_tokens: int
    wall_seconds: float


def _split_program(text: str) -> tuple[str, str, str]:
    lines = text.splitlines(keepends=True)
    markers: dict[str, list[int]] = {BLOCK_START: [], BLOCK_END: []}
    for index, line in enumerate(lines):
        marker = line.strip().removeprefix("#").strip()
        if marker in markers:
            markers[marker].append(index)
    for marker, positions in markers.items():
        if len(positions) != 1:
            raise ValueError(f"program must contain exactly one {marker} line")
    start, end = markers[BLOCK_START][0], markers[BLOCK_END][0]
    if start >= end:
        raise ValueError(f"program must place {BLOCK_START} above {BLOCK_END}")
    return "".join(lines[:start + 1]), "".join(lines[start + 1:end]), "".join(lines[end:])


def _parse_regions(text: str) -> tuple[list[str], list[tuple[int, int]]]:
    lines = text.splitlines(keepends=True)
    return lines, _region_spans(lines)


def blocks_of(text: str) -> list[str]:
    """Return each region's exact contents, excluding its marker lines."""
    lines, spans = _parse_regions(text)
    return ["".join(lines[start + 1:end]) for start, end in spans]


def splice(program: str, blocks: list[str]) -> str:
    """Replace the regions in order, preserving markers and surrounding text."""
    lines, spans = _parse_regions(program)
    if len(blocks) != len(spans):
        raise ValueError(f"expected {len(spans)} replacement regions, got {len(blocks)}")
    parts = []
    cursor = 0
    for (start, end), block in zip(spans, blocks):
        parts.extend(("".join(lines[cursor:start + 1]), block))
        cursor = end
    parts.append("".join(lines[cursor:]))
    return "".join(parts)


def editable(text: str) -> str:
    """Return the marked regions, separated by one blank line."""
    lines, spans = _parse_regions(text)
    parts = []
    for index, (start, end) in enumerate(spans):
        parts.append("".join(lines[start:end + 1]))
        if index < len(spans) - 1:
            # Repeat the end marker's line ending to insert one blank line.
            marker = lines[end]
            parts.append(marker[len(marker.splitlines()[0]):])
    return "".join(parts)


def block_of(text: str) -> str:
    """Return the exact contents of the sole region, without its markers."""
    return _split_program(text)[1]


class Engine:
    """Run one search against a fresh Job; the caller owns the job handle."""

    def __init__(
        self, spec: Spec, *, base: str | Path, job: Job, evaluate, propose,
        clock=time.monotonic, paused=None, max_no_improvement=10, gate=None,
    ):
        self.spec = spec
        self.base = base
        self.job = job
        self.evaluate = evaluate
        self.propose = propose
        self.clock = clock
        self.paused = paused
        self.max_no_improvement = max_no_improvement
        self.gate = gate

    def _score(self, program, row, *, gate=None, best_score=None):
        # Give each evaluation a clean directory, preserving the program path.
        with tempfile.TemporaryDirectory(prefix="evolve-search-") as temporary:
            workdir = Path(temporary).resolve()
            path = workdir / self.spec.program
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(program.encode("utf-8"))
            try:
                result = self.evaluate(self.spec, path, workdir=workdir)
            except EvaluationError as exc:
                ordinal = self.job.candidate(**row, patch=program, status="error", note=str(exc))
                return ordinal, None, isinstance(exc, InstrumentError)

            note = None
            if gate is not None and (best_score is None or result.combined_score > best_score):
                note = gate(path, workdir)

        ordinal = self.job.candidate(
            **row, patch=program, status="accepted" if note is None else "gate_failed",
            score=result.combined_score, scores=result.scores, cases=result.cases,
            wall_seconds=result.wall_seconds, note=note,
        )
        return ordinal, result.combined_score if note is None else None, False

    def run(self) -> Outcome:
        started = self.clock()
        budget = self.spec.budget
        unlimited = float("inf")
        wall_minutes = budget.get("wall_clock_minutes")
        stop_reason = None
        candidates = model_calls = prompt_tokens = completion_tokens = stale = 0
        try:
            seed_program = subprocess.run(
                ["git", "-C", str(self.base), "show", f"{self.spec.base_revision}:{self.spec.program}"],
                check=True, stdout=subprocess.PIPE,
            ).stdout.decode("utf-8")
            seed_region_count = len(blocks_of(seed_program))
            best_editable = editable(seed_program)
            seed_ordinal, best_score, drifted = self._score(
                seed_program, dict(parent=None, block_before="", block_after=best_editable),
            )
            candidates = 1
            best_ordinal = seed_ordinal if best_score is not None else None
            if drifted:
                stop_reason = "drift"

            while stop_reason is None:
                if self.paused is not None and self.paused():
                    stop_reason = "pause"
                elif (
                    candidates >= budget.get("candidates", unlimited)
                    or (wall_minutes is not None and self.clock() - started >= 60 * wall_minutes)
                    or model_calls >= budget.get("max_model_calls", unlimited)
                    or prompt_tokens + completion_tokens >= budget.get("max_total_tokens", unlimited)
                ):
                    stop_reason = "budget"
                elif stale >= self.max_no_improvement:
                    stop_reason = "no_improvement"
                if stop_reason is not None:
                    break

                # Usage is only known after proposing. Count and log this attempt
                # even if it crosses a ceiling; the next check prevents another.
                proposal = self.propose(best_editable, history=self.job.rows())
                row = dict(
                    parent=best_ordinal if best_ordinal is not None else seed_ordinal,
                    block_before=best_editable, model_calls=proposal.model_calls,
                    prompt_tokens=proposal.prompt_tokens, completion_tokens=proposal.completion_tokens,
                )
                model_calls += proposal.model_calls
                prompt_tokens += proposal.prompt_tokens
                completion_tokens += proposal.completion_tokens
                candidates += 1
                stale += 1
                try:
                    proposed = blocks_of(proposal.block)
                except ValueError as exc:
                    self.job.candidate(
                        **row, block_after=proposal.block, patch="", status="out_of_scope", note=str(exc),
                    )
                    continue
                if len(proposed) != seed_region_count:
                    self.job.candidate(
                        **row, block_after=editable(proposal.block), patch="", status="out_of_scope",
                        note=f"expected {seed_region_count} replacement regions, got {len(proposed)}",
                    )
                    continue

                candidate_program = splice(seed_program, proposed)
                candidate_editable = editable(candidate_program)
                row["block_after"] = candidate_editable
                ordinal, score, drifted = self._score(
                    candidate_program, row, gate=self.gate, best_score=best_score,
                )
                if drifted:
                    stop_reason = "drift"
                elif score is not None and (best_score is None or score > best_score):
                    best_ordinal, best_score, best_editable = ordinal, score, candidate_editable
                    stale = 0
        finally:
            self.job.finish(stop_reason or "error")

        return Outcome(
            stop_reason, best_ordinal, candidates, model_calls, prompt_tokens, completion_tokens,
            self.clock() - started,
        )
