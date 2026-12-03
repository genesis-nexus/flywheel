"""Offline scorecard aggregation. Every comparison joins on the frozen query ID."""

import math
import random
from statistics import mean, median


def percentile(values, p):
    return sorted(values)[max(0, math.ceil(p * len(values)) - 1)]


def savings(value, baseline):
    if value is None or baseline is None or baseline <= 0:
        return None
    return 100 * (1 - value / baseline)


def evidence(citations, expected):
    if not expected:
        raise ValueError("Missing expected evidence")
    return sum(
        any(c["path"] == path and c["start"] <= start <= end <= c["end"] for c in citations[:5])
        for path, start, end in expected
    ) / len(expected)


def bootstrap(values, seed):
    if len(values) < 2:
        return None
    rng = random.Random(seed)
    draws = [median(rng.choices(values, k=len(values))) for _ in range(2000)]
    return [percentile(draws, 0.025), percentile(draws, 0.975)]


def scorecard(manifest, events, keys, fixture, modes):
    queries = manifest["suite"]["queries"]
    seed = manifest["seed"]
    workloads, tasks = {}, {mode: {} for mode in modes}
    seen = set()
    for row in events:
        label = (
            row["mode"],
            row["corpus"],
            row["phase"],
            row["repetition"],
            row["readers"],
            row.get("query"),
        )
        if label in seen:
            raise ValueError(f"Duplicate measurement {label}")
        seen.add(label)
        if (
            row["phase"] == "cold"
            and row["status"] == "ok"
            and row["generation"] != manifest["inventory"][row["corpus"]]["generation"]
        ):
            raise ValueError("Wrong generation in cold observation")
    for mode in modes:
        for corpus in manifest["suite"]["corpora"]:
            rows = [r for r in events if r["mode"] == mode and r["corpus"] == corpus]
            observed = [r for r in rows if r["status"] == "ok"]
            setup = [r for r in observed if r["phase"] == "build"]
            refresh = [r for r in observed if r["phase"] == "refresh"]
            status = next((r["status"] for r in rows if r["status"] != "ok"), "ok")

            def setup_value(group, field, factor=1, *, indexed=mode in ("C", "D")):
                return median(r[field] for r in group) / factor if group else (None if indexed else 0)

            workload = {
                "status": status,
                "successful_builds": len(setup),
                "successful_refreshes": len(refresh),
                "build_ms": setup_value(setup, "ns", 1e6),
                "refresh_ms": setup_value(refresh, "ns", 1e6),
                "index_bytes": setup_value(setup, "bytes"),
                "refreshed_index_bytes": setup_value(refresh, "bytes"),
                "allocated_index_bytes": setup_value(setup, "allocated_bytes"),
                "allocated_refresh_bytes": setup_value(refresh, "allocated_bytes"),
                "build_peak_rss_kib": max((r["peak_rss_kib"] for r in setup), default=None),
                "timeout_batches": sum(r["status"] == "timeout" for r in rows),
                "measured_batches": len(rows),
            }
            workloads[f"{mode}/{corpus}"] = workload
            for q in (q for q in queries if q["corpus"] == corpus):
                tid = q["id"]
                cold = [r for r in observed if r["phase"] == "cold" and r["query"] == tid]
                warm = [r for r in observed if r["phase"] == "warm" and tid in r["ns"]]
                if (
                    len(cold) != manifest["cold_runs"]
                    or {r["readers"] for r in warm} != set(manifest["concurrency"])
                    or any(len(r["ns"][tid]) != manifest["warm_samples"] for r in warm)
                ):
                    tasks[mode][tid] = {"status": status if status != "ok" else "incomplete"}
                    continue
                sample = cold[0]
                if any(r["packet_sha256"] != sample["packet_sha256"] for r in cold):
                    raise ValueError("Cold packet changed across repetitions")
                r5 = evidence(sample["citations"], keys[tid])
                row = {
                    "status": "ok",
                    "recall_at_5": r5,
                    "hit_at_5": r5 > 0,
                    "citations_valid": True,
                    "packet_sha256": sample["packet_sha256"],
                    "content_bytes": sample["content_bytes"],
                    "local_content_tokens": sample.get("local_content_tokens"),
                    "cold_p50_ms": median(r["ns"] for r in cold) / 1e6,
                    "cold_p95_ms": percentile([r["ns"] for r in cold], 0.95) / 1e6,
                    "fallback_cold_runs": sum(bool(r["fallback"]) for r in cold),
                    "warm": {},
                    "corpus": corpus,
                }
                row["first_use_ms"] = (
                    workload["build_ms"] + row["cold_p50_ms"] if workload["build_ms"] is not None else None
                )
                for r in warm:
                    ns = r["ns"][tid]
                    row["warm"][str(r["readers"])] = {
                        "n": len(ns),
                        "mean_ms": mean(ns) / 1e6,
                        "p50_ms": median(ns) / 1e6,
                        "p95_ms": percentile(ns, 0.95) / 1e6,
                        "process_peak_rss_kib": r["peak_rss_kib"],
                    }
                tasks[mode][tid] = row

    pairs = []
    for candidate, base in (("C", "A-reference"), ("C", "B"), ("D", "A-reference"), ("D", "B"), ("D", "C")):
        changes, latency, regressions, gains = [], {}, [], []
        matched = 0
        for q in queries:
            tid = q["id"]
            c, b = tasks[candidate][tid], tasks[base][tid]
            if c["status"] != "ok" or b["status"] != "ok":
                continue
            matched += 1
            if (candidate, base) == ("D", "C") and c["packet_sha256"] != b["packet_sha256"]:
                raise ValueError(f"Graph packet parity failed for {tid}")
            change = savings(c["local_content_tokens"], b["local_content_tokens"])
            if change is not None:
                changes.append(change)
            if c["hit_at_5"] != b["hit_at_5"]:
                (gains if c["hit_at_5"] else regressions).append(tid)
            gain = b["warm"]["1"]["mean_ms"] - c["warm"]["1"]["mean_ms"]
            extra = (
                workloads[f"{candidate}/{q['corpus']}"]["build_ms"]
                - workloads[f"{base}/{q['corpus']}"]["build_ms"]
            )
            latency[tid] = {
                "warm_ms_saved": gain,
                "queries_to_recover_build": math.ceil(max(0, extra) / gain) if gain > 0 else None,
            }
        left, right = fixture[candidate], fixture[base]
        eligible = left.get("complete") and right.get("complete")
        local = (
            savings(left.get("local_tokens_per_verified"), right.get("local_tokens_per_verified"))
            if eligible
            else None
        )
        solved = sorted(set(left.get("solved", {})) & set(right.get("solved", {}))) if eligible else []
        matched_costs = [savings(left["solved"][t], right["solved"][t]) for t in solved]
        matched_costs = [s for s in matched_costs if s is not None]
        all_queries = len(changes) == len(queries)
        pairs.append(
            {
                "candidate": candidate,
                "baseline": base,
                "matched_queries": matched,
                "median_packet_token_savings_pct": median(changes) if all_queries else None,
                "task_bootstrap_95_pct": bootstrap(changes, seed) if all_queries else None,
                "lost_top5_hits": regressions,
                "gained_top5_hits": gains,
                "latency": latency,
                "fixture_local_tokens_per_verified_savings_pct": local,
                "fixture_matched_verified_scenarios": len(solved),
                "fixture_median_paired_local_token_savings_pct": median(matched_costs)
                if matched_costs
                else None,
                "fixture_wall_per_verified_savings_pct": savings(
                    left.get("wall_per_verified_s"), right.get("wall_per_verified_s")
                )
                if eligible
                else None,
                "production_token_savings_pct": None,
            }
        )
    arm_summary = {}
    for mode in modes:
        complete = [r for r in tasks[mode].values() if r["status"] == "ok"]
        arm_summary[mode] = {
            "assigned_queries": len(queries),
            "measured_queries": len(complete),
            "hit_at_5_queries": sum(r["hit_at_5"] for r in complete),
            "macro_recall_at_5": mean(r["recall_at_5"] for r in complete) if complete else None,
        }
    return {
        "workloads": workloads,
        "queries": tasks,
        "arms": arm_summary,
        "fixture": fixture,
        "comparisons": pairs,
    }
