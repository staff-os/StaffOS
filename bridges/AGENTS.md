# bridges 规则

就近原则：修改本目录下的文件时，本文件与根目录 `AGENTS.md` 同时适用；两者冲突时以本文件为准。

- 三个 bridge 只透传消息，不碰消息文本。判断引擎行为要读引擎源码，不能从 bridge 代码反推（根 `AGENTS.md`「引擎源码」）。
- 协议改动属于审查规范的 Tier 2，需与对应引擎版本核对（D4.3）。

## 本地检查

与 CI 的 `bridges` job 一致；`dataagent` 是否保留尚未确定，暂未接入 CI。

```bash
# hermes
cd bridges/hermes
uv sync --group dev
uv run ruff check src tests
uv run pytest

# qwenpaw：运行时依赖由引擎镜像提供，测试工具见 requirements-dev.txt
cd bridges/qwenpaw
uv run --no-project --with-requirements requirements-dev.txt ruff check .
uv run --no-project --with-requirements requirements-dev.txt python -m pytest tests

# dataagent
cd bridges/dataagent
bun run typecheck
bun test
```
