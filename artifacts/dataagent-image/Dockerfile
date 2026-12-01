# 构建上下文为仓库根目录（需 COPY bridges/dataagent/ 和 artifacts/dataagent-image/），由 build.sh 统一处理
#
# 本镜像是**上游 DataAgent 业务镜像的薄派生层**：只叠加 StaffOS bridge 与平台
# 接入配置，不重建 Bun / Python / 技能依赖那一层——那些由上游
# `registry.example.com/upstream/data-agent` 及其 base 镜像负责，重复维护
# 只会两边漂移。
ARG DATAAGENT_VERSION=1.4.8
ARG DATAAGENT_ARCH=amd64
ARG DATAAGENT_IMAGE_REPOSITORY=registry.example.com/upstream/data-agent
FROM ${DATAAGENT_IMAGE_REPOSITORY}:${DATAAGENT_VERSION}-${DATAAGENT_ARCH}

ARG IMAGE_VERSION=v0.1.0

USER root

# 平台的 RemoteFS（`app/services/nfs_mount.py`）把所有相对路径都拼在 `/root/` 下，
# 三个既有引擎的数据目录也都是 `/root/.<engine>`。上游可以使用不同的数据目录 并以 dataagent(10001) 用户运行，两者对不上：平台
# `kubectl exec` 进去是 root，写出来的技能/配置文件 dataagent 用户改不动。
#
# 因此本镜像统一改回「root 运行 + 数据在 /root」，与 openclaw / hermes / qwenpaw
# 一致，代价是不走上游 entrypoint 的 gosu 降权分支（见 docker-entrypoint.sh）。
# 「自动执行」档位（approval_level=off）映射到引擎的 bypassPermissions，引擎据此用
# `--dangerously-skip-permissions` 起 CLI。而 CLI 的 `src/setup.ts` 有一道硬门：带这
# 个 flag 且 `getuid() === 0` 时，除非 IS_SANDBOX=1 或 DATA_AGENT_BUBBLEWRAP，否则
# 直接 process.exit(1)。上面那段注释已经说明本镜像为什么必须 root 运行，于是这道门
# 必然触发——不设这个变量，选「自动执行」的效果是 CLI 起不来，而不是放行。
#
# IS_SANDBOX=1 正是上游为容器场景留的出口（源码注释：`Allow root if in a sandbox`）。
# 前提是这里确实是容器：一实例一容器一 workspace，边界就是容器本身，与用户主动选择
# 「允许智能体自主完成多数操作」是同一个信任级别。它只在 bypassPermissions 这条路上
# 起作用，另外两档（smart / strict）照常逐次审批。
ENV IS_SANDBOX=1 \
    HOME=/root \
    DATA_AGENT_DATA_DIR=/root \
    DATA_AGENT_HOME_DIR=/root \
    DATA_AGENT_CONFIG_DIR=/root/.data-agent \
    AGENT_CONFIG_DIR=/root/.data-agent \
    DATA_AGENT_DEFAULT_WORKSPACE=/root/.data-agent/workspace \
    SERVER_PORT=3456 \
    SERVER_HOST=0.0.0.0

# bridge 以 DataAgent IM Adapter 的形态交付：落在 adapters/ 下，就能用相对路径
# import 隔壁的 adapters/common（ws-bridge、心跳、会话恢复、串行队列），
# 与 feishu / wechat / dingtalk 三个 adapter 完全同构。
COPY bridges/dataagent/src/ /app/adapters/staffos/

COPY artifacts/dataagent-image/inject-staffos-adapter.js /opt/staffos/inject-staffos-adapter.js
COPY artifacts/dataagent-image/list-enabled-adapters.js /opt/staffos/list-enabled-adapters.js
COPY artifacts/dataagent-image/patch-session-key-header.js /opt/staffos/patch-session-key-header.js
COPY artifacts/dataagent-image/docker-entrypoint.sh /opt/staffos/docker-entrypoint.sh
RUN sed -i 's/\r$//' /opt/staffos/docker-entrypoint.sh \
    && chmod +x /opt/staffos/docker-entrypoint.sh \
    && echo "${IMAGE_VERSION}" > /opt/staffos/.dataagent-version \
    # 构建期就确认 bridge 能解析到 adapters/common，别等实例跑起来才发现路径不对
    && test -f /app/adapters/common/ws-bridge.ts \
    && test -f /app/adapters/staffos/index.ts \
    # entrypoint 会按 adapters.json 拉起这两个 IM adapter；上游挪了目录的话，
    # 症状是渠道配了却永远不上线，只在日志里留一行 bun 的报错。
    && test -f /app/adapters/feishu/index.ts \
    && test -f /app/adapters/dingtalk/index.ts \
    # 托管级权限策略靠 entrypoint 把 /etc/dataagent/managed-settings.d 软链到数据
    # 目录。上游若改掉这个路径、或不再读 drop-in 目录，症状是「平台下发的策略
    # 静默不生效」——只有 deny 悄悄没了，界面上什么都看不出来。构建期钉死。
    && grep -q "'/etc/dataagent'" /app/src/utils/settings/managedPath.ts \
    && grep -q managed-settings.d /app/src/utils/settings/managedPath.ts \
    && grep -q getManagedSettingsDropInDir /app/src/utils/settings/settings.ts \
    # 引擎的就绪自检（runtimeReadiness.ts）拿这几个路径做 stat + access，
    # 不查 PATH。上游挪了目录而 entrypoint 里的绝对路径没跟着改的话，
    # 结果是 /health/ready 恒 503、server 起不来——那种失败要到部署才看得见，
    # 所以在这里就钉死：路径对不上直接让 build 失败。
    && test -x /opt/dataagent/python-runtime/bin/python3 \
    && test -x /opt/dataagent/tools/node/bin/node \
    && test -x /opt/dataagent/tools/bun/bin/bun \
    && test -f /app/bin/dataagent

# 细粒度日志审计要能从会话钻到每一次模型请求，而发请求的是引擎 spawn 出来的子进程，
# bridge 不在那条链路上。补丁让引擎按 workDir 末段带上平台会话键，llm-proxy 记账时
# 直接落库（见 docs/细粒度日志审计.md §6）。上游仓库不归本项目改，所以收口在这里。
# 补丁自带锚点校验：上游动了那个函数就让 build 失败，而不是静默不生效 ——
# 静默的症状是「审计里所有调用都归不了位」，那要到线上排查时才发现。
ARG DATAAGENT_HEADER_SOURCE
RUN /opt/dataagent/tools/node/bin/node /opt/staffos/patch-session-key-header.js "${DATAAGENT_HEADER_SOURCE:?set DATAAGENT_HEADER_SOURCE}"

EXPOSE 3456
WORKDIR /app

STOPSIGNAL SIGTERM
# 上游镜像的 HEALTHCHECK 指向 127.0.0.1:3456/health/ready，端口未改，继承即可。
ENTRYPOINT ["/opt/staffos/docker-entrypoint.sh"]
