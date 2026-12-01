# StaffOS

[English](README.md) · [文档索引](docs/README.md) · [版本发布](https://github.com/staff-os/StaffOS/releases)

StaffOS 是管理 AI 智能体的 Web 工作台。你可以在网页上配置实例、查看运行状态和日志，并通过统一的代理转发模型请求。仓库提供工作台、管理 API 和模型代理的源码；运行智能体的引擎镜像需要另外准备。

## 使用 Docker Compose 启动

准备一台能运行 Linux/AMD64 容器的 Docker 主机。默认启动五个服务：`workbench` 提供网页，`staffos-backend` 管理实例，`postgres` 保存数据，`llm-proxy` 转发模型请求，`shared-host` 运行智能体。

1. 将 `.env.example` 复制为 `.env`。设置 `POSTGRES_PASSWORD`，并同步修改 `DATABASE_URL` 中的密码。为 `JWT_SECRET`、`ENCRYPTION_KEY` 和 `LLM_PROXY_PLATFORM_KEY` 分别生成新值。Compose 会把同一平台密钥传给后端和代理，不要提交 `.env`。
2. 将 `SHARED_HOST_IMAGE` 设为本机已有或有权拉取的兼容镜像。示例名称不代表镜像已公开发布，具体要求见[镜像与数据目录说明](docs/guides/public-setup.md)。
3. 在仓库根目录校验配置，然后构建并启动服务：

```sh
docker compose config --quiet
docker compose up -d --build
docker compose ps
```

默认访问 `http://localhost`；修改了 `PORTAL_PORT` 就使用对应端口。如果网页能打开但智能体不能对话，可用 `docker compose logs --tail=100 shared-host llm-proxy` 分别检查引擎和模型代理。网页能打开不等于模型调用已成功。

## 部署前注意

- 后端挂载了宿主机的 Docker socket。请使用受信任的主机，限制管理 API 的访问范围，对外开放前核对端口映射。
- 数据库、实例文件及代理 CLI 状态默认保存在 `volumes/` 下。升级前备份实际挂载的目录，包括改过的路径。
- 本版面向全新安装。旧服务名、数据路径、API 密钥和环境配置不会自动迁移。

[贡献指南](CONTRIBUTING.md) · [上游版权与第三方许可](docs/upstream-notices.md)
