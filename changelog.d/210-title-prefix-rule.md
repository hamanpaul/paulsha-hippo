---
type: fix
---
- 以「Task」「Report」「Todo」開頭的一般標題不再被判為空泛。先前這類標題會觸發標題修正，修正後仍以這些詞開頭時，整個 session 會被擱置。字首規則改為只套用在 slug（純 ASCII、不含空白），例如 `task-cockpit-swap`；檢索索引與 `hippo index verify` 使用相同規則。
