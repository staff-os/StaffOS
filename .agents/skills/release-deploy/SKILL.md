---
name: release-deploy
description: 为 StaffOS 的发版、预发布、部署、转生产或环境初始化准备命令和只读前置检查。输出操作确认清单，由用户手动执行命令。
---

# StaffOS 发版与部署

从仓库根目录工作。先读[部署说明](../../../deploy/README.md)与[运行与部署规范](../../../docs/engineering/operations.md)，并核对当前分支上相应脚本的参数。镜像构建与推送、发版、初始化、集群部署和转生产操作均由用户手动执行。

## 确认意图与前置条件

1. 确定操作、版本或镜像标签、组件和镜像源。全量部署覆盖 `backend`、`workbench` 和 `proxy`。涉及 K8s 时确认目标环境、上下文和命名空间。
2. 用 `git status --short`、`git log -1 --oneline` 和 `git tag --list` 核对工作区、当前提交和本地标签。发版时按需只读检查远程标签、GitHub Release 和镜像是否存在，分别报告结果。已存在的发版产物可能被脚本重建，单独列出覆盖影响。
3. 按操作核对镜像仓库登录、`gh` 授权、K8s 凭证和已有环境的命名空间。按部署说明核对本地 `.env.local` 中所需的配置项是否存在。组件镜像使用 `PUBLIC_REGISTRY`，没有配置时回退到 `REGISTRY`。
4. 列出操作、版本、提交、目标组件和环境、镜像去向、前置检查结果及预期变更。说明无法验证的项目。涉及覆盖或破坏性变更时逐项确认，再提供可复制命令。

## 命令速查

以下占位符须替换为已确认的实际值。各脚本的选项以当前源码为准。

```bash
# 构建并推送版本镜像、创建标签和 GitHub Pre-release
./deploy/release.sh create <VERSION>

# 使用已有版本镜像更新预发环境
./deploy/deploy.sh deploy <COMPONENT> --tag <TAG> --staging --context <CONTEXT>

# 使用已验证的版本镜像更新生产环境
./deploy/deploy.sh deploy <COMPONENT> --tag <TAG> --prod --context <CONTEXT>

# 将 GitHub Pre-release 标记为正式版
./deploy/release.sh finalize <VERSION>

# 首次初始化命名空间和基础资源
./deploy/init.sh --staging --context <CONTEXT>
```

- 创建版本时，按需要添加 `--mirrors cn`（镜像源预设）、`--no-cache`（跳过构建缓存）或 `--skip-proxy`（跳过代理组件）。
- 日常构建并部署或仅构建时，可用 `deploy/cli.sh deploy`，明确环境和上下文，并按需加 `--build-only`。部署已有标签优先用独立的 `deploy/deploy.sh`。
- 只需要把已验证的镜像转到生产时，使用上述生产部署命令。需要一并把 GitHub Release 改为正式版时，再执行 `finalize`。
- 初始化可用 `--env-file` 指定配置。仅在用户明确确认跳过 Secret 差异确认后才提供 `--force`。
