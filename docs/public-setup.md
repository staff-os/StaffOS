# StaffOS 公开源码版部署说明 / Source distribution

目标仓库：[staff-os/StaffOS](https://github.com/staff-os/StaffOS)。部署域名示例为 `staffos.example.com`，不代表已有线上服务。本版面向全新安装，统一使用 StaffOS 命名。服务名、环境变量、通道 ID、工具名、挂载路径和 API Key 前缀均已变更。旧实例不会自动迁移，请勿直接覆盖旧部署。

本仓库提供源码，不附带可拉取的业务镜像、私有引擎、既有实例数据和站点凭据。`registry.example.com` 为示例，不是镜像服务。

- Compose：用 `docker compose build` 构建 staffos-backend、workbench、llm-proxy。`STAFFOS_IMAGE_PREFIX` 控制它们的镜像名前缀；`POSTGRES_IMAGE` 可覆盖数据库镜像。共享宿主单独设置 `SHARED_HOST_IMAGE`。
- 引擎：为 `artifacts/build.sh` 配置 `REGISTRY_HOST`、`REGISTRY_NAMESPACE`；在平台的镜像仓库设置中填写实际可用的引擎镜像。
- DataAgent 为可选集成。自行提供获授权的上游镜像，构建时指定 `DATAAGENT_IMAGE_REPOSITORY` 和 `DATAAGENT_HEADER_SOURCE`（上游镜像中 `providerRequestHeaders.ts` 的绝对路径）。派生镜像、bridge、后端及代理应配套使用。公开版本使用 `/root/.data-agent` 和 `x-staffos-session-key`。旧数据目录不会自动迁移；先离线备份，使用副本验证权限、凭证、工作区与会话归属，勿直接替换生产镜像。

Build the application images locally or configure your own registry. Engine images are not supplied; configure the shared host explicitly. The optional DataAgent integration needs an authorized upstream image and its header module path. This release targets fresh installations; service names, environment variables, channel and tool IDs, storage paths and the API key prefix have changed. Back up existing installations, reconfigure integrations and reissue keys before migration.
