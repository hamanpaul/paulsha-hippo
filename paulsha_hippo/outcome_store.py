"""Transactional, privacy-preserving ledger for offline outcome snapshots."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

from .outcome_binding import bind_outcome
from .outcome_import import ImportIssue, iter_outcomes


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _hash(value):
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


class OutcomeStore:
    def __init__(self, memory_root, *, create=True):
        self.db_path = Path(memory_root) / "runtime" / "ledger" / "outcome-binding.sqlite3"
        if not create and not self.db_path.is_file():
            raise FileNotFoundError("outcome ledger does not exist")

    def _connect(self):
        db = sqlite3.connect(self.db_path, timeout=30, isolation_level=None)
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=30000")
        return db

    def _initialize(self):
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS sources (
                  source_id INTEGER PRIMARY KEY, schema_name TEXT NOT NULL, schema_version INTEGER NOT NULL,
                  repo TEXT NOT NULL, outcome_id TEXT NOT NULL, canonical_sha256 TEXT NOT NULL,
                  input_sha256 TEXT NOT NULL, line_number INTEGER NOT NULL, outcome TEXT NOT NULL,
                  supersedes_outcome_id TEXT, workflow_run_id TEXT NOT NULL, work_id TEXT NOT NULL,
                  policy_version TEXT NOT NULL, effective_policy_hash TEXT NOT NULL,
                  UNIQUE(schema_name,repo,outcome_id,canonical_sha256));
                CREATE TABLE IF NOT EXISTS events (
                  event_id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL, event_type TEXT NOT NULL,
                  payload_json TEXT NOT NULL, UNIQUE(source_id,event_type,payload_json),
                  FOREIGN KEY(source_id) REFERENCES sources(source_id));
                CREATE TABLE IF NOT EXISTS quarantine (
                  quarantine_id INTEGER PRIMARY KEY, input_sha256 TEXT NOT NULL, repo TEXT NOT NULL,
                  file_sha256 TEXT NOT NULL, line_number INTEGER NOT NULL, reason_code TEXT NOT NULL,
                  retry_ref TEXT NOT NULL, UNIQUE(file_sha256,repo,line_number,reason_code));
                CREATE TABLE IF NOT EXISTS checkpoints (
                  input_sha256 TEXT NOT NULL, repo TEXT NOT NULL, last_contiguous_line INTEGER NOT NULL,
                  PRIMARY KEY(input_sha256,repo));
                CREATE TABLE IF NOT EXISTS processed_lines (
                  input_sha256 TEXT NOT NULL, repo TEXT NOT NULL, line_number INTEGER NOT NULL,
                  PRIMARY KEY(input_sha256,repo,line_number));
                CREATE INDEX IF NOT EXISTS sources_locator ON sources(schema_name,repo,outcome_id);
            """)
            # Upgrade a ledger created by the initial candidate implementation.
            columns = {row[1] for row in db.execute("PRAGMA table_info(sources)")}
            for name, declaration in (("schema_version", "INTEGER NOT NULL DEFAULT 1"),
                                      ("policy_version", "TEXT NOT NULL DEFAULT ''"),
                                      ("effective_policy_hash", "TEXT NOT NULL DEFAULT ''")):
                if name not in columns:
                    db.execute(f"ALTER TABLE sources ADD COLUMN {name} {declaration}")

    def import_file(self, source, *, expected_sha256, repo, evidence_supplements=None, before_commit=None):
        return self._process(source, expected_sha256=expected_sha256, repo=repo,
                             start_line=None, end_line=None, evidence_supplements=evidence_supplements,
                             before_commit=before_commit)

    def replay(self, source, *, expected_sha256, repo, outcome_id=None, start_line=None,
               end_line=None, evidence_supplements=None, before_commit=None):
        if (outcome_id is None) == (start_line is None and end_line is None):
            raise ValueError("replay requires exactly one outcome ID or line range")
        if outcome_id is not None and (not isinstance(outcome_id, str) or not outcome_id):
            raise ValueError("invalid outcome ID")
        if outcome_id is None and (type(start_line) is not int or type(end_line) is not int
                                   or start_line < 1 or end_line < start_line or end_line-start_line > 10000):
            raise ValueError("invalid replay line range")
        return self._process(source, expected_sha256=expected_sha256, repo=repo,
                             start_line=start_line, end_line=end_line, outcome_id=outcome_id,
                             evidence_supplements=evidence_supplements, before_commit=before_commit)

    def _process(self, source, *, expected_sha256, repo, start_line, end_line, outcome_id=None,
                 evidence_supplements=None, before_commit=None):
        # Snapshot verification and parsing happen before database creation or writes.
        rows = list(iter_outcomes(source, expected_sha256=expected_sha256, repo=repo))
        selected = [r for r in rows if (start_line is None or start_line <= r.line_number <= end_line)
                    and (outcome_id is None or getattr(r, "outcome_id", None) == outcome_id)]
        supplements = evidence_supplements or {}
        if not isinstance(supplements, dict):
            raise ValueError("evidence_supplements must map outcome IDs to JSON objects or arrays")
        self._initialize()
        db = self._connect()
        inserted = valid = quarantined = duplicates = 0
        affected = set()
        try:
            db.execute("BEGIN IMMEDIATE")
            for row in selected:
                if isinstance(row, ImportIssue):
                    cur = db.execute("INSERT OR IGNORE INTO quarantine(input_sha256,repo,file_sha256,line_number,reason_code,retry_ref) VALUES(?,?,?,?,?,?)",
                                     (row.input_sha256, repo, expected_sha256, row.line_number, row.reason_code, row.retry_ref))
                    quarantined += cur.rowcount
                    continue
                cur = db.execute("""INSERT OR IGNORE INTO sources
                    (schema_name,schema_version,repo,outcome_id,canonical_sha256,input_sha256,line_number,
                     outcome,supersedes_outcome_id,workflow_run_id,work_id,policy_version,effective_policy_hash)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (row.schema, row.schema_version, row.repo, row.outcome_id, row.canonical_sha256,
                     row.input_sha256, row.line_number, row.record["outcome"], row.record.get("supersedes_outcome_id"),
                     row.record["workflow_run_id"], row.record["work_id"], row.policy_version, row.effective_policy_hash))
                inserted += cur.rowcount
                duplicates += 1 - cur.rowcount
                locator_key = (row.schema, row.repo, row.outcome_id)
                affected.add(locator_key)
                sid = db.execute("SELECT source_id FROM sources WHERE schema_name=? AND repo=? AND outcome_id=? AND canonical_sha256=?",
                                 (*locator_key, row.canonical_sha256)).fetchone()[0]
                # Binding history stores only the safe proposal. Raw supplements are never persisted.
                evidence_items = supplements.get(row.outcome_id, {})
                if isinstance(evidence_items, dict): evidence_items = [evidence_items] if evidence_items else []
                if not isinstance(evidence_items, (list, tuple)) or any(not isinstance(item, dict) for item in evidence_items):
                    raise ValueError("each evidence supplement must be an object or array of objects")
                evidence_digests = sorted({_hash(item) for item in evidence_items})
                evidence = {}
                conflicted_fields = set()
                for item in evidence_items:
                    for key, value in item.items():
                        if key in evidence and _json(evidence[key]) != _json(value):
                            conflicted_fields.add(key)
                        elif key not in conflicted_fields:
                            evidence[key] = value
                for key in conflicted_fields:
                    evidence.pop(key, None)
                if conflicted_fields:
                    proposal = bind_outcome(row, {})
                    proposal["status"] = "unbound"
                    proposal["reason_codes"] = ["conflicting_evidence_supplements"]
                    proposal["candidate_count"] = 0
                    proposal["missing_fields"] = []
                    proposal["decision"] = "no_op"
                    proposal["evidence_sha256"] = evidence_digests
                    proposal["binding_id"] = _hash({"source": proposal["source"], "evidence": evidence_digests,
                                                     "status": proposal["status"], "trust_source": proposal["trust_source"],
                                                     "fingerprint": proposal["config_fingerprint"]})
                else:
                    proposal = bind_outcome(row, evidence)
                    proposal["evidence_sha256"] = evidence_digests
                    proposal["binding_id"] = _hash({"source": proposal["source"], "evidence": evidence_digests,
                                                     "status": proposal["status"], "trust_source": proposal["trust_source"],
                                                     "fingerprint": proposal["config_fingerprint"]})
                fingerprint = row.effective_policy_hash
                event_key = _hash({"locator": locator_key, "canonical_sha256": row.canonical_sha256,
                                   "evidence_sha256": evidence_digests, "rules": "hippo/outcome-binding/v1",
                                   "effective_policy_hash": fingerprint})
                payload = {"event_key": event_key, "locator": {"schema":row.schema,"repo":row.repo,"outcome_id":row.outcome_id},
                           "canonical_sha256":row.canonical_sha256,"evidence_sha256":evidence_digests,
                           "rules":"hippo/outcome-binding/v1","effective_policy_hash":fingerprint,
                           "proposal":proposal}
                db.execute("INSERT OR IGNORE INTO events(source_id,event_type,payload_json) VALUES(?,?,?)",
                           (sid, "binding", _json(payload)))

                pred = row.record.get("supersedes_outcome_id")
                found = 0
                predecessor_ready = False
                if row.record["outcome"] == "rolled_back" and not pred:
                    db.execute("INSERT OR IGNORE INTO events(source_id,event_type,payload_json) VALUES(?,?,?)",
                               (sid, "invalid_relation", _json({"reason": "rolled_back_missing_predecessor"})))
                elif pred:
                    found = db.execute("SELECT count(DISTINCT canonical_sha256) FROM sources WHERE schema_name=? AND repo=? AND outcome_id=?",
                                       (row.schema, row.repo, pred)).fetchone()[0]
                    predecessor = db.execute("SELECT source_id,supersedes_outcome_id,outcome FROM sources WHERE schema_name=? AND repo=? AND outcome_id=?", (row.schema,row.repo,pred)).fetchall()
                    predecessor_ready = len(predecessor) == 1 and (
                        (predecessor[0][1] is None and predecessor[0][2] != "rolled_back") or
                        db.execute("SELECT 1 FROM events WHERE source_id=? AND event_type='predecessor_resolved'", (predecessor[0][0],)).fetchone() is not None)
                    # A locally resolved parent is not usable while any ancestor is pending or conflicted.
                    ancestor_id = pred
                    seen_ancestors = set()
                    while predecessor_ready and ancestor_id and ancestor_id not in seen_ancestors:
                        seen_ancestors.add(ancestor_id)
                        ancestors = db.execute("SELECT source_id,supersedes_outcome_id FROM sources WHERE schema_name=? AND repo=? AND outcome_id=?", (row.schema,row.repo,ancestor_id)).fetchall()
                        if len(ancestors) != 1:
                            predecessor_ready = False
                            break
                        ancestor_source, next_ancestor = ancestors[0]
                        bad_event = db.execute("SELECT 1 FROM events WHERE source_id=? AND event_type IN ('invalid_relation','conflict_content','conflict_fork') LIMIT 1", (ancestor_source,)).fetchone()
                        unresolved = db.execute("SELECT 1 FROM events WHERE source_id=? AND event_type='pending_predecessor'", (ancestor_source,)).fetchone() and not db.execute("SELECT 1 FROM events WHERE source_id=? AND event_type='predecessor_resolved'", (ancestor_source,)).fetchone()
                        if bad_event or unresolved:
                            predecessor_ready = False
                            break
                        ancestor_id = next_ancestor
                    if pred != row.outcome_id and found == 1 and predecessor_ready:
                        # A previously pending successor is unlocked only by explicitly selecting it again.
                        db.execute("INSERT OR IGNORE INTO events(source_id,event_type,payload_json) VALUES(?,?,?)",
                                   (sid, "predecessor_resolved", _json({"predecessor": pred})))
                    else:
                        reason = "self_reference" if pred == row.outcome_id else "predecessor_missing_or_conflicted"
                        db.execute("INSERT OR IGNORE INTO events(source_id,event_type,payload_json) VALUES(?,?,?)",
                                   (sid, "pending_predecessor", _json({"reason": reason, "predecessor": pred})))
                relation_pending = bool(pred and (pred == row.outcome_id or found != 1 or not predecessor_ready))
                relation_invalid = row.record["outcome"] == "rolled_back" and not pred
                if not relation_pending and not relation_invalid:
                    valid += cur.rowcount

            # Add immutable conflict events for all content variants and all fork participants.
            for schema, rp, oid in db.execute("SELECT schema_name,repo,outcome_id FROM sources GROUP BY schema_name,repo,outcome_id HAVING count(DISTINCT canonical_sha256)>1"):
                variants = db.execute("SELECT source_id,canonical_sha256 FROM sources WHERE schema_name=? AND repo=? AND outcome_id=?", (schema,rp,oid)).fetchall()
                payload = _json({"schema":schema,"repo":rp,"outcome_id":oid,"canonical_sha256":sorted(v[1] for v in variants)})
                for sid, _ in variants:
                    db.execute("INSERT OR IGNORE INTO events(source_id,event_type,payload_json) VALUES(?,?,?)", (sid,"conflict_content",payload))
            forks = db.execute("""SELECT schema_name,repo,supersedes_outcome_id FROM sources
                WHERE supersedes_outcome_id IS NOT NULL GROUP BY schema_name,repo,supersedes_outcome_id
                HAVING count(DISTINCT outcome_id)>1""").fetchall()
            for schema, rp, pred in forks:
                participants = db.execute("SELECT source_id,outcome_id FROM sources WHERE schema_name=? AND repo=? AND (outcome_id=? OR supersedes_outcome_id=?)", (schema,rp,pred,pred)).fetchall()
                payload = _json({"schema":schema,"repo":rp,"predecessor":pred,"successors":sorted({x[1] for x in participants if x[1] != pred})})
                for sid, _ in participants:
                    db.execute("INSERT OR IGNORE INTO events(source_id,event_type,payload_json) VALUES(?,?,?)", (sid,"conflict_fork",payload))

            if outcome_id is None:
                db.executemany("INSERT OR IGNORE INTO processed_lines(input_sha256,repo,line_number) VALUES(?,?,?)",
                               ((expected_sha256,repo,r.line_number) for r in selected))
                cp = db.execute("SELECT last_contiguous_line FROM checkpoints WHERE input_sha256=? AND repo=?", (expected_sha256,repo)).fetchone()
                last = cp[0] if cp else 0
                while db.execute("SELECT 1 FROM processed_lines WHERE input_sha256=? AND repo=? AND line_number=?", (expected_sha256,repo,last+1)).fetchone():
                    last += 1
                db.execute("INSERT INTO checkpoints VALUES(?,?,?) ON CONFLICT(input_sha256,repo) DO UPDATE SET last_contiguous_line=max(last_contiguous_line,excluded.last_contiguous_line)", (expected_sha256,repo,last))
            if before_commit:
                before_commit()
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

        report = self.show(repo=repo)
        # Per-call counters are based only on selected rows; old ledger conflicts are not counted as input.
        selected_keys = {(r.schema, r.repo, r.outcome_id) for r in selected if not isinstance(r, ImportIssue)}
        selected_sources = {(r.schema, r.repo, r.outcome_id, r.canonical_sha256) for r in selected if not isinstance(r, ImportIssue)}
        call_conflicts = sum(1 for c in report["conflict_details"] if (c.get("schema"),c.get("repo"),c.get("outcome_id")) in selected_keys
                             or c.get("predecessor_key") in selected_keys
                             or any((c.get("schema"),c.get("repo"),successor) in selected_keys for successor in c.get("successors", [])))
        valid_sources = {(r["schema"],r["repo"],r["outcome_id"],r["canonical_sha256"]) for r in report["valid"]}
        pending_keys = {(p.get("repo"),p.get("outcome_id")) for p in report["pending"]}
        valid_batch = sum(1 for key in selected_sources if key in valid_sources and (key[1],key[2]) not in pending_keys)
        selected_binding_keys = {(r.repo,r.outcome_id,r.canonical_sha256) for r in selected if not isinstance(r, ImportIssue)}
        latest = [b for b in report["bindings"] if (b.get("source",{}).get("repo"),b.get("source",{}).get("outcome_id"),b.get("source",{}).get("canonical_sha256")) in selected_binding_keys]
        return {"total_input":len(selected), "valid":valid_batch, "inserted":inserted, "duplicates":duplicates,
                "conflicts":call_conflicts, "quarantined":sum(isinstance(r, ImportIssue) for r in selected),
                "bindable":sum(b.get("status")=="bound" for b in latest),
                "ambiguous":sum(b.get("status")=="partial" for b in latest)}

    def show(self, *, repo=None):
        uri = self.db_path.resolve().as_uri() + "?mode=ro"
        db = sqlite3.connect(uri, uri=True)
        db.row_factory = sqlite3.Row
        try:
            where = " WHERE repo=?" if repo else ""
            params = (repo,) if repo else ()
            sources = [dict(r) for r in db.execute("""SELECT source_id,schema_name AS schema,schema_version,repo,outcome_id,
                canonical_sha256,input_sha256,line_number,outcome,supersedes_outcome_id,workflow_run_id,work_id,
                policy_version,effective_policy_hash FROM sources""" + where + " ORDER BY repo,outcome_id,canonical_sha256", params)]
            events = [dict(r) for r in db.execute("SELECT e.event_id,e.source_id,s.repo,s.outcome_id,e.event_type,e.payload_json FROM events e JOIN sources s USING(source_id)" + (" WHERE s.repo=?" if repo else "") + " ORDER BY e.event_id", params)]
            by_id = {s["source_id"]: s for s in sources}
            histories = []
            latest_by_source = {}
            for event in events:
                try:
                    payload = json.loads(event["payload_json"])
                except (ValueError, TypeError):
                    payload = {}
                item = {"source_id":event["source_id"],"repo":event["repo"],"outcome_id":event["outcome_id"],"event_type":event["event_type"],"payload":payload}
                histories.append(item)
                if event["event_type"] == "binding":
                    latest_by_source[event["source_id"]] = payload.get("proposal", {})

            variants = {}
            children = {}
            for s in sources:
                key=(s["schema"],s["repo"],s["outcome_id"])
                variants.setdefault(key,[]).append(s)
                pred=s["supersedes_outcome_id"]
                if pred:
                    children.setdefault((s["schema"],s["repo"],pred),set()).add(key)
            blocked=set()
            chain_faults=set()
            pending=[]
            conflict_details=[]
            for key, group in variants.items():
                if len({x["canonical_sha256"] for x in group}) > 1:
                    blocked.add(key); chain_faults.add(key)
                    conflict_details.append({"type":"content","schema":key[0],"repo":key[1],"outcome_id":key[2],"variants":len(group)})
            for parent, childkeys in children.items():
                if len(childkeys)>1:
                    blocked.add(parent); chain_faults.add(parent)
                    conflict_details.append({"type":"fork","schema":parent[0],"repo":parent[1],"outcome_id":parent[2],"predecessor_key":parent,"successors":sorted(k[2] for k in childkeys)})
                    blocked.update(childkeys); chain_faults.update(childkeys)
            events_by_source={}
            for e in events: events_by_source.setdefault(e["source_id"],set()).add(e["event_type"])
            for s in sources:
                key=(s["schema"],s["repo"],s["outcome_id"])
                if s["outcome"] == "rolled_back" and not s["supersedes_outcome_id"]:
                    blocked.add(key); chain_faults.add(key); pending.append({"repo":s["repo"],"outcome_id":s["outcome_id"],"reason":"rolled_back_missing_predecessor"})
                pred=s["supersedes_outcome_id"]
                if pred:
                    pkey=(s["schema"],s["repo"],pred)
                    if pred == s["outcome_id"]:
                        blocked.add(key); chain_faults.add(key); pending.append({"repo":s["repo"],"outcome_id":s["outcome_id"],"reason":"self_reference"})
                    elif pkey not in variants or "predecessor_resolved" not in events_by_source.get(s["source_id"],set()):
                        blocked.add(key); pending.append({"repo":s["repo"],"outcome_id":s["outcome_id"],"reason":"predecessor_waiting_for_replay"})

            # Pending ancestors block descendants forward, while leaving valid ancestors intact.
            changed=True
            while changed:
                changed=False
                for parent, childkeys in children.items():
                    for child in childkeys:
                        if parent in blocked and child not in blocked:
                            blocked.add(child); changed=True
                            pending.append({"repo":child[1],"outcome_id":child[2],"reason":"predecessor_waiting_for_replay"})

            # Detect cycles in the single-predecessor graph.
            for start in variants:
                path=[]; positions={}; cur=start
                while cur in variants:
                    if cur in positions:
                        cycle=path[positions[cur]:]; blocked.update(cycle); chain_faults.update(cycle); break
                    positions[cur]=len(path); path.append(cur)
                    pred=variants[cur][0]["supersedes_outcome_id"]
                    if not pred: break
                    cur=(cur[0],cur[1],pred)
            # Any content/fork/relation problem pauses its entire connected chain.
            changed=True
            while changed:
                changed=False
                for parent, childkeys in children.items():
                    connected={parent,*childkeys}
                    if chain_faults.intersection(connected) and not (connected.issubset(blocked) and connected.issubset(chain_faults)):
                        blocked.update(connected); chain_faults.update(connected); changed=True
            valid=[]
            for key, group in variants.items():
                if key not in blocked:
                    valid.extend(group)
            valid_keys={(x["schema"],x["repo"],x["outcome_id"]) for x in valid}
            effective=[s for s in valid if not children.get((s["schema"],s["repo"],s["outcome_id"]),set()).intersection(valid_keys)]
            bindings=[]
            for sid, proposal in latest_by_source.items():
                if sid in by_id:
                    bindings.append(proposal)
            conflict_count=len(conflict_details)
            quarantine=[dict(r) for r in db.execute("SELECT input_sha256,repo,file_sha256,line_number,reason_code,retry_ref FROM quarantine" + (" WHERE repo=?" if repo else "") + " ORDER BY file_sha256,line_number", params)]
            checkpoints=[dict(r) for r in db.execute("SELECT input_sha256,repo,last_contiguous_line FROM checkpoints" + (" WHERE repo=?" if repo else "") + " ORDER BY repo,input_sha256", params)]
            relations=[{"repo":s["repo"],"outcome_id":s["outcome_id"],"supersedes_outcome_id":s["supersedes_outcome_id"]} for s in sources if s["supersedes_outcome_id"]]
            return {"sources":sources,"valid":valid,"effective":effective,"bindings":bindings,"relations":relations,
                    "ambiguity":[b for b in bindings if b.get("status")=="partial"],"conflicts":conflict_count,
                    "conflict_details":conflict_details,"quarantine":quarantine,"quarantined":len(quarantine),
                    "pending":pending,"history":histories,"checkpoints":checkpoints}
        finally:
            db.close()
