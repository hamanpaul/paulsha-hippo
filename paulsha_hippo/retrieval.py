# paulshaclaw/memory/retrieval.py
"""Pure retrieval helpers (no IO): FTS query sanitization + shortlist formatting + bounded packing."""
from __future__ import annotations

import json
import os
import re
import select
from pathlib import Path
from typing import Any, Callable, Mapping, NamedTuple, Sequence

# alnum/underscore runs, or contiguous CJK runs
_TOKEN = re.compile(r"[0-9A-Za-z_]+|[一-鿿]+")

ROW_MAX_BYTES = 896
PACK_MAX_BYTES = 3072
WIRE_MAX_BYTES = 4096
GUIDANCE_FALLBACK_TEXT = "需詳細讀取"

_SLICE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")

_NEGATION_RE = re.compile(
    r"(?:"
    r"不可|不得|不能|不要|不應|不會|不是|不適用|禁止|嚴禁|切勿|勿|禁用|停用|"
    r"避免|除非|否則|僅限|只適用|僅適用|只在|除了|排除|未經|不允許|不建議"
    r"|\b(?:"
    r"not|never|none|nothing|neither|nor|without|except|unless|"
    r"only\s+if|only\s+when|do\s+not|don't|does\s+not|doesn't|did\s+not|didn't|"
    r"cannot|can't|must\s+not|mustn't|should\s+not|shouldn't|will\s+not|won't|"
    r"would\s+not|wouldn't|avoid|prohibit|prohibited|forbid|forbidden|"
    r"disallow|disallowed|deprecated|exclude|excluded|no(?!\.)"
    r")\b"
    r")",
    re.IGNORECASE,
)

_SECTION_LABEL_RE = re.compile(
    r"^(?:#{1,6}\s+|[-*+]\s+)?"
    r"(適用條件|適用情境|觸發條件|條件|前提|限制|"
    r"行動|建議做法|做法|步驟|解法|處理|"
    r"反例|禁忌|不適用|避免|例外|"
    r"Applies\s+when|When|Conditions?|Preconditions?|Restrictions?|Scope|"
    r"Actions?|Steps?|Fix|Solution|"
    r"Counterexamples?|Anti-patterns?|Avoid|Do\s+not|Exceptions?)"
    r"(?:\s*[:：]\s*(.*)|\s*)$",
    re.IGNORECASE,
)

_SECTION_KIND = {
    "適用條件": "conditions",
    "適用情境": "conditions",
    "觸發條件": "conditions",
    "條件": "conditions",
    "前提": "conditions",
    "限制": "conditions",
    "applies when": "conditions",
    "when": "conditions",
    "condition": "conditions",
    "conditions": "conditions",
    "precondition": "conditions",
    "preconditions": "conditions",
    "restriction": "conditions",
    "restrictions": "conditions",
    "scope": "conditions",
    "行動": "action",
    "建議做法": "action",
    "做法": "action",
    "步驟": "action",
    "解法": "action",
    "處理": "action",
    "action": "action",
    "actions": "action",
    "step": "action",
    "steps": "action",
    "fix": "action",
    "solution": "action",
    "反例": "counterexample",
    "禁忌": "counterexample",
    "不適用": "counterexample",
    "避免": "counterexample",
    "例外": "counterexample",
    "counterexample": "counterexample",
    "counterexamples": "counterexample",
    "anti-pattern": "counterexample",
    "anti-patterns": "counterexample",
    "avoid": "counterexample",
    "do not": "counterexample",
    "exception": "counterexample",
    "exceptions": "counterexample",
}

_CONFLICT_MARKER_RE = re.compile(
    r"(?:^<{7}\s|^={7}$|^>{7}\s|\[conflict\]|\bconflict(?:ing|s)?\s*[:：]|^(?:衝突|矛盾)\s*[:：])",
    re.IGNORECASE | re.MULTILINE,
)

_COUNTEREXAMPLE_FRAMING_RE = re.compile(
    r"(?:反例|禁忌|不適用|避免|例外|"
    r"\b(?:counterexamples?|anti-patterns?|avoid|do\s+not|exceptions?)\b)",
    re.IGNORECASE,
)

# High-frequency words that would OR-match almost any slice (a bare hit-presence
# gate + OR matching is otherwise low-precision). Dropping them keeps the shortlist
# anchored on content tokens. (An absolute bm25 score threshold is deferred — it is
# query-length dependent and needs real read-data to tune; see design A4.)
_STOPWORDS = frozenset({
    "the", "a", "an", "and", "or", "of", "to", "in", "is", "it", "its", "for", "on",
    "with", "as", "at", "be", "by", "this", "that", "these", "those", "from", "are",
    "was", "were", "you", "your", "we", "our", "me", "my", "i", "do", "does", "did",
    "how", "what", "why", "when", "where", "which", "who", "can", "could", "should",
    "would", "will", "please", "help", "let", "get", "make", "use", "using", "want",
})
_CJK_STOPWORDS = frozenset({
    "的", "了", "和", "是", "我", "你", "他", "她", "它", "嗎", "呢", "吧", "啊",
    "怎麼", "如何", "幫我", "請", "這個", "那個", "一下", "可以", "要", "把",
})

# 自動化呼叫端的固定協定：指令本身就規定了唯一輸出，注入記憶不可能被使用，只佔 context。
# 只看開頭，避免人類 prompt 內文引用到同樣字句時被誤判。工作流卡片另有 task-memory 通道。
_MACHINE_PROMPT = re.compile(
    r"\s*(?:Execute exactly one workflow card\b"
    r"|(?:Respond|Reply)(?: with)? OK\b"
    r"|Return only (?:this|the exact)\b[^\n]{0,40}\bJSON\b"
    r"|Write exactly \w+ plain factual sentences\b)", re.IGNORECASE)


def is_machine_prompt(prompt: str) -> bool:
    return _MACHINE_PROMPT.match(prompt) is not None


# 整句只有招呼、連線測試或「繼續」：沒有主題可供檢索，字面命中的筆記必然無關。
_CONTENTLESS_PROMPT = re.compile(
    r"\s*(?:hi|hello|hey|ping|test|testing|resume|continue|你好|嗨|測試|繼續)[\s.!?。！？]*", re.IGNORECASE)


def is_contentless_prompt(prompt: str) -> bool:
    return _CONTENTLESS_PROMPT.fullmatch(prompt) is not None


_SHORTLIST_HINT = "> 與當前任務相關的記憶（相關項用 Read 開啟下列絕對路徑取全文）："
_SHORTLIST_HINT_SHOW = ("> 與當前任務相關的記憶（相關項執行 `{cmd} <slice_id>` 取精簡全文，"
                        "比 Read 省約 70% token）：")


def to_fts_query(prompt: str) -> str:
    """Build a safe FTS5 MATCH query from arbitrary prompt text.

    Extracts alnum/CJK tokens, drops 1-char latin tokens and high-frequency
    stopwords, quotes each surviving token as an FTS5 string literal (neutralizing
    operators), and OR-joins them. Empty or content-less input returns "" (caller
    treats as 'do not search', so trivial/stopword-only prompts inject nothing).
    """
    if not prompt:
        return ""
    toks: list[str] = []
    for t in _TOKEN.findall(prompt):
        if len(t) < 2 and t.isascii():
            continue
        if t.lower() in _STOPWORDS or t in _CJK_STOPWORDS:
            continue
        toks.append(t)
    if not toks:
        return ""
    return " OR ".join(f'"{t}"' for t in toks)


def format_shortlist(hits: list[dict], *, hint: str = "read", show_command: str = "") -> str:
    """Render hits ({title, summary, path, slice_id}) as an injected shortlist block. [] -> ''.

    The `— <slice_id>` row suffix is unconditional. The spec fixes every row as
    "title · one-line summary · absolute path · slice_id" regardless of hint mode,
    and the offered ledger is keyed by slice_id either way. Only the hint line
    switches on `hint`: "show" (with a `show_command`) suggests
    `show_command <slice_id>` (cheaper than Read); otherwise the legacy
    "Read 開啟絕對路徑" wording.
    """
    if not hits:
        return ""
    return "\n".join([shortlist_header(hint=hint, show_command=show_command)]
                     + [shortlist_row(h) for h in hits])


def shortlist_header(*, hint: str = "read", show_command: str = "") -> str:
    """format_shortlist 的提示行（第一段）。拆出供 #158 shadow／freeze 做結構化字元計算。"""
    return _SHORTLIST_HINT_SHOW.format(cmd=show_command) if hint == "show" and show_command else _SHORTLIST_HINT


def shortlist_row(h: dict) -> str:
    """format_shortlist 的單則列（title 含換行時本身即多行）。format_shortlist 以 "\n" 串接各段。"""
    title = (h.get("title") or "").strip() or "(untitled)"
    summary = (h.get("summary") or "").strip()
    path = h.get("path") or ""
    line = f"- [{title}] — {summary} — {path}"
    if h.get("slice_id"):
        line += f" — {h['slice_id']}"
    return line


class PackedShortlist(NamedTuple):
    """pack_shortlist 回傳值：最終 wire bytes、採用 ID 順序與 drop reasons。"""

    wire_bytes: bytes
    accepted_ids: tuple[str, ...]
    drop_reasons: dict[str, str]


class ShortlistPackReport(NamedTuple):
    """含逐列降級/採用診斷與未編碼上下文的組包報表（供離線對照與稽核）。"""

    wire_bytes: bytes
    accepted_ids: tuple[str, ...]
    drop_reasons: dict[str, str]
    row_statuses: dict[str, str]
    rendered_context: str


def encode_claude_envelope(context: str) -> bytes:
    """Claude UserPromptSubmit wire 格式：UTF-8 compact JSON、ensure_ascii=False、單一 LF。

    固定欄位順序：hookSpecificOutput -> hookEventName -> additionalContext。
    """
    payload = {
        "hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit",
            "additionalContext": context,
        }
    }
    return (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")


def encode_copilot_envelope(context: str) -> bytes:
    """Copilot UserPromptSubmitted wire 格式：UTF-8 compact JSON、ensure_ascii=False、單一 LF。"""
    payload = {"additionalContext": context}
    return (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")


def fd_pipe_buf(fd: int | None = None, *, default: int = WIRE_MAX_BYTES) -> int:
    """查詢 POSIX fd 的 PIPE_BUF；不可查詢時退回模組/參數預設。"""
    if fd is not None and hasattr(os, "fpathconf"):
        try:
            value = os.fpathconf(fd, "PC_PIPE_BUF")
            if isinstance(value, int) and value > 0:
                return value
        except (OSError, ValueError):
            pass
    pipe_const = getattr(select, "PIPE_BUF", default)
    return pipe_const if isinstance(pipe_const, int) and pipe_const > 0 else default


def effective_wire_limit(pipe_buf: int | None = None, *, hard_cap: int = WIRE_MAX_BYTES) -> int:
    """wire 上限為 4,096 與 fd PIPE_BUF 之較小值。"""
    cap = max(0, int(hard_cap))
    if pipe_buf is None:
        return cap
    return max(0, min(cap, int(pipe_buf)))


def is_valid_slice_id(value: object) -> bool:
    """驗證 slice_id 為單一安全 token（無空白、換行、路徑分隔或 shell 控制字元）。"""
    return isinstance(value, str) and bool(_SLICE_ID_RE.fullmatch(value))


def is_safe_locator(locator: object, *, allowed_root: str | Path | None = None) -> bool:
    """驗證 locator 為無控制字元、無 .. 越界且（若指定 allowed_root）落於根目錄內的絕對路徑。"""
    if not isinstance(locator, str) or not locator:
        return False
    if _CONTROL_CHAR_RE.search(locator) or locator.startswith("~"):
        return False
    p = Path(locator)
    if not p.is_absolute() or any(part == ".." for part in p.parts):
        return False
    if allowed_root is not None:
        try:
            root_resolved = Path(allowed_root).resolve(strict=False)
            target_resolved = p.resolve(strict=False)
            return target_resolved.is_relative_to(root_resolved)
        except OSError:
            return False
    return True


def is_policy_rejected_meta(meta: Mapping[str, Any]) -> bool:
    """判斷列或 frontmatter 是否因政策、機密分級或審查狀態遭拒。"""
    return (
        meta.get("policy_rejected") is True
        or str(meta.get("classification", "")).strip().lower() == "secret"
        or str(meta.get("classification_level", "")).strip().lower() == "secret"
        or str(meta.get("policy_status", "")).strip().lower() in ("denied", "rejected")
    )


def _norm_title_key(s: str) -> str:
    return re.sub(r"[\W_]+", "", s).lower()


def _strip_frontmatter(text: str) -> str:
    lines = text.splitlines()
    if lines and lines[0].strip() == "---":
        end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
        if end is not None:
            return "\n".join(lines[end + 1:])
    return text


def _normalize_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _negation_clauses(text: str) -> list[str]:
    """抽取含否定詞或適用限制的子句（保留原文詞彙，禁止剪斷否定詞）。"""
    if not text:
        return []
    clauses: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = _SECTION_LABEL_RE.match(line)
        if match:
            # 剝除已識別段落標籤與標點，純標籤標題（無行內值）不當作獨立否定子句
            line = (match.group(2) or "").strip()
            if not line:
                continue
        # 以句號／分號切分保留各完整限制子句
        parts = re.split(r"(?<=[。；;])\s*|(?<=\.)\s+(?=[A-Za-z0-9\u4e00-\u9fff])", line)
        for part in parts:
            cleaned = _normalize_ws(part.lstrip("-*+ ").strip())
            if cleaned and _NEGATION_RE.search(cleaned):
                clauses.append(cleaned)
    return clauses


def _negations_preserved(source_text: str, candidate_text: str) -> bool:
    clauses = _negation_clauses(source_text)
    if not clauses:
        return True
    norm_candidate = _normalize_ws(candidate_text)
    return all(clause in norm_candidate for clause in clauses)


def _has_conflict(
    title: str,
    body: str,
    sections: Mapping[str, list[str]],
    row: Mapping[str, Any],
) -> bool:
    if row.get("conflict") is True:
        return True
    full = f"{title}\n{body}"
    if _CONFLICT_MARKER_RE.search(full):
        return True
    cond_items = {_normalize_ws(x).casefold() for x in sections.get("conditions", ()) if _normalize_ws(x)}
    action_items = {_normalize_ws(x).casefold() for x in sections.get("action", ()) if _normalize_ws(x)}
    anti_items = {_normalize_ws(x).casefold() for x in sections.get("counterexample", ()) if _normalize_ws(x)}
    if (cond_items & anti_items) or (action_items & anti_items):
        return True
    return False


def first_informative_line(cleaned_body: str, title: str = "") -> str:
    """取得去除 frontmatter 與標題後的第一個非空、非 code-fence 原文行（供 baseline 與來源摘要共用）。"""
    tkey = _norm_title_key(title)
    in_fence = False
    fence_marker = ""
    for raw_line in cleaned_body.splitlines():
        stripped = raw_line.strip()
        if in_fence:
            if fence_marker and stripped.startswith(fence_marker):
                in_fence = False
                fence_marker = ""
            continue
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_fence = True
            fence_marker = stripped[:3]
            continue
        if not stripped:
            continue
        no_heading = stripped.lstrip("# ").strip()
        if not no_heading:
            continue
        if tkey and _norm_title_key(no_heading) == tkey:
            continue
        return no_heading
    return ""


def _strip_echoed_title_lines(cleaned_body: str, title: str) -> str:
    """移除與標題重複的標題／首行（與 _parse_body_for_assessment 保持一致）。"""
    tkey = _norm_title_key(title)
    if not tkey:
        return cleaned_body
    kept: list[str] = []
    in_fence = False
    fence_marker = ""
    for raw_line in cleaned_body.splitlines():
        stripped = raw_line.strip()
        if in_fence:
            kept.append(raw_line)
            if fence_marker and stripped.startswith(fence_marker):
                in_fence = False
                fence_marker = ""
            continue
        if stripped.startswith("```") or stripped.startswith("~~~"):
            kept.append(raw_line)
            in_fence = True
            fence_marker = stripped[:3]
            continue
        no_heading = stripped.lstrip("# ").strip()
        if no_heading and _norm_title_key(no_heading) == tkey:
            continue
        kept.append(raw_line)
    return "\n".join(kept)


def _parse_body_for_assessment(
    title: str,
    body: str,
) -> tuple[dict[str, list[str]], list[str], bool]:
    """解析完整 body：回傳 (結構化段落 dict, 資訊行清單, 是否含不透明區塊如 code/table)。"""
    cleaned_body = _strip_frontmatter(body)
    tkey = _norm_title_key(title)
    sections: dict[str, list[str]] = {"conditions": [], "action": [], "counterexample": []}
    informative_lines: list[str] = []
    unlabelled_lines: list[str] = []
    current_kind: str | None = None
    has_opaque_block = False
    in_fence = False
    fence_marker = ""

    for raw_line in cleaned_body.splitlines():
        stripped = raw_line.strip()
        if in_fence:
            if fence_marker and stripped.startswith(fence_marker):
                in_fence = False
                fence_marker = ""
            continue
        if stripped.startswith("```") or stripped.startswith("~~~"):
            has_opaque_block = True
            in_fence = True
            fence_marker = stripped[:3]
            continue
        if not stripped:
            continue
        if stripped.startswith("|") and stripped.endswith("|"):
            has_opaque_block = True
            continue
        # 略過與標題重複的首行／標題行
        no_heading = stripped.lstrip("# ").strip()
        if not no_heading:
            continue
        if tkey and _norm_title_key(no_heading) == tkey:
            continue

        match = _SECTION_LABEL_RE.match(stripped)
        if match:
            kind = _SECTION_KIND[_normalize_ws(match.group(1)).lower()]
            current_kind = kind
            inline_val = (match.group(2) or "").strip()
            if inline_val:
                sections[kind].append(inline_val)
                informative_lines.append(stripped)
            continue

        # 純 Markdown 標題（非已知結構段落）視為不透明段落標記
        if stripped.startswith("#"):
            current_kind = None
            has_opaque_block = True
            continue

        item_text = stripped.lstrip("-*+ ").strip() if stripped.startswith(("- ", "* ", "+ ")) else stripped
        informative_lines.append(item_text)
        if current_kind is not None:
            sections[current_kind].append(item_text)
        else:
            unlabelled_lines.append(item_text)

    has_sections = any(sections.values())
    if has_sections and unlabelled_lines:
        # 有結構化段落但混雜未歸類內容（可能藏額外條件或否定限制）→ 視為結構不明
        has_opaque_block = True
    return sections, informative_lines, has_opaque_block


def assess_candidate_content(
    row: Mapping[str, Any],
    *,
    presentation: str = "structured",
) -> tuple[str, str, str | None]:
    """檢查完整來源與標題，回傳 (title, rendered_summary, downgrade_reason_or_None)。

    絕不剪斷否定詞或杜撰限制；結構不明、衝突、否定限制無法保留或摘要空缺時，
    一律設定 downgrade_reason 以退回「需詳細讀取」。
    """
    if presentation not in ("structured", "baseline"):
        raise ValueError(f"unsupported presentation: {presentation!r}")

    title = str(row.get("title") or "").strip() or "(untitled)"
    if row.get("guidance_only") is True:
        return title, GUIDANCE_FALLBACK_TEXT, "downgraded:explicit_guidance_only"
    if row.get("structure_unclear") is True:
        return title, GUIDANCE_FALLBACK_TEXT, "downgraded:unclear_structure"

    # 若明確提供結構化欄位（conditions / action / counterexample），優先與原文一同驗證
    explicit_sections: dict[str, list[str]] = {
        "conditions": [str(row["conditions"]).strip()] if str(row.get("conditions") or "").strip() else [],
        "action": [str(row["action"]).strip()] if str(row.get("action") or "").strip() else [],
        "counterexample": [str(row["counterexample"]).strip()] if str(row.get("counterexample") or "").strip() else [],
    }
    has_explicit_sections = any(explicit_sections.values())

    if "body" in row or "source_text" in row:
        raw_body = str(row.get("source_text") if "source_text" in row else row.get("body") or "")
    else:
        raw_body = str(row.get("summary") or "")

    cleaned_body = _strip_frontmatter(raw_body)
    parsed_sections, informative_lines, has_opaque = _parse_body_for_assessment(title, raw_body)
    sections = explicit_sections if has_explicit_sections else parsed_sections
    source_body = _strip_echoed_title_lines(cleaned_body, title)
    full_source = "\n".join(
        part for part in (
            source_body,
            " ".join(explicit_sections["conditions"]),
            " ".join(explicit_sections["action"]),
            " ".join(explicit_sections["counterexample"]),
        ) if part
    )

    if _has_conflict(title, raw_body, sections, row):
        return title, GUIDANCE_FALLBACK_TEXT, "downgraded:conflict"

    if presentation == "baseline":
        if has_opaque:
            return title, GUIDANCE_FALLBACK_TEXT, "downgraded:unclear_structure"
        first_line = str(row.get("summary") or "").strip()
        if not first_line:
            first_line = first_informative_line(cleaned_body, title)
        if not first_line or not informative_lines:
            return title, GUIDANCE_FALLBACK_TEXT, "downgraded:unclear_structure"
        if not _negations_preserved(full_source, first_line):
            return title, GUIDANCE_FALLBACK_TEXT, "downgraded:negation_unpreserved"
        norm_first = _normalize_ws(first_line)
        lead_line = _normalize_ws(informative_lines[0])
        if len(informative_lines) > 1 and (
            _NEGATION_RE.search(norm_first)
            or _COUNTEREXAMPLE_FRAMING_RE.search(norm_first)
            or norm_first.endswith((":", "："))
            or _NEGATION_RE.search(lead_line)
            or _COUNTEREXAMPLE_FRAMING_RE.search(lead_line)
            or lead_line.endswith((":", "："))
        ):
            return title, GUIDANCE_FALLBACK_TEXT, "downgraded:incomplete_restrictions"
        for restriction in (*sections.get("conditions", ()), *sections.get("counterexample", ())):
            norm_restriction = _normalize_ws(restriction)
            if norm_restriction and norm_restriction not in norm_first:
                return title, GUIDANCE_FALLBACK_TEXT, "downgraded:incomplete_restrictions"
        if sections.get("counterexample") and not (
            _NEGATION_RE.search(norm_first) or _COUNTEREXAMPLE_FRAMING_RE.search(norm_first)
        ):
            return title, GUIDANCE_FALLBACK_TEXT, "downgraded:incomplete_restrictions"
        return title, norm_first, None

    # structured presentation
    has_structured_parts = any(sections.values())
    if has_structured_parts:
        if has_opaque and not has_explicit_sections:
            return title, GUIDANCE_FALLBACK_TEXT, "downgraded:unclear_structure"
        labeled: list[str] = []
        if sections["conditions"]:
            labeled.append("適用條件: " + "；".join(_normalize_ws(x) for x in sections["conditions"]))
        if sections["action"]:
            labeled.append("行動: " + "；".join(_normalize_ws(x) for x in sections["action"]))
        if sections["counterexample"]:
            labeled.append("反例: " + "；".join(_normalize_ws(x) for x in sections["counterexample"]))
        candidate = "；".join(labeled)
    else:
        if has_opaque or len(informative_lines) != 1:
            return title, GUIDANCE_FALLBACK_TEXT, "downgraded:unclear_structure"
        candidate = _normalize_ws(informative_lines[0])

    if not candidate or not _negations_preserved(full_source, candidate):
        return title, GUIDANCE_FALLBACK_TEXT, "downgraded:negation_unpreserved"
    return title, candidate, None


def format_bounded_row(title: str, summary: str, locator: str, slice_id: str) -> str:
    """組單列短清單字串（title、摘要/指引、安全 locator 與完整 slice_id）。"""
    clean_title = (title or "").strip() or "(untitled)"
    clean_summary = (summary or "").strip() or GUIDANCE_FALLBACK_TEXT
    return f"- [{clean_title}] — {clean_summary} — {locator} — {slice_id}"


def _join_packet(header: str, rows: Sequence[str], hint: str) -> str:
    return "\n".join(part for part in (header, *rows, hint) if part)


def _call_redact(redact: Callable[[str], str], text: str) -> str | None:
    """執行遮蔽器；失敗（拋例外或對非空輸入回空）回傳 None 表示整包 fail-closed。"""
    if not text:
        return ""
    try:
        out = redact(text)
    except Exception:
        return None
    if not isinstance(out, str) or not out.strip():
        return None
    return out


def _encode_bytes(encode: Callable[[str], bytes | str], text: str) -> bytes:
    encoded = encode(text)
    if isinstance(encoded, bytes):
        return encoded
    if isinstance(encoded, str):
        return encoded.encode("utf-8")
    raise TypeError(f"encode must return bytes or str, got {type(encoded).__name__}")


def _required_fields_intact(redacted_row: str, title: str, locator: str, slice_id: str) -> bool:
    """確認遮蔽後必備欄位（title、locator、slice_id）於結構位置未遭抹除或破壞。"""
    clean_title = (title or "").strip() or "(untitled)"
    prefix = f"- [{clean_title}] — "
    suffix = f" — {locator} — {slice_id}"
    return (
        len(redacted_row) > len(prefix) + len(suffix)
        and redacted_row.startswith(prefix)
        and redacted_row.endswith(suffix)
    )


def _packet_preserves_rows(
    redacted_pack: str,
    redacted_header: str,
    redacted_rows: Sequence[str],
    redacted_hint: str,
) -> bool:
    expected = _join_packet(redacted_header, redacted_rows, redacted_hint)
    return redacted_pack == expected


def _row_key(index: int, row: Mapping[str, Any]) -> str:
    sid = row.get("slice_id")
    if is_valid_slice_id(sid):
        return str(sid)
    return f"row[{index}]"


def pack_shortlist_detailed(
    rows: Sequence[Mapping[str, Any]],
    *,
    header: str = "",
    hint: str = "",
    redact: Callable[[str], str],
    encode: Callable[[str], bytes | str],
    wire_limit: int = WIRE_MAX_BYTES,
    presentation: str = "structured",
    row_limit: int = ROW_MAX_BYTES,
    pack_limit: int = PACK_MAX_BYTES,
    allowed_root: str | Path | None = None,
) -> ShortlistPackReport:
    """純函式有界組包：依序對候選列檢查安全來源、遮蔽、單列/整包/wire 上限與指引降級。"""
    if not rows:
        return ShortlistPackReport(b"", (), {}, {}, "")

    keys = [_row_key(i, r) for i, r in enumerate(rows)]
    # 若相同 slice_id 重複出現，僅保留第一筆鍵名，其餘標註 index 避免覆寫 drop_reasons
    seen_keys: set[str] = set()
    unique_keys: list[str] = []
    for i, k in enumerate(keys):
        uk = k if k not in seen_keys else f"{k}#{i}"
        seen_keys.add(uk)
        unique_keys.append(uk)

    def _fail_all(reason: str) -> ShortlistPackReport:
        drops = {uk: reason for uk in unique_keys}
        statuses = {uk: f"dropped:{reason}" for uk in unique_keys}
        return ShortlistPackReport(b"", (), drops, statuses, "")

    if wire_limit <= 0 or pack_limit <= 0 or row_limit <= 0:
        return _fail_all("wire_budget_exceeded")

    redacted_header = _call_redact(redact, header)
    if redacted_header is None:
        return _fail_all("redactor_failed")
    redacted_hint = _call_redact(redact, hint)
    if redacted_hint is None:
        return _fail_all("redactor_failed")

    base_text = _join_packet(redacted_header, (), redacted_hint)
    if base_text:
        if len(base_text.encode("utf-8")) > pack_limit:
            return _fail_all("pack_budget_exceeded")
        if len(_encode_bytes(encode, base_text)) > wire_limit:
            return _fail_all("wire_budget_exceeded")

    accepted_ids: list[str] = []
    accepted_raw_rows: list[str] = []
    accepted_redacted_rows: list[str] = []
    drop_reasons: dict[str, str] = {}
    row_statuses: dict[str, str] = {}
    best_wire_bytes = b""
    best_context = ""

    for uk, row in zip(unique_keys, rows):
        pre_drop = row.get("pre_drop_reason")
        if pre_drop:
            reason = str(pre_drop)
            drop_reasons[uk] = reason
            row_statuses[uk] = f"dropped:{reason}"
            continue

        sid = row.get("slice_id")
        if not is_valid_slice_id(sid):
            drop_reasons[uk] = "missing_slice_id"
            row_statuses[uk] = "dropped:missing_slice_id"
            continue
        slice_id = str(sid)

        locator_raw = row.get("path") if row.get("path") is not None else row.get("locator")
        if not isinstance(locator_raw, str) or not locator_raw:
            drop_reasons[uk] = "missing_locator"
            row_statuses[uk] = "dropped:missing_locator"
            continue
        row_bound = row.get("allowed_root")
        caller_ok = is_safe_locator(locator_raw, allowed_root=allowed_root)
        row_ok = True
        if row_bound is not None:
            if not isinstance(row_bound, (str, Path)) or not str(row_bound):
                row_ok = False
            else:
                row_ok = is_safe_locator(locator_raw, allowed_root=row_bound)
        if not (caller_ok and row_ok):
            drop_reasons[uk] = "path_out_of_bounds"
            row_statuses[uk] = "dropped:path_out_of_bounds"
            continue

        if is_policy_rejected_meta(row):
            drop_reasons[uk] = "policy_rejected"
            row_statuses[uk] = "dropped:policy_rejected"
            continue

        title_text, candidate_summary, downgrade_reason = assess_candidate_content(
            row, presentation=presentation,
        )

        # 1. 先嘗試完整列（若尚未因結構/衝突/否定條件而被要求直接降級）
        if downgrade_reason is None:
            normal_raw = format_bounded_row(title_text, candidate_summary, locator_raw, slice_id)
            redacted_normal = _call_redact(redact, normal_raw)
            if redacted_normal is None:
                return _fail_all("redactor_failed")
            if not _required_fields_intact(redacted_normal, title_text, locator_raw, slice_id):
                drop_reasons[uk] = "redaction_corrupted_required_fields"
                row_statuses[uk] = "dropped:redaction_corrupted_required_fields"
                continue
            if "[REDACTED" in redacted_normal or not _negations_preserved(candidate_summary, redacted_normal):
                downgrade_reason = "downgraded:redaction_altered_summary"
            elif len(redacted_normal.encode("utf-8")) > row_limit:
                downgrade_reason = "downgraded:row_budget_exceeded"
            else:
                cand_pack_raw = _join_packet(header, [*accepted_raw_rows, normal_raw], hint)
                cand_pack_redacted = _call_redact(redact, cand_pack_raw)
                if cand_pack_redacted is None:
                    return _fail_all("redactor_failed")
                if not _packet_preserves_rows(
                    cand_pack_redacted, redacted_header, [*accepted_redacted_rows, redacted_normal], redacted_hint
                ):
                    downgrade_reason = "downgraded:packet_redaction_mismatch"
                elif len(cand_pack_redacted.encode("utf-8")) > pack_limit:
                    downgrade_reason = "downgraded:pack_budget_exceeded"
                else:
                    cand_wire = _encode_bytes(encode, cand_pack_redacted)
                    if len(cand_wire) > wire_limit:
                        downgrade_reason = "downgraded:wire_budget_exceeded"
                    else:
                        accepted_ids.append(slice_id)
                        accepted_raw_rows.append(normal_raw)
                        accepted_redacted_rows.append(redacted_normal)
                        best_wire_bytes = cand_wire
                        best_context = cand_pack_redacted
                        row_statuses[uk] = "accepted"
                        continue

        # 2. 退回「需詳細讀取」＋安全 locator＋完整 ID
        guidance_raw = format_bounded_row(title_text, GUIDANCE_FALLBACK_TEXT, locator_raw, slice_id)
        redacted_guidance = _call_redact(redact, guidance_raw)
        if redacted_guidance is None:
            return _fail_all("redactor_failed")
        if not _required_fields_intact(redacted_guidance, title_text, locator_raw, slice_id):
            drop_reasons[uk] = "redaction_corrupted_required_fields"
            row_statuses[uk] = "dropped:redaction_corrupted_required_fields"
            continue
        if len(redacted_guidance.encode("utf-8")) > row_limit:
            drop_reasons[uk] = "row_budget_exceeded"
            row_statuses[uk] = "dropped:row_budget_exceeded"
            continue
        cand_pack_raw = _join_packet(header, [*accepted_raw_rows, guidance_raw], hint)
        cand_pack_redacted = _call_redact(redact, cand_pack_raw)
        if cand_pack_redacted is None:
            return _fail_all("redactor_failed")
        if not _packet_preserves_rows(
            cand_pack_redacted, redacted_header, [*accepted_redacted_rows, redacted_guidance], redacted_hint
        ):
            drop_reasons[uk] = "redaction_corrupted_required_fields"
            row_statuses[uk] = "dropped:redaction_corrupted_required_fields"
            continue
        if len(cand_pack_redacted.encode("utf-8")) > pack_limit:
            drop_reasons[uk] = "pack_budget_exceeded"
            row_statuses[uk] = "dropped:pack_budget_exceeded"
            continue
        cand_wire = _encode_bytes(encode, cand_pack_redacted)
        if len(cand_wire) > wire_limit:
            drop_reasons[uk] = "wire_budget_exceeded"
            row_statuses[uk] = "dropped:wire_budget_exceeded"
            continue

        accepted_ids.append(slice_id)
        accepted_raw_rows.append(guidance_raw)
        accepted_redacted_rows.append(redacted_guidance)
        best_wire_bytes = cand_wire
        best_context = cand_pack_redacted
        row_statuses[uk] = downgrade_reason or "downgraded:guidance_only"

    if not accepted_ids:
        return ShortlistPackReport(b"", (), drop_reasons, row_statuses, "")
    return ShortlistPackReport(best_wire_bytes, tuple(accepted_ids), drop_reasons, row_statuses, best_context)


def pack_shortlist(
    rows: Sequence[Mapping[str, Any]],
    *,
    header: str = "",
    hint: str = "",
    redact: Callable[[str], str],
    encode: Callable[[str], bytes | str],
    wire_limit: int = WIRE_MAX_BYTES,
    presentation: str = "structured",
    row_limit: int = ROW_MAX_BYTES,
    pack_limit: int = PACK_MAX_BYTES,
    allowed_root: str | Path | None = None,
) -> PackedShortlist:
    """對候選列執行安全檢核、遮蔽後預算裁剪與封裝，回傳 (wire_bytes, accepted_ids, drop_reasons)。"""
    report = pack_shortlist_detailed(
        rows,
        header=header,
        hint=hint,
        redact=redact,
        encode=encode,
        wire_limit=wire_limit,
        presentation=presentation,
        row_limit=row_limit,
        pack_limit=pack_limit,
        allowed_root=allowed_root,
    )
    return PackedShortlist(report.wire_bytes, report.accepted_ids, report.drop_reasons)
