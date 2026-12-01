# artifacts — 员工引擎镜像与集群制品

本目录构建 AI 员工实例运行的**引擎镜像**，并保存实例子域名路由所需的 Ingress 清单。

引擎镜像不从本仓库源码构建引擎本体：先从上游包管理器或上游镜像取得发布版本，再叠加 StaffOS 的 bridge、插件和启动脚本。平台自身的组件镜像（backend、workbench、llm-proxy）由 [deploy/](../deploy/README.md) 构建和部署，两者互不依赖：

| 入口 | 产物 |
|------|------|
| `artifacts/build.sh` | 员工引擎镜像（本文档） |
| `deploy/release.sh` | 平台组件的版本镜像、Git 标签与 GitHub Release |
| `deploy/deploy.sh` | 把指定版本的平台组件部署到 K8s |

## 目录结构

```
artifacts/
├── build.sh                 # 统一镜像构建入口（./build.sh <engine> [选项]）
├── common.sh                # 公共函数：镜像仓库命名、参数解析、docker build 封装
├── verify.sh                # OpenClaw 镜像集成验证（./verify.sh <image:tag>）
├── openclaw-image/          # OpenClaw：Dockerfile、安全层、entrypoint、Init Container、配置模板、版本检测
├── hermes-image/            # Hermes：官方 release 构建 + tunnel bridge
├── qwenpaw-image/           # QwenPaw：PyPI 安装 + staffos 目录插件，见其 README
├── dataagent-image/         # DataAgent：在上游业务镜像上叠加 bridge，见其 README
└── ingress-controller/      # Nginx Ingress Controller 清单与 TLS Secret 模板，见其 README
```

## 引擎一览

| 引擎 | 基础镜像 / 来源 | 默认版本来源 | 详细说明 |
|------|----------------|-------------|---------|
| OpenClaw | `node:22-bookworm-slim` + npm `openclaw` | npm 最新稳定版（`YYYY.M.DD`） | 本文「OpenClaw 镜像」一节 |
| Hermes | `python:3.12-slim` + GitHub `NousResearch/hermes-agent` release | 最新 release tag | `hermes-image/Dockerfile` |
| QwenPaw | `python:3.12-slim` + PyPI `qwenpaw` | PyPI 最新 2.x（正式版发布前含 beta） | [qwenpaw-image/README.md](qwenpaw-image/README.md) |
| DataAgent | 获授权的上游 data-agent 业务镜像 | 无公开版本索引，必须显式 `--version` | [dataagent-image/README.md](dataagent-image/README.md) |

DataAgent 是可选集成，上游镜像与补丁路径的配置见[公开源码版部署说明](../docs/guides/public-setup.md)。

## 构建

所有引擎使用同一个入口，省略 `--version` 时自动检测最新版：

```bash
cd artifacts
./build.sh all                                  # openclaw、hermes、qwenpaw 构建并推送（不含 dataagent）
./build.sh openclaw --version 2026.3.13         # 指定版本
./build.sh qwenpaw --build-only --skip-verify   # 仅构建，跳过验证
./build.sh dataagent --version 1.4.8            # DataAgent 必须指定版本
```

| 参数 | 说明 |
|------|------|
| `<engine>` | `openclaw` / `hermes` / `qwenpaw` / `dataagent` / `all` |
| `--version <ver>` | 指定上游版本，省略时自动检测（dataagent 除外） |
| `--build-only` | 仅构建，不推送 |
| `--skip-verify` | 跳过构建后的容器验证 |
| `--platform <amd64\|arm64>` | 目标架构，默认 `amd64`（目标集群架构） |
| `--mirrors <preset>` | 构建期包管理器镜像源预设，读取 `deploy/mirrors/<preset>.env`（如 `cn`） |
| `--with-security --base-tag <tag>` | 在已构建的 base 镜像上叠加安全层 |

脚本流程：版本检测 → 版本校验 → `docker build --platform linux/amd64` → 打 `v{version}` 标签 → 验证 → 推送。

镜像全名为 `{REGISTRY_HOST}/{REGISTRY_NAMESPACE}/staffos-{engine}:v{version}`。`REGISTRY_HOST` 与 `REGISTRY_NAMESPACE` 通过环境变量设置，默认值 `registry.example.com/staffos` 只是示例。推送前先 `docker login {REGISTRY_HOST}`。

### 安全层镜像

目前只有 `openclaw-image/` 提供 `Dockerfile.security`。安全层以已构建的 base 镜像为基础，构建上下文是**仓库根目录**：

```bash
./build.sh openclaw --version 2026.3.13 --build-only
./build.sh openclaw --with-security --base-tag v2026.3.13 --build-only
```

安全层镜像标签为 `v{version}-sec`，镜像内预设 `SECURITY_LAYER_ENABLED=true`。

### 版本检测

- 手动检查 OpenClaw：`openclaw-image/check-update.sh`，加 `--update` 时同时改写 Dockerfile 中的版本号。
- 定时检查：`.github/workflows/check-runtime-updates.yml` 每天 UTC 08:00 检查 OpenClaw 与 QwenPaw，发现新版本时创建 `chore/{engine}-{version}` PR。合并后仍需手动执行 `build.sh` 构建推送。Hermes 与 DataAgent 没有定时检查。

## OpenClaw 镜像

### 文件

| 文件 | 作用 |
|------|------|
| `Dockerfile` | 安装系统依赖与 `openclaw@${OPENCLAW_VERSION}`，预置 `/root/.openclaw/` 目录，写入版本标记 `/root/.openclaw-version` |
| `Dockerfile.security` | `FROM` base 镜像，把安全层插件复制到 `extensions/` |
| `docker-entrypoint.sh` | 生成或补全配置、注入凭证、收紧 `.openclaw` 权限，然后 `exec openclaw gateway` 前台运行 |
| `init-container.sh` | K8s Init Container：首次部署把模板拷到 PVC；版本变化时合并内置插件、补全新目录、更新版本标记，不覆盖用户插件 |
| `openclaw.json.template` | 配置模板，entrypoint 用 `envsubst` 替换 `${OPENCLAW_GATEWAY_PORT}` 等占位符 |
| `check-update.sh` | 查询 npm 最新稳定版（排除 beta、rc） |

entrypoint 在 `OPENCLAW_FORCE_RECONFIG=true` 或配置文件不存在时从模板生成 `openclaw.json`，否则只补全旧配置缺失的 `controlUi` 字段。

### 关键环境变量

| 变量 | 说明 | 默认值 |
|------|------|--------|
| `OPENCLAW_GATEWAY_PORT` | Gateway 监听端口 | `18789` |
| `OPENCLAW_GATEWAY_BIND` | 绑定策略（`lan` = 0.0.0.0） | `lan` |
| `OPENCLAW_GATEWAY_TOKEN` | Gateway 认证 Token | 必填 |
| `OPENCLAW_LOG_LEVEL` | 日志级别 | `info` |
| `OPENCLAW_FORCE_RECONFIG` | 设为 `true` 时强制从模板重建配置 | `false` |
| `OPENCLAW_CREDENTIALS_JSON` | JSON 凭证，写入 `credentials/default.json` | 可选 |
| `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` | 模型 Key | 可选 |
| `SECURITY_LAYER_ENABLED` | 安全层开关（安全层镜像预设为 `true`） | `false` |

### 集成验证

```bash
./verify.sh <image:tag>
```

依次检查：容器能保持运行；`openclaw.json` 可解析且有 `gateway.auth.token`；`/root/.openclaw` 目录完整；`openclaw gateway --help` 含 `--bind`、`--allow-unconfigured`；Gateway `18789/healthz` 可访问、SSE 端口 9721 在监听；版本标记非空。

## 常见问题

### Apple Silicon 上构建慢

脚本强制 `--platform linux/amd64`，QEMU 模拟 x86_64 会明显变慢。验证步骤需要启动 amd64 容器，可用 `--skip-verify` 跳过。

### 构建时 npm 或 pip 安装失败

`common.sh` 的 `docker_build` 会清空构建参数中的代理变量，让容器直连包仓库。网络受限时用 `--mirrors` 选择镜像源预设。

### OpenClaw 版本不存在

构建前会校验 npm 上是否存在该版本。版本号格式为 `YYYY.M.DD`，不带 `v` 前缀，可用 `npm view openclaw@<version> version` 手动确认。

### 改了 `bridges/` 的代码，实例上没生效

bridge 和插件是**构建时打进引擎镜像**的，不由平台在运行时下发。以 QwenPaw 为例，`bridges/qwenpaw/` 被复制到镜像的 `/opt/qwenpaw/plugins-src/staffos`，entrypoint 每次启动都会把它整个覆盖到工作目录的 `plugins/staffos`。所以：

- 改了仓库代码但没重建镜像，实例仍跑旧版本；
- 直接改容器里工作目录的插件，重启后会被冲掉（临时验证要改 `/opt/qwenpaw/plugins-src/` 那一份）；
- 镜像标签跟随上游引擎版本，bridge 改了标签不变，排查时要进容器核对实际代码，不能只看仓库。

这类问题常表现为**静默失效**：插件加载成功、实例与通道状态正常，只有部分工具没有暴露给智能体，引擎日志里有 `Failed to register tool` 一类错误。排查方式：

```bash
docker exec <instance-container> grep -E "Failed to register tool" /root/.qwenpaw/qwenpaw.log
docker exec <instance-container> wc -l /opt/qwenpaw/plugins-src/staffos/tools.py
wc -l bridges/qwenpaw/tools.py
```

改完 bridge 后需重建并重新部署对应的引擎镜像。DataAgent 的做法见 [dataagent-image/README.md](dataagent-image/README.md) 的「bridge 改动必须重建镜像」。

## Nginx Ingress Controller

K8s 部署时，每个实例自动创建 Ingress 规则，用户通过 `{instance-name}.{base-domain}` 访问实例：

```
浏览器 → *.example.com DNS → 负载均衡器 → Ingress Controller (NodePort 30080/30443) → 实例 Service (:18789) → 实例 Pod
```

部署步骤见 [ingress-controller/README.md](ingress-controller/README.md)。集群侧的其他前提（StorageClass、网络连通性）见[计算后端部署指南](../docs/guides/compute-provider.md)。
