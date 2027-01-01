# Tune workflow memory against completed runs

The retrieval step searches the same [lesson packer](../memory/ranking.py) used by the PostgreSQL memory service. A replay freezes the lexical, semantic and reinforced lists for one workspace, owner, workflow and step. It needs no model, database or credentials after export. The optional proposer and paired agent check use metered model calls.

## Try a replay

From the Flywheel checkout, use a fresh output directory.

```sh
./flywheel evolve step examples/evolve/retrieval/step.json \
  --repo . --revision HEAD --out .flywheel/retrieval-demo
```

This [synthetic example](../examples/evolve/retrieval/replay.json) puts a second relevant file reference below five distractors. The ranker that recognizes exact filenames moves that reference into the pack. On two later cases, recall rises from 0.50 with tuned reciprocal rank fusion (RRF) to 1.00. The command should exit with status 2, report **proxy only** and withhold `policy.json`. These numbers test the mechanics of a deliberately constructed example. They give no estimate of the gain on your repository.

## Export a private replay

Use a SQLite hub snapshot with the matching PostgreSQL workflow-memory database. Install `memory/requirements.txt` and supply the same `FLYWHEEL_MEMORY_DSN` and `FLYWHEEL_MEMORY_WORKSPACE` as the memory service. Use a principal with read access to the relevant tables. Leave `FLYWHEEL_ORCHESTRATION_DSN` unset for this SQLite export.

```sh
python3.12 -m evolve.retrieval_export \
  --hub-db /private/hub.sqlite --owner alice --workflow hermes-coding --step 0 \
  --output /private/replay.json
```

The default exports lexical and reinforced candidates. For semantic candidates, choose one of the following options.

- `--vectors vectors.json` reads recorded query vectors. Use `{"model_space":"<embedding generation>","queries":{"<run ID>":[0.1,0.2,0.3]}}`. Each vector must belong to the indicated model generation and match the stored dimension.
- `--embed-queries` sends the historical queries once to the configured embedding service during export. Set the same `FLYWHEEL_EMBEDDINGS_URL`, `FLYWHEEL_EMBEDDINGS_MODEL`, `FLYWHEEL_EMBEDDINGS_DIMENSIONS` and optional `FLYWHEEL_EMBEDDINGS_KEY` as the service. This option can incur a charge.

Only the resulting ranked IDs enter the semantic channel. A replay file also contains private briefs, lesson excerpts, provenance and labels. The exporter creates it with mode 0600 and refuses to overwrite it. Keep the file outside version control.

The exporter reconstructs each query from the original brief and agent instruction. It excludes retired lessons, observations from other scopes, and evidence whose source run was still in progress at query time. It recomputes reinforcement counts from the eligible observations. The historical labels come from earlier failed checks followed by a pass, or from file paths in the signed, independently verified patch. A run requires prior lessons and at least one matching label to contribute to recall. Reconstructing candidates from the current active inventory cannot recover previously retired notes or historical embedding outages.

## Compare the candidates

Save the step beside the replay. A relative path is resolved from the step file.

```json
{
  "type": "evolve",
  "mode": "retrieval",
  "snapshot": "replay.json",
  "latency_ms": 25,
  "budget": {"candidates": 40, "max_total_tokens": 4000000}
}
```

The first three quarters of scorable runs inform the search. Runs starting at the cutoff timestamp stay together on the later side. An earlier run whose outcome was unknown at the cutoff cannot train the ranker. The report records the cutoff, snapshot hash, counts and each policy's training score.

1. A discrete Bayesian search fits RRF weights, the RRF constant and the position of two reinforced lessons. It uses a categorical Parzen estimator after two initial trials. The original Flywheel policy is the first trial. The baseline receives half the candidate budget, capped at 24 trials.
2. The remaining trials compare structural changes that favor exact paths, cover more distinct query terms or favor shorter lessons per unit of relevance. The offline search mutates the best structural policy and crosses it with previously tested weights. To use OpenEvolve's population sampler with a metered proposer, install `evolve/requirements.txt`, set `"model_proposals": true` and supply `--profile`. The proposer sees policies and training scores only. Every proposal is a validated JSON policy with a fixed set of strategies. It cannot execute code or change scope, labels, caps or verification.
3. Recall is the mean fraction of useful earlier lessons shown per query. A path or check must survive clipping into the visible text to count. Equal recall favors fewer bytes. Each pack must be deterministic, retain original text prefixes, fit five items, 600 UTF-8 bytes per item and 2,400 bytes total, and meet the latency limit. The limit measures in-process ranking and packing, excluding database and model time.
4. Only the structural leader and tuned baseline see the later runs. A gain below 10% **relative**, or an undefined gain from a zero baseline, stops before any agent spend. No other candidate receives a second chance on these cases.

## Confirm and apply

Export with `--task-ids task-ids.json` to attach a mapping from each later run ID to a distinct corresponding held-out task ID in the mined bank. Verify these links against the original regression. Add `"bank": "tasks.json"` and optionally `"repeats": 2` to the step. Run it with a metered worker profile and a pinned verifier image. Both arms solve each sealed task with the corresponding packed context. The order alternates across runs and repeats. Budget for two arms times two to five repeats per task.

The report shows pass rates, paired wins, losses and token savings. The two-sided exact sign test combines repeats by task before counting positive and negative differences and omits tied tasks. Promotion requires more verified solves, or equal nonzero solves using fewer tokens. Small samples can move by chance. Review the paired outcomes and repeat on fresh history before deployment.

A passing step writes `policy.json`. Inspect it, then set `FLYWHEEL_MEMORY_RANKER` to its absolute path in the memory service environment and restart that service. The policy applies only to the matching workspace, owner, workflow and step. Every other scope uses the original policy. Unset the variable and restart to roll back. Neither a replay nor a successful confirmation changes the live service automatically.

Run `python3.12 tests/evolve_retrieval.py -v` for regression checks. Installing the OpenEvolve extra enables the population test. Set `FLYWHEEL_RETRIEVAL_TEST_DSN` to a **disposable** PostgreSQL database with pgvector and install the memory dependencies for the export and live recall test. The integration test creates tables and sample lessons. Set `FLYWHEEL_RETRIEVAL_TEST_IMAGE` to a pinned Python Docker image ID to exercise the full hand-off with local fixture model replies, a temporary Git repository and eight isolated verification runs.
