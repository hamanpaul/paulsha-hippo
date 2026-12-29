from pathlib import Path
import shutil

import pytest

from paulsha_hippo import paths
from paulsha_hippo.importer import title
from paulsha_hippo.policy import loader as policy_loader

_AMBIENT_POLICY_OVERRIDE = paths.config_path("policy.override.yaml")


@pytest.fixture(autouse=True)
def _disable_live_external_agent(monkeypatch):
    """Tests must never call a real external agent (it would be a slow, environment-
    dependent network call inside the ingest path). Force the default title runner to
    raise so title generation deterministically falls back. Tests that exercise the
    external-agent success path override ``title._default_runner`` explicitly in the test body.
    """

    def _offline(text, command, timeout):
        raise RuntimeError("external agent disabled in tests")

    monkeypatch.setattr(title, "_default_runner", _offline)


@pytest.fixture(autouse=True)
def _isolate_runtime_config(monkeypatch, tmp_path):
    """Never let unit tests consume this workstation's deployed Hippo config."""

    root = tmp_path / "hippo-config"
    root.mkdir()
    source = Path(__file__).resolve().parents[1] / "paulsha_hippo" / "atomizer" / "atomizer.yaml"
    shutil.copyfile(source, root / "config.yaml")
    monkeypatch.setenv("HIPPO_CONFIG_ROOT", str(root))


@pytest.fixture(autouse=True)
def _isolate_policy_override(monkeypatch):
    """測試不得讀到這台機器真正的 `policy.override.yaml`（議題 131 後 importer 也會載入）。

    只擋住 pytest 啟動當下解析到的那個路徑；測試自行改 `HOME`／`PSC_CONFIG_ROOT` 或明確
    傳入 override 時照常載入。子行程不受此 fixture 影響，須自行設定 `PSC_CONFIG_ROOT`。
    """
    resolve = policy_loader._resolve_override_file

    def isolated(override_path):
        resolved = resolve(override_path)
        return None if resolved == _AMBIENT_POLICY_OVERRIDE else resolved

    monkeypatch.setattr(policy_loader, "_resolve_override_file", isolated)


@pytest.fixture(autouse=True)
def _pin_ephemeral_roots(monkeypatch):
    """暫存 checkout 判定（#117）不得隨 repo 的 checkout 位置漂移。

    `resolve_project` 會把系統暫存目錄下無 remote 的 checkout 歸 `_unknown`；repo 若被
    checkout 在 `/tmp` 底下（sandbox／CI 暫存 workspace），測試 scratch 目錄就會整批被判為
    暫存路徑，讓既有「目錄名 fallback」測試出現環境造成的假失敗。預設清空暫存根；
    驗證 ephemeral 行為的測試自行以 `HIPPO_EPHEMERAL_ROOTS` 指向合成目錄。
    """

    monkeypatch.setenv("HIPPO_EPHEMERAL_ROOTS", "")


@pytest.fixture(scope="session", autouse=True)
def _guard_real_hippo_config_untouched():
    """Regression guard for the 2026-08-25 live-config-overwrite incident
    (paulsha-hippo#141): a test called ``paths.atomizer_config_path()`` while
    ``HIPPO_CONFIG_ROOT`` was not overridden (the test was invoked outside
    pytest, bypassing ``_isolate_runtime_config`` above) and clobbered the
    operator's real ``~/.config/paulsha-hippo/config.yaml``.

    This checks the real, home-based path directly -- deliberately ignoring
    any ``HIPPO_CONFIG_ROOT``/``PSC_CONFIG_ROOT`` override -- so it still
    catches the bug even if a future test's own isolation is itself broken.
    Every test that needs a bespoke atomizer config must isolate via
    ``tests/atomizer_config_testutil.isolated_atomizer_config``; this
    fixture is only the safety net for a regression of the same class.
    """

    real_config = Path.home() / ".config" / "paulsha-hippo" / "config.yaml"
    before = real_config.read_bytes() if real_config.is_file() else None
    yield
    after = real_config.read_bytes() if real_config.is_file() else None
    assert before == after, (
        f"{real_config} changed during this pytest session -- a test wrote "
        "to the operator's real Hippo config instead of isolating via "
        "HIPPO_CONFIG_ROOT (see tests/atomizer_config_testutil.py). This is "
        "the 2026-08-25 live-config-overwrite regression class "
        "(paulsha-hippo#141); bisect with -k to find the offending test."
    )
