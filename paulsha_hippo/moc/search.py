# paulshaclaw/memory/moc/search.py
from __future__ import annotations

import fcntl
import json
import logging
import os
import secrets
import sqlite3
import shutil
import hashlib
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from itertools import islice
from pathlib import Path
from typing import Iterator

from .. import instruction_corpus
from ..atomizer.publication import committed_publication_ids
from ..importer.config import default_projects_path, load_projects_config
from ..ledger import lifecycle
from ..ledger import retrieval_set
from ..ledger import usage as usage_ledger
from ..noise import classify_noise, pool_exclude_reason
from ..retrieval import to_fts_query
from .. import cjk_terms
from . import fm_cache, frontmatter_io as fio

INDEX_WRITE_BATCH_SIZE = 100
LOGGER = logging.getLogger("paulsha_hippo.moc.search")

# 跨批次契約 #6：build_index() 回傳 dict 的六個 coverage 鍵。
COVERAGE_KEYS = ("scanned", "invalid_frontmatter", "pool_excluded",
                 "noise_excluded", "eligible", "indexed")
CJK_REVISION = cjk_terms.REVISION
CJK_SNAPSHOT_NAME = "retrieval.cjk-experiment.db"


def _cjk_terms(text: str) -> list[str]:
    """Compatibility wrapper for the canonical cjk-bigram-v1 document encoder."""
    return cjk_terms.document_terms(text)


def _cjk_query(raw: str) -> tuple[str, str | None]:
    compiled = cjk_terms.compile_query(cjk_terms.raw_query(raw))
    reasons = {"char_limit": "query_character_limit", "phrase_limit": "query_phrase_limit"}
    return compiled.phrase_match, reasons.get(compiled.fallback_reason)


def cjk_snapshot_path(memory_root: Path) -> Path:
    return memory_root / "runtime" / "indexes" / CJK_SNAPSHOT_NAME


def _original_experiment_route(conn: sqlite3.Connection, raw: str, project: str | None,
                               boosts: dict[str, float] | None, boost_mode: str) -> list[dict[str, object]]:
    """Run the legacy MATCH route on the selected DB with experiment score controls."""
    match = to_fts_query(raw)
    if not match:
        return []
    columns = {row[1] for row in conn.execute("PRAGMA table_info(slice_meta)")}
    read_count = "m.read_count" if "read_count" in columns else "0"
    sql = (f"SELECT f.slice_id,bm25(slices_fts),m.link_weight,{read_count} "
           "FROM slices_fts f JOIN slice_meta m ON m.slice_id=f.slice_id "
           "WHERE slices_fts MATCH ? AND m.active=1")
    params: list[object] = [match]
    if project:
        sql += " AND m.project=?"; params.append(project)
    rows = conn.execute(sql, params).fetchall()
    def adjusted(row: tuple) -> float:
        if boost_mode == "unboosted":
            return row[1]
        return row[1] - 0.1 * (row[2] or 0) - usage_ledger.usage_boost(row[3] or 0) - float((boosts or {}).get(row[0], 0.0))
    rows.sort(key=lambda row: (adjusted(row), row[1], row[0]))
    return [{"slice_id": row[0], "rank": rank, "bm25": row[1], "adjusted_score": adjusted(row)}
            for rank, row in enumerate(rows[:12], 1)]


def _fuse_experiment_routes(original: list[dict[str, object]],
                            derived: list[dict[str, object]]) -> list[dict[str, object]]:
    """Fuse two independently ranked routes with deterministic RRF tie breaks."""
    positions: dict[str, dict[str, tuple[int, float]]] = {}
    for name, items in (("original", original), ("derived", derived)):
        for item in items:
            positions.setdefault(str(item["slice_id"]), {})[name] = (int(item["rank"]), float(item["bm25"]))
    ranked = sorted(positions, key=lambda sid: (
        -sum(1 / (60 + value[0]) for value in positions[sid].values()),
        positions[sid].get("original", (float("inf"), 0))[0],
        positions[sid].get("derived", (float("inf"), 0))[0], sid))
    return [{"slice_id": sid,
             "fusion_score": sum(1 / (60 + value[0]) for value in positions[sid].values()),
             "original_rank": positions[sid].get("original", (None, None))[0],
             "original_bm25": positions[sid].get("original", (None, None))[1],
             "derived_rank": positions[sid].get("derived", (None, None))[0],
             "derived_bm25": positions[sid].get("derived", (None, None))[1]}
            for sid in ranked[:12]]


def build_cjk_snapshot(memory_root: Path) -> dict[str, object]:
    """Create an opt-in derived snapshot under the shared index writer lock."""
    source = index_path(memory_root)
    target = cjk_snapshot_path(memory_root)
    if not source.exists():
        raise SearchIndexError("search index not built")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = _unique_tmp(target)
    try:
      with _index_write_lock(memory_root):
        shutil.copyfile(source, tmp)
        conn = sqlite3.connect(tmp)
        try:
            conn.execute("CREATE VIRTUAL TABLE cjk_fts USING fts5(slice_id UNINDEXED, terms)")
            rows = conn.execute("SELECT slice_id,title,tags,body FROM slices_fts ORDER BY rowid").fetchall()
            expected = conn.execute("SELECT slice_id FROM slice_meta ORDER BY slice_id").fetchall()
            actual = sorted((row[0],) for row in rows)
            if actual != expected:
                raise SearchIndexError("CJK snapshot source rows do not match slice metadata")
            for sid, title, tags, body in rows:
                text = "\n".join((title or "", tags or "", body or ""))
                conn.execute("INSERT INTO cjk_fts VALUES (?,?)", (sid, " ".join(cjk_terms.document_terms(text))))
            conn.execute("CREATE TABLE cjk_meta (revision TEXT, coverage INTEGER, compiler_sha256 TEXT)")
            compiler_hash = hashlib.sha256((cjk_terms.document_terms.__code__.co_code + cjk_terms.compile_query.__code__.co_code)).hexdigest()
            conn.execute("INSERT INTO cjk_meta VALUES (?,?,?)", (CJK_REVISION, len(rows), compiler_hash))
            conn.commit()
            indexed = conn.execute("SELECT slice_id FROM cjk_fts ORDER BY slice_id").fetchall()
            if indexed != expected:
                raise SearchIndexError("CJK snapshot row coverage mismatch")
        finally:
            conn.close()
        os.replace(tmp, target)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    return {"path": str(target), "revision": CJK_REVISION, "coverage": len(rows)}


def search_experiment(memory_root: Path | sqlite3.Connection, raw: str, *, project: str | None,
                      revision: str = CJK_REVISION,
                      boosts: dict[str, float] | None = None,
                      boost_mode: str = "boosted") -> dict[str, object]:
    """Offline-only dual-route ranking. Fused scores are never exposed as BM25."""
    if boost_mode not in {"boosted", "unboosted"}:
        raise ValueError("boost_mode must be 'boosted' or 'unboosted'")
    owns_conn = not isinstance(memory_root, sqlite3.Connection)
    path = cjk_snapshot_path(memory_root) if owns_conn else None
    def fallback(reason: str) -> dict[str, object]:
        fallback_conn = None
        try:
            if owns_conn:
                fallback_path = path if path is not None and path.exists() else index_path(memory_root)
                if fallback_path.exists():
                    fallback_conn = sqlite3.connect(fallback_path)
                    original = _original_experiment_route(fallback_conn, raw, project, boosts, boost_mode)
                else:
                    original = []
            else:
                original = _original_experiment_route(memory_root, raw, project, boosts, boost_mode)
        except (SearchIndexError, sqlite3.DatabaseError):
            original = []
        finally:
            if fallback_conn is not None:
                fallback_conn.close()
        return {"revision": revision, "degradation_reason": reason, "fallback": "A-prime",
                "original": original, "derived": [], "candidates": original}
    if revision != CJK_REVISION:
        return fallback("revision_mismatch")
    if owns_conn and not path.exists():
        return fallback("snapshot_missing")
    compiled = cjk_terms.compile_query(cjk_terms.raw_query(raw))
    legacy_q = compiled.original_match
    cjk_q = compiled.phrase_match
    degradation = {"char_limit": "query_character_limit", "phrase_limit": "query_phrase_limit"}.get(compiled.fallback_reason)
    if degradation:
        return fallback(degradation)
    conn = sqlite3.connect(path) if owns_conn else memory_root
    try:
        meta = conn.execute("SELECT revision,coverage,compiler_sha256 FROM cjk_meta").fetchone()
        total = conn.execute("SELECT COUNT(*) FROM cjk_fts").fetchone()[0]
        indexed_ids = conn.execute("SELECT slice_id FROM cjk_fts ORDER BY slice_id").fetchall()
        eligible_ids = conn.execute("SELECT slice_id FROM slice_meta ORDER BY slice_id").fetchall()
        compiler_hash = hashlib.sha256(cjk_terms.document_terms.__code__.co_code + cjk_terms.compile_query.__code__.co_code).hexdigest()
        if meta is None:
            degradation = "metadata_missing"
        elif meta[0] != revision:
            degradation = "revision_mismatch"
        elif meta[1] != total:
            degradation = "coverage_mismatch"
        elif indexed_ids != eligible_ids:
            degradation = "row_mismatch"
        elif meta[2] != compiler_hash:
            degradation = "compiler_mismatch"
        if degradation:
            if owns_conn:
                conn.close()
            return fallback(degradation)
        def route(table: str, query: str) -> list[dict[str, object]]:
            if not query:
                return []
            columns = {r[1] for r in conn.execute("PRAGMA table_info(slice_meta)")}
            usage_select = ",m.read_count" if "read_count" in columns else ",0"
            sql = (f"SELECT f.slice_id,bm25({table}),m.link_weight{usage_select} FROM {table} f "
                   "JOIN slice_meta m ON m.slice_id=f.slice_id WHERE " + table + " MATCH ?")
            params: list[object] = [query]
            if project:
                sql += " AND m.project=?"; params.append(project)
            sql += " AND m.active=1"
            rows = conn.execute(sql, params).fetchall()
            def adjusted(row: tuple) -> float:
                if boost_mode == "unboosted":
                    return row[1]
                usage = usage_ledger.usage_boost(row[3] or 0)
                return row[1] - 0.1 * (row[2] or 0) - usage - float((boosts or {}).get(row[0], 0.0))
            rows.sort(key=lambda row: (adjusted(row), row[1], row[0]))
            return [{"slice_id": row[0], "rank": rank, "bm25": row[1], "adjusted_score": adjusted(row)}
                    for rank, row in enumerate(rows[:12], 1)]
        original = route("slices_fts", legacy_q)
        derived = route("cjk_fts", cjk_q)
        if not derived:
            return {"revision": revision, "degradation_reason": None, "original": original,
                    "derived": [], "candidates": original}
        candidates = _fuse_experiment_routes(original, derived)
        return {"revision": revision, "degradation_reason": None, "original": original,
                "derived": derived, "candidates": candidates}
    except sqlite3.DatabaseError as exc:
        return fallback(f"derived_index_invalid:{type(exc).__name__}")
    finally:
        if owns_conn:
            conn.close()


@dataclass
class ProjectIndexStats:
    indexed: int = 0
    excluded: int = 0

    @property
    def exclude_rate(self) -> float:
        total = self.indexed + self.excluded
        if total == 0:
            return 0.0
        return self.excluded / total


class SearchIndexError(Exception):
    """Raised when the search index is missing or unusable."""


def index_path(memory_root: Path) -> Path:
    return memory_root / "runtime" / "indexes" / "retrieval.db"


def coverage_path(memory_root: Path) -> Path:
    """索引成功發布後派生的六欄 coverage JSON（便利輸出）。

    權威 coverage 存於 retrieval.db 內的 ``coverage`` 表（read_coverage()），
    與索引由同一次 os.replace 原子發布；本檔為發布後的派生輸出，衍生失敗
    只記 warning、可能 stale——讀取端（cli.run_index_verify）以 DB 為準，
    僅對沒有 coverage 表的舊版 DB 退回讀本檔。
    """
    return memory_root / "runtime" / "indexes" / "retrieval.coverage.json"


def index_lock_path(memory_root: Path) -> Path:
    """所有 index writer 共用的互斥鎖檔（build_index 全程持有）。"""
    return memory_root / "runtime" / "locks" / "index-rebuild.lock"


def _project_roots(memory_root: Path) -> dict[str, tuple[str, ...]]:
    config = load_projects_config(default_projects_path(memory_root))
    return {project.slug: project.roots for project in config.projects}


@contextmanager
def _index_write_lock(memory_root: Path) -> "Iterator[None]":
    """阻塞式 flock：序列化所有 build_index writer。

    global dream lock（PR-A 契約 #3，dream run 入口）擋不住 prune-noise 等
    在 dream 入口外直接呼叫 run_moc 的重建路徑；互斥必須落在所有 writer
    共用的最低層——本函式由 build_index 全程持有（掃描→temp DB（含
    coverage 表）→單次 atomic replace 為單一 critical section，索引與
    coverage 永遠成對；coverage JSON 為發布後派生輸出）。
    持鎖進程死亡時 kernel 自動釋放 flock，不會殘留死鎖。
    """
    lock_path = index_lock_path(memory_root)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+", encoding="utf-8") as lock_handle:
        try:
            fcntl.flock(lock_handle, fcntl.LOCK_EX)
            yield
        finally:
            fcntl.flock(lock_handle, fcntl.LOCK_UN)


def _unique_tmp(target: Path) -> Path:
    """per-invocation 唯一暫存路徑（與 target 同目錄，供 atomic os.replace）。

    固定暫存名（如 ``retrieval.db.tmp``）會讓交錯的兩個 writer 互相
    unlink 對方仍開啟的 inode，隨後的 os.replace 把對方未完成的半成品
    發布成正式檔——唯一路徑讓每個 writer 只可能發布自己寫完的完整檔，
    也是鎖被外力破壞（鎖檔遭刪）時的第二層防線。
    """
    return target.with_name(f"{target.name}.{os.getpid()}-{secrets.token_hex(4)}.tmp")


def _write_coverage(memory_root: Path, coverage: dict[str, object]) -> None:
    """派生 coverage JSON（成功發布後的便利輸出；權威版在 DB coverage 表）。"""
    cov_path = coverage_path(memory_root)
    tmp = _unique_tmp(cov_path)
    try:
        tmp.write_text(
            json.dumps(coverage, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(tmp, cov_path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def _persist_coverage_table(conn: sqlite3.Connection,
                            coverage: dict[str, object]) -> None:
    """coverage 併入 temp DB 的 ``coverage`` 表（單一 JSON payload 列）。

    必須在 os.replace **之前**執行：索引與 coverage 由同一次 replace 原子
    發布，這裡任何失敗都留在 temp 檔內、舊 DB 與舊 coverage 完整保留——
    關閉「replace 已換新 DB、coverage 尚未落盤」的半發布視窗。
    """
    conn.execute("CREATE TABLE coverage (payload TEXT NOT NULL)")
    conn.execute("INSERT INTO coverage VALUES (?)",
                 (json.dumps(coverage, ensure_ascii=False, sort_keys=True),))


def read_coverage(memory_root: Path) -> "dict[str, object] | None":
    """讀已發布索引 DB 內的六欄 coverage（權威來源；與索引同次 replace 發布）。

    回傳 None 表示不可得：索引不存在、DB 無 coverage 表（本表出現前的
    舊版 DB）或 payload 不可解析——讀取端自行決定 fallback（派生 JSON）
    或回報缺失。
    """
    path = index_path(memory_root)
    if not path.exists():
        return None
    conn = sqlite3.connect(path)
    try:
        row = conn.execute("SELECT payload FROM coverage").fetchone()
    except sqlite3.DatabaseError:
        return None
    finally:
        conn.close()
    if row is None:
        return None
    try:
        payload = json.loads(row[0])
    except ValueError:
        return None
    return payload if isinstance(payload, dict) else None


def _tags_fts_text(tags: object) -> "str | None":
    """tags 正規化成 FTS 欄位文字；錯型回 None（→ invalid_frontmatter）。

    嚴格驗證：缺欄／null → ""；全字串元素的 list → join；其他一律錯型
    （非 list、或 list 內含非字串元素，如合法 YAML 的 ``tags: [1]``）。
    舊實作直接 ``" ".join(list)`` 且只檢查 isinstance(list)——單一
    ``tags: [1]`` 毒 slice 就 TypeError 炸掉整批 build_index：健康 slices
    不被發布、已有舊 DB 時持續提供 stale index（#16 同類失效鏈）。
    census._census_tags_invalid 為本規則的對賬雙寫版（兩邊必須同步改）。
    """
    if tags is None:
        return ""
    if isinstance(tags, list) and all(isinstance(tag, str) for tag in tags):
        return " ".join(tags)
    return None


def build_index(
    memory_root: Path,
    link_weights: dict[str, int],
    doc_corpus: "object | None" = None,
    *,
    usage_now: "datetime | None" = None,
    usage_window_days: int = usage_ledger.USAGE_BOOST_WINDOW_DAYS,
    cjk_experiment: bool = False,
) -> dict[str, object]:
    """建 retrieval index（temp DB + atomic replace）並回傳 coverage 報表。

    回傳 dict（跨批次契約 #6）：六欄 ``scanned / invalid_frontmatter /
    pool_excluded / noise_excluded / eligible / indexed``（excluded 兩欄為
    {reason: count}），外加 repo 內部鍵 ``per_project``（exclude-rate 觀測）
    與 ``warnings``。同一份六欄 coverage 先寫進 temp DB 的 ``coverage`` 表、
    與索引由**單次** os.replace 原子發布（read_coverage() 為 `hippo index
    verify` 三方對賬的權威來源，census.py）；發布成功後另派生
    ``coverage_path()`` JSON，衍生失敗僅記 warning、不影響已發布的索引。

    掃描檔案唯一去向（census._fate 以刻意雙寫的獨立規則對齊——分支順序與
    reason 字串一字不差；規則有意圖內變更時兩邊必須同步改，見 census.py
    模組 docstring）：讀檔失敗/壞 frontmatter
    → invalid_frontmatter；memory_layer != knowledge →
    pool_excluded[non-knowledge-layer:<layer>]；缺 slice_id →
    invalid_frontmatter；tags 錯型（非 list[str]，如 ``tags: [1]``）→
    invalid_frontmatter（記路徑 warning；_tags_fts_text 嚴格驗證）；
    pool_exclude_reason → pool_excluded[<reason>]；
    classify_noise → noise_excluded[<reason>]；slice_id 已被本輪較早的
    eligible 檔佔用（naming dedup fail-soft 後磁碟殘留重複）→
    pool_excluded[duplicate-slice-id-on-disk]（先到先贏，fail-soft 記
    warning，不中止整批；census 的鏡像規則在 reconcile_index 迴圈）；
    其餘 eligible（=實際入索引）。整段逐檔分類＋row 正規化包在 per-slice
    例外邊界內：任何非預期失敗只犧牲該檔（invalid_frontmatter + 路徑
    warning），單一毒 slice 不得中止整批、其餘健康 slices 照常發布。

    並發安全：全程持 ``index_lock_path()`` 阻塞式 flock 序列化所有 writer
    （dream 與其他任意呼叫路徑），temp DB 與 coverage 皆用
    per-invocation 唯一暫存路徑 + atomic replace——讀者（search()）永遠
    只看到完整舊版或完整新版索引。
    """
    effective_usage_now = usage_now or datetime.now(timezone.utc)
    with _index_write_lock(memory_root):
        return _build_index_locked(
            memory_root,
            link_weights,
            doc_corpus,
            usage_now=effective_usage_now,
            usage_window_days=usage_window_days,
            cjk_experiment=cjk_experiment,
        )


def create_slice_tables(conn: sqlite3.Connection) -> None:
    """本機索引與共用筆記的混合索引（``shared_index``）共用同一份 schema。"""
    conn.execute("CREATE VIRTUAL TABLE slices_fts USING fts5("
                 "slice_id UNINDEXED, project, title, tags, body, tokenize='unicode61')")
    # read_count/last_read_at (v5): usage-boost aggregation for search()
    # ranking; NOT NULL DEFAULT 0 / NULL so any row insert without usage
    # data (the common case) is an explicit zero-boost row, and legacy
    # readers of this table via schema introspection can still fall back.
    conn.execute("CREATE TABLE slice_meta (slice_id TEXT PRIMARY KEY, project TEXT, "
                 "captured_at TEXT, active INTEGER, link_weight INTEGER, path TEXT, "
                 "read_count INTEGER NOT NULL DEFAULT 0, last_read_at TEXT)")


def load_note(path: Path) -> "tuple[dict, str]":
    """回傳（frontmatter, 內文）；frontmatter 優先取自本輪 dream 的快取。"""
    text = path.read_text(encoding="utf-8")
    fm = fm_cache.get(path)
    if fm is None:
        return fio.read(text)
    return fm, text[text.index("\n---\n", 3) + 5:]


def _build_index_locked(
    memory_root: Path,
    link_weights: dict[str, int],
    doc_corpus: "object | None",
    *,
    usage_now: datetime,
    usage_window_days: int,
    cjk_experiment: bool = False,
) -> dict[str, object]:
    path = cjk_snapshot_path(memory_root) if cjk_experiment else index_path(memory_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    # 持鎖中無其他活 writer：目錄裡任何 *.tmp 都是 crash 殘留的半成品
    # （含舊版固定名 retrieval.db.tmp），可安全清掉。
    for stale in path.parent.glob("*.tmp"):
        try:
            stale.unlink()
        except OSError:
            pass
    tmp_path = _unique_tmp(path)
    # 先讀 projects.yaml/建語料，全部成功後才開 sqlite 連線——否則 scoping-config
    # 壞掉會洩漏連線（reviewer Important）。
    project_roots = _project_roots(memory_root)
    committed_publications = committed_publication_ids(memory_root)
    corpus_by_project: dict[str, object] = {}
    empty_corpus = instruction_corpus.corpus_for_roots(())
    per_project: dict[str, ProjectIndexStats] = {}
    warnings: list[str] = []
    pool_excluded: dict[str, int] = {}
    noise_excluded: dict[str, int] = {}
    coverage: dict[str, object] = {
        "scanned": 0, "invalid_frontmatter": 0, "pool_excluded": pool_excluded,
        "noise_excluded": noise_excluded, "eligible": 0, "indexed": 0,
    }

    conn = sqlite3.connect(tmp_path)
    try:
        create_slice_tables(conn)
        if cjk_experiment:
            conn.execute("CREATE VIRTUAL TABLE cjk_fts USING fts5(slice_id UNINDEXED, terms)")
        knowledge = memory_root / "knowledge"
        events = lifecycle.read_events(memory_root)
        # v5 requirement #2/#9: read_count/last_read_at per slice, fed from the
        # same identity+window-matched aggregation janitor retention uses
        # (ledger.usage.collect_usage_reads); fail-soft/bounded, read-only.
        usage_reads, _usage_diag, _usage_stats = usage_ledger.collect_usage_reads(
            memory_root, usage_now, window_days=usage_window_days
        )

        def flush_batch(rows: list[tuple[str, str, str, str, str, str, str]]) -> None:
            if not rows:
                return
            active = set(retrieval_set.active_records(
                memory_root, [row[0] for row in rows], events=events))
            conn.executemany(
                "INSERT INTO slices_fts VALUES (?,?,?,?,?)",
                [(sid, project, title, tags, body)
                 for sid, project, title, tags, body, _captured_at, _path in rows],
            )
            conn.executemany(
                "INSERT INTO slice_meta VALUES (?,?,?,?,?,?,?,?)",
                [
                    (sid, project, captured_at, 1 if sid in active else 0,
                     link_weights.get(sid, 0), fpath,
                     usage_reads.get(sid, (0, None))[0],
                     usage_reads.get(sid, (0, None))[1])
                    for sid, project, _title, _tags, _body, captured_at, fpath in rows
                ],
            )
            if cjk_experiment:
                conn.executemany(
                    "INSERT INTO cjk_fts VALUES (?,?)",
                    [(sid, " ".join(cjk_terms.document_terms("\n".join((title, tags, body)))))
                     for sid, _project, title, tags, body, _captured_at, _path in rows],
                )

        def project_corpus(project: str) -> object:
            cached = corpus_by_project.get(project)
            if cached is not None:
                return cached
            if project in project_roots:
                corpus = instruction_corpus.corpus_for_roots(project_roots[project])
            elif doc_corpus is not None and not project_roots:
                corpus = doc_corpus
            else:
                corpus = empty_corpus
            corpus_by_project[project] = corpus
            return corpus

        def classify(fpath: Path) -> "tuple[str, str, str, str, str, str, str] | None":
            """單檔唯一去向（分類＋row 正規化）；非 eligible 記帳後回 None。

            呼叫端包 per-slice 例外邊界：這裡任何非預期 raise 只犧牲該檔。
            記帳（counter 遞增）一律緊貼對應 return——row 正規化先於
            eligible 記帳，任何中途 raise 都不會留下已計數的半途狀態
            （否則 fate 分割總和會失衡、reconcile 誤報）。
            """
            try:
                fm, body = load_note(fpath)
            except (OSError, UnicodeDecodeError) as exc:
                coverage["invalid_frontmatter"] += 1
                warnings.append(f"index: unreadable {fpath.name} ({exc})")
                return None
            if not fm:
                coverage["invalid_frontmatter"] += 1
                return None
            layer = fm.get("memory_layer")
            if layer != "knowledge":
                reason = f"non-knowledge-layer:{layer or 'none'}"
                pool_excluded[reason] = pool_excluded.get(reason, 0) + 1
                return None
            sid = fm.get("slice_id")
            if not sid:
                coverage["invalid_frontmatter"] += 1
                return None
            tags_text = _tags_fts_text(fm.get("tags"))
            if tags_text is None:
                coverage["invalid_frontmatter"] += 1
                warnings.append(
                    f"index: invalid tags type in {fpath.name} "
                    f"(expected list of strings, got {fm.get('tags')!r}); excluded")
                return None
            reason = pool_exclude_reason(fm)
            if reason is not None:
                pool_excluded[reason] = pool_excluded.get(reason, 0) + 1
                return None
            publication_id = fm.get("publication_id")
            if publication_id is not None and str(publication_id) not in committed_publications:
                reason = "publication-pending"
                pool_excluded[reason] = pool_excluded.get(reason, 0) + 1
                return None
            project = str(fm.get("project", ""))
            project_stats = per_project.setdefault(project, ProjectIndexStats())
            verdict = classify_noise(fm, body, doc_corpus=project_corpus(project))
            if verdict.is_noise:
                noise_excluded[verdict.reason] = noise_excluded.get(verdict.reason, 0) + 1
                project_stats.excluded += 1
                return None
            sid_str = str(sid)
            if sid_str in seen_slice_ids:
                # 磁碟上同 slice_id 多檔（naming.reconcile dedup fail-soft
                # 後的合法殘留狀態）：slice_meta 的 PK 會讓 INSERT 丟
                # IntegrityError 炸掉整批、連健康 slices 都退回舊索引。
                # 先到先贏：後到者歸 pool_excluded 記 warning，整批續行。
                reason = "duplicate-slice-id-on-disk"
                pool_excluded[reason] = pool_excluded.get(reason, 0) + 1
                warnings.append(
                    f"index: duplicate slice_id on disk {sid_str}; "
                    f"excluded {fpath.name} (kept first occurrence)")
                return None
            row = (sid_str, project, str(fm.get("title", "")), tags_text,
                   body, str(fm.get("captured_at", "")), str(fpath))
            seen_slice_ids.add(sid_str)
            coverage["eligible"] += 1
            project_stats.indexed += 1
            return row

        rows: list[tuple[str, str, str, str, str, str, str]] = []
        seen_slice_ids: set[str] = set()
        if knowledge.exists():
            for fpath in fm_cache.note_paths(knowledge):
                coverage["scanned"] += 1
                try:
                    row = classify(fpath)
                except Exception as exc:
                    # per-slice 邊界（#16 驗收：單一壞 slice 不中止整批）：
                    # 非預期失敗歸 invalid_frontmatter 記路徑 warning 續行，
                    # 其餘健康 slices 照常發布。
                    coverage["invalid_frontmatter"] += 1
                    warnings.append(f"index: poison slice {fpath.name} skipped ({exc})")
                    continue
                if row is None:
                    continue
                rows.append(row)
                if len(rows) >= INDEX_WRITE_BATCH_SIZE:
                    flush_batch(rows)
                    rows.clear()
        flush_batch(rows)
        for project, project_stats in sorted(per_project.items()):
            if project_stats.exclude_rate <= 0.40:
                continue
            warning = (
                f"search index project {project}: indexed={project_stats.indexed} "
                f"excluded={project_stats.excluded} exclude_rate={project_stats.exclude_rate:.2f}"
            )
            LOGGER.warning(warning)
            warnings.append(warning)
        if cjk_experiment:
            compiler_hash = hashlib.sha256(cjk_terms.document_terms.__code__.co_code + cjk_terms.compile_query.__code__.co_code).hexdigest()
            conn.execute("CREATE TABLE cjk_meta (revision TEXT, coverage INTEGER, compiler_sha256 TEXT)")
            conn.execute("INSERT INTO cjk_meta VALUES (?,?,?)", (CJK_REVISION, coverage["eligible"], compiler_hash))
            source_ids = conn.execute("SELECT slice_id FROM slice_meta ORDER BY slice_id").fetchall()
            cjk_ids = conn.execute("SELECT slice_id FROM cjk_fts ORDER BY slice_id").fetchall()
            if source_ids != cjk_ids:
                raise SearchIndexError("CJK indexed rows do not match eligible slice metadata")
        conn.commit()
        # indexed 從 DB 讀回而非回抄迴圈計數——報表對 DB 的最小自檢
        coverage["indexed"] = conn.execute(
            "SELECT COUNT(*) FROM slice_meta").fetchone()[0]
        # coverage 併入同一顆 temp DB：與索引同一次 os.replace 原子發布。
        # 若 coverage 寫在 replace 之後，寫入失敗（ENOSPC）或程序在兩步間
        # 終止會留下「新 DB＋舊/缺 coverage」且整體回報失敗——違反「建索引
        # 失敗時舊 DB 完整保留」契約（Codex 複驗 blocking）。
        _persist_coverage_table(conn, coverage)
        conn.commit()
    except BaseException:
        conn.close()
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise
    conn.close()
    os.replace(tmp_path, path)  # atomic：索引＋coverage 一次發布，讀者永遠看到完整成對
    if cjk_experiment:
        return {**coverage, "path": str(path), "revision": CJK_REVISION}
    try:
        _write_coverage(memory_root, coverage)  # 派生 JSON；權威版已隨 DB 發布
    except OSError as exc:
        message = (f"index: coverage json derivation failed ({exc}); "
                   "index published, authoritative coverage in retrieval.db")
        LOGGER.warning(message)
        warnings.append(message)
    return {
        **coverage,
        "per_project": {
            project: {"indexed": stats.indexed, "excluded": stats.excluded,
                      "exclude_rate": stats.exclude_rate}
            for project, stats in sorted(per_project.items())
        },
        "warnings": warnings,
    }


def _slice_meta_has_usage_columns(conn: sqlite3.Connection) -> bool:
    """v5 requirement #8: schema-introspection fallback for older ``slice_meta``.

    A DB built before v5 has no ``read_count``/``last_read_at`` columns; rather
    than an in-place migration, ``search()`` detects that via
    ``PRAGMA table_info`` and falls back to the legacy (no-boost) query.
    """
    try:
        columns = conn.execute("PRAGMA table_info(slice_meta)").fetchall()
    except sqlite3.DatabaseError:
        return False
    names = {row[1] for row in columns if len(row) > 1}
    return "read_count" in names and "last_read_at" in names


def _row_read_count(row: tuple) -> int:
    if len(row) <= 8:
        return 0
    value = row[8]
    return value if isinstance(value, int) and value > 0 else 0


def search(memory_root: Path, query: str, *, project: str | None, limit: int,
           include_decayed: bool, shared: bool = False) -> list[dict]:
    """``shared=True`` 且有指定專案時改查混合索引（議題 222）；它不可用時照舊查本機索引。"""
    if shared and project:
        from . import shared_index

        target = shared_index.query_target(memory_root, project)
        if target is not None:
            path, key, shared_root = target
            try:
                return _search_db(path, query, project=key, limit=limit, include_decayed=include_decayed,
                                  shared_root=shared_root)
            except (SearchIndexError, sqlite3.Error):
                pass
    return _search_db(index_path(memory_root), query, project=project, limit=limit,
                      include_decayed=include_decayed)


def _search_db(path: Path, query: str, *, project: str | None, limit: int, include_decayed: bool,
               shared_root: Path | None = None) -> list[dict]:
    if not path.exists():
        raise SearchIndexError("search index not built; run the dream/moc pass first")
    # issue #98：查詢一律經 retrieval.to_fts_query() 淨化後才進 FTS5（單一
    # sanitizer 真理來源，與 hooks shortlist 一致），`word:` 形輸入不再被
    # FTS5 當 column-filter 拋 no such column。不設「已 canonical 形查詢」
    # bypass——shortlist 傳入的 canonical 查詢重 sanitize 為冪等（token 皆已
    # 過濾、OR 為 stopword）。語意成本（刻意接受）：多詞查詢由 FTS5 隱式
    # AND 收斂為 OR-join；stopword／單字元 latin token 被丟棄；sanitize 後
    # 為空（純 stopword／符號）回空 list 而非拋 SQL 錯誤。
    match_query = to_fts_query(query)
    if not match_query:
        return []
    conn = sqlite3.connect(path)
    try:
        has_usage_cols = _slice_meta_has_usage_columns(conn)
        usage_select = ", m.read_count, m.last_read_at" if has_usage_cols else ""
        sql = (f"SELECT f.slice_id, m.project, f.title, bm25(slices_fts) AS bm, "
               f"m.link_weight, m.active, m.path, m.captured_at{usage_select} "
               "FROM slices_fts f JOIN slice_meta m ON m.slice_id = f.slice_id "
               "WHERE slices_fts MATCH ?")
        params: list[object] = [match_query]
        if project:
            sql += " AND m.project = ?"
            params.append(project)
        if not include_decayed:
            sql += " AND m.active = 1"
        rows = conn.execute(sql, params).fetchall()
    except sqlite3.OperationalError as exc:
        raise SearchIndexError(f"search failed: {exc}") from exc
    finally:
        conn.close()
    # rank: lower bm25 is better; add link_weight boost. (recency omitted for determinism in MVP test.)
    # stable key: (adjusted_score, base_score, slice_id) so usage-boost ties
    # break on base_score/slice_id instead of falling back to insertion order.
    #
    # v5 requirement #7: with usage_boost = min(0.04, 0.01*log2(1+read_count))
    # subtracted from the base score, a >0.04 gap between two rows' base
    # scores can never reverse (the boost is capped at 0.04 on each side), so
    # no extra ordering guard is needed beyond the cap itself. When no row in
    # the result set has a positive read_count (including legacy DBs without
    # the usage columns at all), sorting takes the original legacy fast path
    # unchanged instead of computing a boost that would always be zero.
    if not has_usage_cols or not any(_row_read_count(r) > 0 for r in rows):
        # Any result without an effective usage signal follows the original
        # one-key stable sort exactly, including pre-v5 schema fallback.
        ranked = sorted(rows, key=lambda r: r[3] - 0.1 * (r[4] or 0))
    else:
        def _sort_key(row: tuple) -> tuple[float, float, str]:
            bm = row[3]
            base_score = bm - 0.1 * (row[4] or 0)
            boost = usage_ledger.usage_boost(_row_read_count(row))
            return (base_score - boost, base_score, row[0])

        ranked = sorted(rows, key=_sort_key)
    if shared_root is not None:
        # 別台可能在建索引後才撤下筆記，或換成 symlink（索引裡存的都是已解析的路徑）。
        # 逐筆取到湊滿為止，不對全部命中做檢查。
        prefix = f"{shared_root}{os.sep}"
        ranked = islice((r for r in ranked if not r[6].startswith(prefix)
                         or (os.path.isfile(r[6]) and os.path.realpath(r[6]) == r[6])), max(limit, 0))
    else:
        ranked = ranked[:limit]
    return [{"slice_id": r[0], "project": r[1], "title": r[2], "score": r[3], "path": r[6],
              "captured_at": r[7]}
            for r in ranked]
