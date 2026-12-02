# plugins 规则

就近原则：修改本目录下的文件时，本文件与根目录 `AGENTS.md` 同时适用；两者冲突时以本文件为准。

- 后端镜像直接打包各插件的 `dist/index.cjs`。改了 `channel-staffos`、`channel-dingtalk`、`channel-learning` 的源码，必须重新构建并一起提交 `dist`（CI 兜底：`plugins` job 重新构建后比对）。
- 各插件目录的 `package.json` 由 OpenClaw 读取，依赖 `openclaw` 工作区，不能在插件目录里单独安装。构建与测试工具统一锁在本目录的 `package.json`，esbuild 固定版本以保证构建结果可复现。
- `security-layer` 的 `test_security_runtime.mts` 需要在容器内连后端运行，不在 CI 中执行。

## 本地检查

与 CI 的 `plugins` job 一致：

```bash
cd plugins
npm ci
npm test
npm run build      # 之后 git status 不应出现 dist 改动，除非本次改了源码
```
