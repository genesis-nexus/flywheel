"""The append-only evidence ledger and its scoped, retrievable lesson projection."""
from contextlib import closing, contextmanager
import os
import hashlib
from http.client import HTTPException
import json
import re
from pathlib import Path
import sqlite3
import time

import psycopg
from psycopg.rows import dict_row
from . import metrics


def bounded(text, size):
    return text.encode()[:size].decode("utf-8", "ignore")


SCOPE = "workspace=%s AND owner=%s AND workflow=%s AND step=%s AND NOT retired"


class Memory:
    def __init__(self, hub_db, dsn, workspace, embeddings):
        if not workspace.strip():
            raise ValueError("Set a unique workspace namespace")
        self.hub_db = Path(hub_db).resolve().as_uri() + "?mode=rw"
        self.dsn, self.workspace, self.embeddings = dsn, workspace, embeddings

    def pg(self):
        return psycopg.connect(self.dsn, connect_timeout=2, row_factory=dict_row,
                               options="-c statement_timeout=2500 -c lock_timeout=1500")

    @contextmanager
    def hub(self, *, write=False):
        if "FLYWHEEL_ORCHESTRATION_DSN" in os.environ:
            from intake.store import db
            with db(None,write=write) as conn:
                yield conn
            return
        conn = sqlite3.connect(self.hub_db, uri=True, timeout=1)
        conn.row_factory = sqlite3.Row
        with closing(conn):
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield conn
            conn.commit()

    def migrate(self):
        with self.pg() as db:
            db.execute(Path(__file__).with_name("schema.sql").read_text())

    def observe(self, db, row):
        text = " ".join(row["note"].split())
        fingerprint = hashlib.sha256(text.casefold().encode()).hexdigest()
        # Lock the canonical lesson, then count a source only on its first delivery.
        lesson = db.execute("""INSERT INTO fw_memory_lessons
            (workspace,owner,workflow,step,fingerprint,note,source_run,last_seen)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT (workspace,owner,workflow,step,fingerprint) DO UPDATE SET fingerprint=excluded.fingerprint
            RETURNING id""", (self.workspace, row["owner"], row["workflow"], row["step"],
                              fingerprint, text, row["run_id"], row["occurred"])).fetchone()["id"]
        added = db.execute("""INSERT INTO fw_memory_evidence
            (lesson,workspace,run_id,attempt,gate,kind,verbatim,occurred,build) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)
            ON CONFLICT(workspace,run_id,attempt,gate,kind) DO NOTHING RETURNING id""",
            (lesson,self.workspace,row["run_id"],row["attempt"],row["gate"],row["kind"],row["note"],row["occurred"],row["build"] if "build" in row.keys() else None)).fetchone()
        if added:
            db.execute("""UPDATE fw_memory_lessons SET observations=observations+1,
                source_run=CASE WHEN last_seen<=%s THEN %s ELSE source_run END,
                last_seen=greatest(last_seen,%s) WHERE id=%s""", (row["occurred"], row["run_id"], row["occurred"], lesson))

    def deliver(self):
        with self.hub(write=True) as hub:
            rows = hub.execute("""SELECT o.*,e.evidence AS build FROM workflow_memory_outbox o JOIN runs r ON r.id=o.run_id
                LEFT JOIN build_assignments a ON a.run_id=o.run_id AND a.owner=o.owner
                LEFT JOIN build_memory_evidence e ON e.operation=a.operation
                LEFT JOIN build_decisions d ON d.operation=a.operation
                WHERE r.status='completed' AND r.owner=o.owner AND
                ((a.operation IS NULL AND o.kind!='verified_build_review') OR
                (o.kind='verified_build_review' AND d.decision='approved' AND d.observed=e.head AND d.head=e.head
                AND json_extract(r.snapshot,'$.workflow.memory')=1 AND json_extract(r.snapshot,'$.template_id')=o.workflow
                AND json_extract(a.state,'$.outcome')='verified_draft_pr' AND json_extract(a.state,'$.head_sha')=e.head
                AND json_extract(a.state,'$.receipts.branch_push.status')='confirmed'
                AND json_extract(a.state,'$.receipts.draft_pr.status')='confirmed'
                AND json_extract(a.state,'$.proofs')=json_extract(e.evidence,'$.proofs')))
                ORDER BY o.id LIMIT 32""").fetchall()
            if rows:
                with self.pg() as db:
                    for row in rows:
                        self.observe(db, row)
                hub.executemany("DELETE FROM workflow_memory_outbox WHERE id=?", [(r["id"],) for r in rows])
            return len(rows)

    def index_one(self):
        # Reserve one record briefly. A crashed indexer becomes retryable in one minute.
        with self.pg() as db:
            row = db.execute("""WITH todo AS (
                SELECT id FROM fw_memory_lessons WHERE workspace=%s AND NOT retired
                AND model_space IS DISTINCT FROM %s AND retry_at<=now()
                ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED)
                UPDATE fw_memory_lessons l SET retry_at=now()+interval '1 minute' FROM todo
                WHERE l.id=todo.id RETURNING l.id,l.note""", (self.workspace, self.embeddings.space)).fetchone()
        if not row:
            return False
        vector = self.embeddings.vector(bounded(row["note"], 2048))
        with self.pg() as db:
            db.execute("""UPDATE fw_memory_lessons SET embedding=%s::vector,model_space=%s,retry_at='-infinity'
                WHERE workspace=%s AND id=%s AND NOT retired""", (vector,self.embeddings.space,self.workspace,row["id"]))
        return True

    def claim_scope(self, run_id, lease):
        with self.hub() as hub:
            row = hub.execute("SELECT snapshot FROM runs WHERE id=? AND status='running'", (run_id,)).fetchone()
        if row:
            r = json.loads(row["snapshot"])
            active = r.get("lease") or {}
            if (r["workflow"].get("memory") and r.get("template_id") and active.get("id") == lease
                    and active["expires_at"] > time.time()):
                step = r["workflow"]["steps"][r["cursor"]]
                if step["kind"] == "agent":
                    query = bounded(r["brief"], 1400) + "\n" + bounded(step["name"]+" "+step.get("instruction",""), 600)
                    return (self.workspace,r["owner"],r["template_id"],r["cursor"]), query
        return None

    def recall(self, run_id, lease):
        claimed = self.claim_scope(run_id, lease)
        return self.retrieve(claimed)

    def build_recall(self, run, owner, target, attempt):
        with self.hub() as hub:
            row=hub.execute("""SELECT r.snapshot,a.cursor FROM runs r JOIN build_assignments a ON a.run_id=r.id
                WHERE a.operation=? AND r.owner=? AND a.owner=r.owner AND r.target=?
                AND json_extract(r.snapshot,'$.workflow.memory')=1 AND json_extract(a.state,'$.deadline')>?
                AND json_extract(a.state,'$.attempt')=? AND json_extract(a.state,'$.last_seq')=0
                AND json_extract(a.state,'$.cancellation') IS NULL AND json_extract(a.state,'$.outcome') IS NULL""",
                (run,owner,target,int(time.time()),attempt)).fetchone()
        if not row:
            return []
        snapshot=json.loads(row["snapshot"])
        if not snapshot.get("template_id"):
            return []
        return self.retrieve(((self.workspace,owner,snapshot["template_id"],row["cursor"]), bounded(snapshot["brief"],2000)))

    def retrieve(self,claimed):
        if not claimed:
            return []
        scope, query = claimed
        with metrics.retrieval(scope[1],"pgvector","lesson_recall") as m:
            return self._retrieve(scope,query,m)

    def _retrieve(self,scope,query,m):
        with self.pg() as db:
            warm = db.execute(f"""SELECT id FROM fw_memory_lessons WHERE {SCOPE}
                ORDER BY observations DESC,last_seen DESC,id DESC LIMIT 2""", scope).fetchall()
        if not warm:
            return []
        try:
            vector = self.embeddings.vector(query)
        except (OSError, HTTPException, ValueError, KeyError, TypeError, IndexError, OverflowError):
            vector = None
            m["embedding_errors"] = 1
        with self.pg() as db:
            terms = list(dict.fromkeys(re.findall(r"[^\W_]+", query.casefold())))[:48]
            lexical = db.execute(f"""SELECT id FROM fw_memory_lessons, websearch_to_tsquery('simple',%s) q
                WHERE {SCOPE} AND to_tsvector('simple',note) @@ q ORDER BY
                ts_rank(to_tsvector('simple',note),q) DESC,last_seen DESC,id DESC LIMIT 12""",
                (" OR ".join(terms),*scope)).fetchall()
            semantic = []
            if vector:
                # Limit comparison to one embedding generation, including its dimension.
                semantic = db.execute(f"""WITH candidates AS MATERIALIZED (
                    SELECT id,embedding FROM fw_memory_lessons WHERE {SCOPE} AND model_space=%s)
                    SELECT id FROM candidates WHERE embedding <=> %s::vector <= 0.45
                    ORDER BY embedding <=> %s::vector,id DESC LIMIT 12""",
                    (*scope,self.embeddings.space,vector,vector)).fetchall()
            scores = {}
            for ranked in (lexical, semantic):
                for rank, item in enumerate(ranked, 1):
                    scores[item["id"]] = scores.get(item["id"], 0) + 1/(60+rank)
            # Reserve room for reinforced context even when semantic matches are numerous.
            ranked_ids = sorted(scores, key=lambda k: (-scores[k], -k))
            candidates = list(dict.fromkeys(ranked_ids[:3] + [r["id"] for r in warm] + ranked_ids))
            ids = candidates[:5]
            rows = db.execute(f"""SELECT id,note AS text,source_run,observations FROM fw_memory_lessons
                WHERE {SCOPE} AND id=ANY(%s)""", (*scope,ids)).fetchall()
        by_id = {r["id"]: r for r in rows}
        result, remaining = [], 2400
        clipped = len(candidates)>len(ids)
        for key in ids:
            if key in by_id and not remaining:
                clipped = True
            if key in by_id and remaining:
                item = by_id[key]
                clipped |= len(item["text"].encode())>min(600,remaining)
                item["text"] = bounded(item["text"], min(600, remaining))
                if item["text"]:
                    result.append(item)
                    remaining -= len(item["text"].encode())
        m.update(hits=int(bool(result)),items=len(result),context_bytes=2400-remaining,
                 lexical=len(lexical),semantic=len(semantic),reinforced=len(warm),truncated=int(clipped),
                 budgeted_bytes=2400-remaining,budget_bytes=2400)
        return result

    def inventory(self,owner):
        with self.pg() as db:
            return db.execute("""SELECT count(*) FILTER (WHERE NOT retired) AS active,
                count(*) FILTER (WHERE retired) AS retired,
                count(*) FILTER (WHERE NOT retired AND model_space=%s AND embedding IS NOT NULL) AS embedded,
                coalesce(sum(octet_length(note)) FILTER (WHERE NOT retired),0)::bigint AS note_bytes,
                coalesce(sum(pg_column_size(embedding)) FILTER (WHERE NOT retired),0)::bigint AS vector_bytes
                FROM fw_memory_lessons WHERE workspace=%s AND owner=%s""",
                (self.embeddings.space,self.workspace,owner)).fetchone()

    def page(self, owner, workflow, before=None, lesson=None):
        scope = (self.workspace, owner, workflow)
        before = before if before is not None else 2**63-1
        with self.pg() as db:
            if lesson is None:
                rows = db.execute("""SELECT id,step,left(note,600) AS text,source_run,observations FROM fw_memory_lessons
                    WHERE workspace=%s AND owner=%s AND workflow=%s AND NOT retired AND id<%s
                    ORDER BY id DESC LIMIT 21""", (*scope,before)).fetchall()
            else:
                rows = db.execute("""SELECT e.id,e.run_id,e.attempt,e.kind,e.build,left(e.verbatim,4000) AS text FROM fw_memory_evidence e
                    JOIN fw_memory_lessons l ON l.id=e.lesson WHERE l.workspace=%s AND l.owner=%s AND l.workflow=%s
                    AND NOT l.retired AND l.id=%s AND e.id<%s ORDER BY e.id DESC LIMIT 9""",
                    (*scope,lesson,before)).fetchall()
        limit = 20 if lesson is None else 8
        return {"items":rows[:limit], "before":rows[limit-1]["id"] if len(rows)>limit else None}

    def retire(self, owner, workflow, lesson):
        with self.pg() as db:
            db.execute("""UPDATE fw_memory_lessons SET retired=true, embedding=NULL WHERE
                workspace=%s AND owner=%s AND workflow=%s AND id=%s""", (self.workspace,owner,workflow,lesson))
        return {"accepted": True}
