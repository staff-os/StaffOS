# 运行与部署规范

## 运行排查

- 启动服务或操作环境前，核对必需配置、外部服务、端口或依赖。存在缺项时，说明缺失项和补齐方式，保留其他可独立执行的检查。核查密钥和代理变量时只确认是否设置，避免输出真实值。
- 默认使用 Docker Compose 查看容器状态、日志和实际配置。确认目标部署在 K8s 后，再核对 Deployment、Pod 状态、容器详情、日志、事件、镜像架构、存储与网络。配置和环境变量按需查看并对敏感值脱敏。
- 引擎内部行为以目标版本源码为准。需要时追踪从请求入口到技能加载、上下文构建或配置生效的调用链，并结合实际运行结果。仓库无 OpenClaw 和 Hermes 的本地源码副本，获取不到目标版本证据时说明不确定处。
- 镜像构建、运行和拉取在支持平台参数的命令中显式指定 `--platform linux/amd64`。新增共享基础设施依赖前先确认，后端继续使用 PostgreSQL。

## K8s 与部署

- 用 `kubectl config get-contexts` 查看可用上下文，确认本次目标。对集群的每条命令显式加 `--context <context>`，对命名空间资源加 `-n <namespace>`。避免改变 kubeconfig 的全局默认上下文。不确定目标时先确认。
- 给出部署命令时写明实际目标上下文和 `--staging` 或 `--prod`。按[部署入口和环境配置](../../deploy/README.md)确认对应命名空间。首次初始化可以创建命名空间，已有环境部署前核对命名空间及所需资源。
- 删除、替换、扩缩容、修改资源或在容器中执行写操作前，逐项确认目标、操作和影响。数据库清空或重命名、DNS 改动、镜像标签删除、存储目录迁移和可能丢失改动或改写 Git 历史的命令同样逐项确认。
- 镜像构建与推送、发版、初始化、部署及滚动更新命令由用户手动执行。准备命令时参照[发版与部署技能](../../.agents/skills/release-deploy/SKILL.md)。

## 代理与网络

代理环境中，外部制品和 API 按需走 HTTP 代理，内部集群、数据库、NFS 与本机回环应绕过代理。大小写两种 `no_proxy`、`NO_PROXY` 设置相同的目标列表，包含环境实际使用的内网段和主机。在容器中补齐 Pod 和 Service 网段。避免用通配所有目标的方式禁用代理。

外部下载失败时检查代理是否已设置，内部连接失败时检查绕过列表和客户端是否支持 CIDR。Docker 构建需要代理时一并传入 HTTP、HTTPS 与绕过配置。用目标请求验证连接行为，避免输出代理凭证。

## 实例引擎与计算后端

- 从 [RuntimeSpec](../../services/backend/app/services/runtime/registries/runtime_registry.py) 读取各引擎的端口、数据目录和配置属性。新增字段或引擎时填齐内置注册信息。网关端口经 `InstanceComputeConfig.gateway_port` 传给计算后端。
- 通用服务通过 `ComputeProvider` 或 `RemoteFS` 调用。改接口签名或实例操作时检查 [K8s、Docker 和 Process 实现](../../services/backend/app/services/runtime/compute/)。文件操作核对 [PodFS 与 DockerFS](../../services/backend/app/services/nfs_mount.py) 的签名和返回格式。
- 使用 NFS 文件中的容器绝对路径前，按对应挂载根目录转换为宿主路径。路径不存在时记录可定位问题的日志。
- 优先用[现有 JSONC 工具](../../services/backend/app/utils/jsonc.py)解析可能包含注释的配置。若在脚本中实现解析，先去掉 JSONC 注释再交给标准 JSON 解析器，写回时生成标准 JSON。
