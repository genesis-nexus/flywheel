# Amendment 1 to the pre-registration

Recorded 2 January 2027, before any decisive run. It replaces the hardening and review clauses of
`preregistration.md` on #377 and leaves the seed, the bank, and the skill and retrieval rules
unchanged. It is written because the first run and draft #380 showed that two of the original
clauses could not be satisfied by the code that exists.

## A. The sign test is withdrawn for hardening and review

`preregistration.md` said hardening's evidence included "sign test over held-out functions at
p <= 0.05 with at least 6 decided". Hardening has no sign test: #376 added one to skill and
retrieval only, and review is not designed around one. A rule the code cannot compute is not a
rule, so it is withdrawn rather than left to fail closed by accident.

Skill and retrieval keep theirs exactly as landed: at least 6 decided tasks, p <= 0.05 two-sided,
collapsed by task.

## B. What a hardening result now has to show

All four, in the mode's own units:

1. Held-out survivor kill rate at least 10 points over the blind first proposal.
2. At least 3 held-out survivors killed that the blind first proposal did not. With a small
   held-out set, 10 points can be one mutant; three is the smallest margin a single lucky mutant
   cannot produce.
3. No lost coverage against the blind first proposal.
4. The historical catch: a bank regression the original suite misses and the leader catches.

The sign test is not part of it. A hardening result is supporting evidence and cannot carry the
verdict on its own.

## C. The baseline correction is factual, not a rule change

The review of #380 worried that the blind baseline becomes zero by construction once the corpus is
built from survivors. It does not. The baseline is the first *proposal*, not the incumbent suite,
and #380 measures against it: `delta = (len(scores["leader"]) - len(scores["one_shot"])) /
len(heldout)`. The incumbent is the arm that scores zero by construction, and that is correct,
because the corpus is defined as what it survives. The blind proposal is a different suite and can
kill survivors, so the margin is real.

## D. No control set of incumbent-killed mutants

A separate control set was considered and rejected. Every candidate suite is the seed test file
plus a generated test class, so the incumbent's tests are still present in every arm and the
incumbent's kills are retained by construction. The only coverage an arm can actually lose is what
the blind proposal caught, which is already gated. A control set would test a property that cannot
fail, at the cost of doubling the corpus.

## E. Eligibility, checked before any run and without a model

A hardening target is eligible only if, on the commit under test:

1. At least 12 valid mutants survive the incumbent suite, at least 6 of them held out, spread over
   at least 3 functions.
2. At least 5 mutants were rejected with a recorded reason, which is evidence the filter ran.
3. In the run itself, the blind first proposal kills no more than one third of the held-out
   survivors. If it kills more, the gate is nearly free and the run is recorded as undecided
   rather than passed.

If no target meets 1 and 2, hardening is reported as not measurable on this repository today, and
the verdict rests on performance, whose gate is a paired ratio with a measured noise bound and
needs no sign test.

## F. Re-screen under #380, the evidence for E

Run at 8abe49c with the survivor corpus, 16 mutants requested, seed 20270101:

| Target | Result |
| --- | --- |
| evolve/spec.py | corpus build fails: fewer than 2 mutants survive the incumbent suite |
| evolve/engine.py | corpus build fails: fewer than 2 mutants survive the incumbent suite |
| evolve/winner.py | corpus build fails: fewer than 2 mutants survive the incumbent suite |
| intake/board.py | 11 survivors, 6 train and 5 held out, one function, 5 rejected as already killed |

board.py is the only target with headroom, and it is short on all three counts: 11 survivors
against 12 required, 5 held out against 6, and one function against 3.

So no target is eligible today. Hardening is closed as a decisive mode until a corpus spans enough
functions or modules to clear E.

## G. What this does to the stages

- The free-arm result of 1 January stands as undecided, not as a loss.
- No Claude proposals are recorded against hardening until a target clears E, because the same
  ceiling would produce the same tie.
- The first decisive evidence now has to come from performance: one function body, held-out
  workload sizes, a paired ratio against the blind first proposal with a measured noise bound.
  Its proposals are the natural thing to record in the next Claude session.
