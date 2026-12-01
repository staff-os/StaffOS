# common/ — DataAgent `adapters/common` 的类型替身

本目录**只有 `.d.ts`，没有实现**，仅供平台仓库里 `tsc --noEmit` 独立跑通。

运行时的真实实现来自 DataAgent 仓库的 `adapters/common/`：镜像构建把
`bridges/dataagent/src/` COPY 到 `/app/adapters/staffos/`，于是
`src/*.ts` 里的 `../common/xxx.js` 在容器内解析到 `/app/adapters/common/xxx.ts`，
与 feishu / wechat / dingtalk 三个 adapter 完全同构（本目录不进镜像）。

维护约定：DataAgent 的 `adapters/common/` 变了，就同步改这里的类型；
类型对不上时 `bun run typecheck` 会当场报错，而不是等镜像跑起来才发现。
