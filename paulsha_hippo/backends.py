"""External headless CLI preset registry（spec §3.5 契約 7）。

每個 preset 宣告 name / argv template / required executable / doctor probe /
capabilities / available。所有 prompt 都由 stdin 傳入，執行邊界是
``shell=False`` 的外部 CLI；OAuth、API key、provider URL 與登入生命週期
不屬於 Hippo。profile fallback 與 provenance 由 ``agent_profiles`` 的共用
router 負責，本模組只保存可驗證的命令 preset。

本模組 stdlib-only，且不得 import paulsha_hippo.ops（ops 反向 import 本模組）。
"""
from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

# 近似 systemd --user 服務的預設 PATH（非互動 shell；不含 nvm/~/.local 等
# 使用者 shell 追加段）。實際值可用 `systemctl --user show-environment` 查證。
SERVICE_EFFECTIVE_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"


@dataclass(frozen=True)
class BackendPreset:
    name: str
    argv_template: list[str]
    required_executable: str | None
    doctor_probe: list[str] | None
    capabilities: frozenset[str]
    available: bool = True


PRESETS: dict[str, BackendPreset] = {
    "claude-headless": BackendPreset(
        name="claude-headless",
        argv_template=["claude", "-p"],
        required_executable="claude",
        doctor_probe=["claude", "--version"],
        capabilities=frozenset({"argv-stdin"}),
    ),
    "codex-headless": BackendPreset(
        name="codex-headless",
        argv_template=["codex", "exec", "--skip-git-repo-check",
                       "--sandbox", "read-only", "--color", "never", "-"],
        required_executable="codex",
        doctor_probe=["codex", "--version"],
        capabilities=frozenset({"argv-stdin"}),
    ),
    "copilot-headless": BackendPreset(
        name="copilot-headless",
        argv_template=["copilot", "-s", "--no-color"],
        required_executable="copilot",
        doctor_probe=["copilot", "--version"],
        capabilities=frozenset({"argv-stdin"}),
        available=False,
    ),
    # unavailable：無成功 round-trip 實證（2026-07-10 僅 rc=41 觀察），依 spec
    # §8 不猜 argv——候選 argv 記錄於模組 docstring 與 docs/backend-matrix.md，
    # round-trip 實證後才填回 template、翻 available（同 PR 補 live smoke）。
    "gemini-headless": BackendPreset(
        name="gemini-headless",
        argv_template=[],
        required_executable="gemini",
        doctor_probe=None,
        capabilities=frozenset(),
        available=False,
    ),
    "antigravity-headless": BackendPreset(
        name="antigravity-headless",
        argv_template=[],
        required_executable="antigravity",
        doctor_probe=None,
        capabilities=frozenset(),
        available=False,
    ),
    "agy-headless": BackendPreset(
        name="agy-headless",
        argv_template=["agy-headless", "--headless", "--stdin"],
        required_executable="agy-headless",
        doctor_probe=None,  # launcher 不接受 --version
        capabilities=frozenset({"argv-stdin"}),
        available=False,
    ),
    "cg-headless": BackendPreset(
        name="cg-headless",
        argv_template=["cg", "--headless", "--stdin"],
        required_executable="cg",
        doctor_probe=["cg", "--version"],
        capabilities=frozenset({"argv-stdin"}),
        available=False,
    ),
    "co-gem-headless": BackendPreset(
        name="co-gem-headless",
        argv_template=["co-gem", "--headless", "--stdin"],
        required_executable="co-gem",
        doctor_probe=["co-gem", "--version"],
        capabilities=frozenset({"argv-stdin"}),
        available=False,
    ),
    "claude-gem-headless": BackendPreset(
        name="claude-gem-headless",
        argv_template=["claude-gem", "--headless", "--stdin"],
        required_executable="claude-gem",
        doctor_probe=["claude-gem", "--version"],
        capabilities=frozenset({"argv-stdin"}),
        available=False,
    ),
    "custom-argv": BackendPreset(
        name="custom-argv",
        argv_template=[],
        required_executable=None,
        doctor_probe=None,
        capabilities=frozenset({"argv-stdin", "user-defined"}),
    ),
}


@dataclass(frozen=True)
class ProbeResult:
    preset: str
    available: bool          # registry 宣告；False = 命令契約未確認、選單不可選
    executable: str | None   # 解析到的絕對路徑（service PATH 或互動 PATH）
    ok: bool | None          # probe 執行結果；None = 無 probe 可跑（宣告層判定）
    detail: str              # 人讀摘要（zh-tw）


def service_effective_env() -> dict[str, str]:
    """模擬 systemd --user service 的最小環境（PATH/HOME）。"""
    return {"PATH": SERVICE_EFFECTIVE_PATH, "HOME": str(Path.home())}


def probe_preset(preset: BackendPreset, *, env: dict[str, str] | None = None,
                 timeout: int = 30, live: bool = False) -> ProbeResult:
    """以指定環境驗證單一 preset 可用性（doctor 用；只報告、不 gate）。

    env 預設 service_effective_env()：executable 先以 service PATH 解析，
    找不到再退互動 PATH（此時 detail 註記「不在 service PATH」）。

    `live` 是喚起 backend 的 opt-in 閘門，語意比照 ops.
    _probe_backend_service_effective 的跨批次共享契約 6（PR-C/PR-D 呼叫端必讀
    ——裸 `hippo doctor` 預設快速、免費、無副作用、不喚起 backend）：
    - `live=False`（run_doctor 預設）：只做解析級檢查——shutil.which（已含
      is_file+X_OK）解析得到即回 ok=True 的「已解析、即時 probe 需 --probe-live／
      --fix-backend」ProbeResult，完全不 exec doctor_probe（無 backend 喚起、無
      延遲、無潛在網路存取）。
    - `live=True`（`--probe-live`／`--fix-backend`／`HIPPO_DOCTOR_LIVE_PROBE=1`）：
      才實際以 env 執行 doctor_probe 子程序——node-shebang 類 CLI 在 service PATH
      缺 node 時會在此誠實暴露 rc!=0。
    """
    if not preset.available:
        return ProbeResult(preset.name, False, None, None,
                           "unavailable（命令契約未確認，選單不可選）")
    if preset.required_executable is None:
        return ProbeResult(preset.name, True, None, None,
                           "config 驅動（無本機執行檔需求）")
    probe_env = dict(env) if env is not None else service_effective_env()
    exe_service = shutil.which(preset.required_executable, path=probe_env.get("PATH"))
    exe_user = shutil.which(preset.required_executable)
    exe = exe_service or exe_user
    if exe is None:
        return ProbeResult(preset.name, True, None, False, "executable 未安裝")
    note = "" if exe_service else "（不在 service PATH；由 init 寫入絕對路徑）"
    if preset.doctor_probe is None:
        return ProbeResult(preset.name, True, exe, None, f"無 probe 定義{note}")
    if not live:
        # 裸 `hippo doctor` 預設：解析級即止——shutil.which 已驗 is_file+X_OK，
        # 不 exec doctor_probe（不喚起 backend、無延遲／潛在網路存取）。即時 probe
        # 需 opt-in 閘門（--probe-live／--fix-backend／HIPPO_DOCTOR_LIVE_PROBE=1），
        # 與 configured-backend probe 共用同一閘門（跨批次共享契約 6）。
        return ProbeResult(preset.name, True, exe, True,
                           f"已解析；即時 probe 需 --probe-live／--fix-backend{note}")
    argv = [exe] + list(preset.doctor_probe[1:])
    try:
        completed = subprocess.run(argv, capture_output=True, text=True,
                                   timeout=timeout, env=probe_env)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return ProbeResult(preset.name, True, exe, False, f"probe 失敗：{exc}"[:200])
    except UnicodeDecodeError as exc:
        # text=True 以 locale 編碼解 stdout/stderr，backend --version 吐非 UTF-8
        # 位元組（跑錯 binary／crash dump／locale 錯亂）時 decode 於 run() 內拋
        # UnicodeDecodeError（ValueError 子類，非 OSError）——比照 ops.
        # _exec_probe_service_effective 的同類處理判 FAIL，不得逸出崩潰 hippo
        # doctor（run_doctor 逐 preset 呼叫無 try/except 包覆，例外會一路傳到
        # cli.main）。
        detail = (f"probe 失敗：輸出非 UTF-8 位元組"
                  f"（跑錯 binary／crash dump／locale 錯亂）：{exc}")
        return ProbeResult(preset.name, True, exe, False, detail[:200])
    if completed.returncode != 0:
        stream = (completed.stderr or completed.stdout).strip().splitlines()
        head = stream[0] if stream else ""
        return ProbeResult(preset.name, True, exe, False,
                           f"probe rc={completed.returncode}：{head}"[:200] + note)
    stream = (completed.stdout or completed.stderr).strip().splitlines()
    head = stream[0] if stream else "ok"
    return ProbeResult(preset.name, True, exe, True, head[:120] + note)
