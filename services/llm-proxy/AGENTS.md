# services/llm-proxy 规则

就近原则：修改本目录下的文件时，本文件与根目录 `AGENTS.md` 同时适用；两者冲突时以本文件为准。

- 数据库 schema 归 `services/backend` 所有，本服务只读写已有表，不建迁移。改到 `app/models.py` 时，与后端模型对照确认字段一致（仅审查）。
- 本目录属于审查规范的 Tier 3（模型网关与用量计费），所有者见 `.github/CODEOWNERS`。

## 本地检查

与 CI 的 `llm-proxy` job 一致：

```bash
uv sync --group dev
uv run ruff check app tests
uv run pytest
```
