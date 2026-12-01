# deploy/ — 发版与部署工具

StaffOS 的发版和部署使用独立入口管理：`release.sh` 只负责版本制品和 GitHub Release，`deploy.sh` 只负责把已存在镜像 tag 更新到 K8s，`init.sh` 只负责首次初始化环境。

## 目录结构

```
deploy/
├── release.sh         # 发版：构建镜像、推送、git tag、GitHub Release
├── deploy.sh          # 部署：更新 K8s Deployment 到指定 tag
├── init.sh            # 初始化：Namespace、Secret、基础 Deployment/Service
├── migrate-instance-data.sh  # 一次性：存量实例数据目录迁到 volumes/instances
├── lib/               # 共享函数
├── .env.local         # 本地部署配置（不进 git）
├── k8s/               # K8s Deployment / Service / Ingress 清单
└── mirrors/           # 构建镜像源预设
```

## 前置配置

创建 `deploy/.env.local`（已被 `.gitignore` 忽略）：

```bash
REGISTRY="<YOUR_REGISTRY>/<YOUR_NAMESPACE>"
PUBLIC_REGISTRY="<PUBLIC_REGISTRY>/<PUBLIC_NAMESPACE>"  # 可选
KUBE_CONTEXT="<YOUR_KUBECTL_CONTEXT>"
```

`PUBLIC_REGISTRY` 可选。配置后，backend/portal/proxy/workbench 使用 `PUBLIC_REGISTRY`；未配置时所有组件使用 `REGISTRY`。

其他前提：

- Docker Desktop 运行中，且已登录容器镜像仓库
- `kubectl` 已配置目标集群上下文
- 目标 Namespace 和 `cr-pull-secret` 已存在，或先运行 `init.sh`
- `gh` CLI 已安装并认证（仅 `release.sh` 需要）

## 发版

创建版本制品：

```bash
./deploy/release.sh create v0.5.0
./deploy/release.sh finalize v0.5.0
```

`create` 会构建并推送版本镜像、生成 changelog、创建/更新 git tag，并创建 GitHub Pre-release。它不会执行 K8s 部署。

将 GitHub Release 标记为正式版：

```bash
./deploy/release.sh finalize v0.5.0
```

`finalize` 只更新 GitHub Release 状态，不触碰 K8s。

## 部署

部署只使用已存在镜像 tag，`--tag` 必填：

```bash
./deploy/deploy.sh deploy --tag v0.5.0 --staging --context <CTX>
./deploy/deploy.sh deploy backend --tag v0.5.0 --staging --context <CTX>
./deploy/deploy.sh deploy workbench --tag v0.5.0 --staging --context <CTX>
./deploy/deploy.sh deploy proxy --tag v0.5.0 --staging --context <CTX>
./deploy/deploy.sh deploy --tag v0.5.0 --prod --context <CTX>
```

生产部署会先展示当前镜像和目标镜像，并要求交互确认。部署脚本不构建镜像、不推送镜像、不修改 GitHub Release。

## 首次初始化

```bash
./deploy/init.sh --staging --context <CTX>
./deploy/init.sh --prod --context <CTX>
./deploy/init.sh --env-file path/to/.env --staging --context <CTX>
```

初始化会创建 Namespace、写入后端 Secret，并应用基础 Deployment/Service 清单。Ingress 仍需配置域名后手动 apply：

```bash
kubectl --context <CTX> -n <NS> apply -f deploy/k8s/ingress.yaml
```

## 标准流程

Staging 验证：

```bash
./deploy/release.sh create v0.5.0
./deploy/deploy.sh deploy --tag v0.5.0 --staging --context <CTX>
```

生产发布：

```bash
./deploy/deploy.sh deploy --tag v0.5.0 --prod --context <CTX>
./deploy/release.sh finalize v0.5.0
```

## 镜像标签格式

- 日常测试版本：`YYYYMMDD-<git-short-hash>` 或显式版本号
- 正式版本：语义化版本，例如 `v0.1.0-beta.1`、`v0.1.0`

## 部署目标

| 目标 | 说明 |
|------|------|
| backend | 后端 API 服务 |
| portal | Portal 前端 |
| workbench | 智能工作台前端 |
| proxy | LLM Proxy 服务 |

## 存量实例数据目录迁移

`ad212c1e` 把实例数据目录归拢到 `<项目根>/volumes/instances` 之后，存量部署若没有按
提交说明在 `.env` 里把 `STAFFOS_DATA_DIR` 写死为老的绝对路径，后端就会改读新目录，
而已建好的实例容器 bind mount 仍指着 `~/.staffos/docker-instances` —— 两边脱钩。

**症状**：智能体的技能列表突然变空（引擎自带的和平台装的一起消失），`instance_skills`
里大批 `installed` 记录在同一秒被软删；改人设、装技能、配 MCP 都「成功」但引擎读不到。
根因是平台扫技能扫到的是空目录，`get_instance_skills` 把找不到文件的记录当 stale 清掉。
`docker compose restart` 不重写 compose，所以这个状态永远不会自愈。

**确认**：比对两个路径就知道有没有中招。

```bash
docker inspect <实例容器名> --format '{{range .Mounts}}{{if eq .Type "bind"}}{{.Source}}{{end}}{{end}}'
docker exec <backend容器> sh -c 'ls /staffos-data/<slug>/data/skills'
```

**修复**：`migrate-instance-data.sh` 把老目录整体搬到新目录、改写每个实例自己的
`docker-compose.yml`、再重建容器。两个目录在同一分区时 `mv` 是秒级 rename，不拷数据。

```bash
./deploy/migrate-instance-data.sh                        # dry-run，先看清单
./deploy/migrate-instance-data.sh --apply --only <slug>  # 先试点一个
./deploy/migrate-instance-data.sh --apply                # 全量：bind 仍指老路径的容器
./deploy/migrate-instance-data.sh --apply --orphans      # 已删实例遗留的孤儿数据目录
```

`builtin-host-1`（shared-host 的数据目录）不参与迁移 —— 它已经挂在新路径上正常服务，
老路径下那份是归拢之前的陈旧副本，合并回去会覆盖正在用的数据。

被误删的 `InstanceSkill` 记录不用手工恢复：技能文件回到位后，下次打开技能页
`get_instance_skills` 会把软删记录认回来。
