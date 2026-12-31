"""thala 驗收入口：在同一個程序用 pytest 跑測試（需要 pytest 與 PyYAML）。

會啟動子程序的測試在這裡略過，由 GitHub CI 跑完整測試。原因是 thala 的限制：
過程中啟動 Python、shell 或 fork，整次驗收就不算數；git 等其他子程序雖然允許，
但每次都會留下紀錄，全部測試合計會超過 1 MiB 上限。
"""
import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[3]
MIN_PASSED = 2000  # 略過的測試異常變多時，不能算通過
# 這兩項在執行緒裡啟動 git，略過訊號傳不回測試本身，只能直接排除。
THREADED_GIT_TESTS = (
    "tests/test_idempotency.py::IdempotencyPipelineTest"
    "::test_second_same_session_ingest_waits_for_lock_and_finishes_normally",
    "tests/test_importer_lock_sharding.py::ConcurrentShardStressTest"
    "::test_colliding_keys_serialize_on_same_shard_without_error",
)


class PassedTests:
    def __init__(self):
        self.nodes = set()

    def pytest_runtest_logreport(self, report):
        if report.when == "call" and report.passed:
            self.nodes.add(report.nodeid)


def skip_child_process(*_args, **_kwargs):
    pytest.skip("會啟動子程序，由 GitHub CI 驗證", allow_module_level=True)


def main():
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    subprocess.Popen.__init__ = os.fork = skip_child_process
    passed = PassedTests()
    status = pytest.main(
        [
            "-q",
            "-p",
            "no:cacheprovider",
            *(f"--deselect={test}" for test in THREADED_GIT_TESTS),
            "tests/",
            "contrib/local-harness/tests/",
        ],
        plugins=[passed],
    )
    if status == 0 and len(passed.nodes) < MIN_PASSED:
        print(f"只有 {len(passed.nodes)} 項通過，少於 {MIN_PASSED} 項，不算通過")
        return 1
    return int(status)


if __name__ == "__main__":
    raise SystemExit(main())
