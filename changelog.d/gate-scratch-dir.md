---
type: chore
---
- `tests/test_project_resolver.py` 的暫存目錄改放系統暫存區，不再建在 checkout 旁邊。thala 會搬走 worktree 旁邊未登記的目錄，導致 integration gate 有 23 項測試失敗。
