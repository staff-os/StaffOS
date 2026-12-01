#!/usr/bin/env bash
set -euo pipefail

# DataAgent + StaffOS bridge 的容器入口。
#
# 与 hermes 镜像同构：先把引擎 server 拉到后台，再 exec bridge 顶到 PID 1
# 之后的前台位置。bridge 退出即容器退出，交给编排层重启。
#
# 不复用上游 scripts/docker-entrypoint.sh：它以 root 起、随后 gosu 降权到
# dataagent(10001)。平台的 RemoteFS 是以 root 走 kubectl exec 写文件的，降权后
# 引擎改不动平台写进去的技能与配置。这里统一 root 运行，与其余三个引擎一致。

export DATA_AGENT_DATA_DIR="${DATA_AGENT_DATA_DIR:-/root}"
export DATA_AGENT_HOME_DIR="${DATA_AGENT_HOME_DIR:-/root}"
export AGENT_CONFIG_DIR="${AGENT_CONFIG_DIR:-${DATA_AGENT_DATA_DIR}/.data-agent}"
export DATA_AGENT_CONFIG_DIR="${DATA_AGENT_CONFIG_DIR:-${AGENT_CONFIG_DIR}}"
export DATA_AGENT_DEFAULT_WORKSPACE="${DATA_AGENT_DEFAULT_WORKSPACE:-${AGENT_CONFIG_DIR}/workspace}"
export SERVER_HOST="${SERVER_HOST:-0.0.0.0}"
export SERVER_PORT="${SERVER_PORT:-3456}"

# 上游 base 镜像把运行时装在 /opt/dataagent 下，PATH 由 entrypoint 负责拼。
#
# 这批绝对路径必须逐个照抄上游 scripts/docker-entrypoint.sh：引擎的就绪自检
# （docker-runtime/runtimeReadiness.ts 的 executableCheck）是 stat +
# access 走文件系统解析、**不查 PATH** 的。少设一个，兜底值就会是裸命令名，相对
# cwd=/app 解析成 /app/python3 之类的不存在路径，于是 /health/ready 永远 503，
# DockerRuntimeLifecycle.prepare() 还会直接 throw 把 server 带崩。
# 本文件不复用上游 entrypoint（见顶部说明），这批变量就得自己接过来。
export DATA_AGENT_TOOLS_DIR="${DATA_AGENT_TOOLS_DIR:-/opt/dataagent/tools}"
export DATA_AGENT_BUN_PATH="${DATA_AGENT_BUN_PATH:-/opt/dataagent/tools/bun/bin/bun}"
export DATA_AGENT_NODE_PATH="${DATA_AGENT_NODE_PATH:-/opt/dataagent/tools/node/bin/node}"
export DATA_AGENT_PYTHON_PATH="${DATA_AGENT_PYTHON_PATH:-/opt/dataagent/python-runtime/bin/python3}"
export DATA_AGENT_OFFICECLI_PATH="${DATA_AGENT_OFFICECLI_PATH:-/opt/dataagent/tools/officecli/bin/officecli}"
export DATA_AGENT_LITEPARSE_PATH="${DATA_AGENT_LITEPARSE_PATH:-/opt/dataagent/python-runtime/bin/lit}"
export DATA_AGENT_RIPGREP_PATH="${DATA_AGENT_RIPGREP_PATH:-/opt/dataagent/tools/ripgrep/bin/rg}"
export DATA_AGENT_TIMEZONE="${DATA_AGENT_TIMEZONE:-Asia/Shanghai}"
export DATA_AGENT_DOCKER_RUNTIME="${DATA_AGENT_DOCKER_RUNTIME:-1}"
export DATA_AGENT_DOCKER_HOST="${DATA_AGENT_DOCKER_HOST:-host.docker.internal}"
export PYTHONUSERBASE="${PYTHONUSERBASE:-${AGENT_CONFIG_DIR}/python-user}"
export PIP_CONFIG_FILE="${PIP_CONFIG_FILE:-/opt/dataagent/python-runtime/pip.conf}"
export PYTHONDONTWRITEBYTECODE="${PYTHONDONTWRITEBYTECODE:-1}"
export PATH="${PYTHONUSERBASE}/bin:/opt/dataagent/tools/bun/bin:/opt/dataagent/tools/node/bin:/opt/dataagent/python-runtime/bin:/opt/dataagent/tools/officecli/bin:/opt/dataagent/tools/ripgrep/bin:${PATH}"

# 使用平台注入的实例身份。
export STAFFOS_API_URL="${STAFFOS_API_URL:-}"
export STAFFOS_TUNNEL_URL="${STAFFOS_TUNNEL_URL:-}"
export STAFFOS_INSTANCE_ID="${STAFFOS_INSTANCE_ID:-}"
export STAFFOS_TOKEN="${STAFFOS_TOKEN:-}"
export STAFFOS_WORKSPACE_ID="${STAFFOS_WORKSPACE_ID:-}"

# 把平台的实例 id 也透给引擎，让它的数据目录租约能**续租**而不是抢租。
#
# 引擎的 `InstanceLease` 现在用 `options.instanceId || crypto.randomUUID()`，而
# `dockerRuntimeLifecycle.createLease()` 压根没传这个字段，于是每次启动都是一个新
# 的随机 id。重启后新进程与租约里记的 id 对不上，只能等 30 秒 stale 窗口过期才敢
# 接管——滚动更新期间新 Pod 因此会 CrashLoopBackOff 一到两次。
#
# 上游的最小改动是在 `createLease()` 里多传一个字段（`this.env` 已经在手边）：
#
#   instanceId: this.env.DATA_AGENT_INSTANCE_ID?.trim() || undefined
#
# 有了它，重启的是同一个实例、id 不变，`acquire()` 里
# `current.instanceId === this.instanceId` 那条分支直接续租，不必等过期。
# 这里先把变量备好：老镜像不认它只是忽略，新镜像认了立刻生效。
export DATA_AGENT_INSTANCE_ID="${DATA_AGENT_INSTANCE_ID:-${STAFFOS_INSTANCE_ID}}"

# bridge 调 /api/sessions、/ws/:id、/api/providers 都要过产品鉴权
# （auth/authPolicy.ts）。用一次性随机 token 让 bridge 免票，
# 该 token 只存在于本容器进程环境里，不落盘也不出容器。
if [ -z "${DATA_AGENT_ADAPTER_AUTH_TOKEN:-}" ]; then
  DATA_AGENT_ADAPTER_AUTH_TOKEN="$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')"
fi
export DATA_AGENT_ADAPTER_AUTH_TOKEN

mkdir -p \
  "${AGENT_CONFIG_DIR}" \
  "${AGENT_CONFIG_DIR}/skills" \
  "${AGENT_CONFIG_DIR}/runtime" \
  "${AGENT_CONFIG_DIR}/data-agent" \
  "${AGENT_CONFIG_DIR}/staffos" \
  "${AGENT_CONFIG_DIR}/staffos/managed-settings.d" \
  "${PYTHONUSERBASE}" \
  "${DATA_AGENT_DEFAULT_WORKSPACE}"

# 托管级权限策略的落点。
#
# 引擎的 `policySettings` 是优先级最高、且它自己的编辑 UI 改不到的那一档
# （`EditableSettingSource` 明确把它排除在外）。在 Linux 上它读的是
# /etc/dataagent/managed-settings.json 与 /etc/dataagent/managed-settings.d/*.json
# ——见 src/utils/settings/settings.ts 的 loadManagedFileSettings：目录里的 *.json
# 按文件名字典序合并，且**接受软链条目**。
#
# 平台的 RemoteFS 只写得到实例数据目录（DockerFS 把所有路径都解析到那儿），
# 写不到 /etc。所以把 drop-in 目录整个软链过去：平台往数据目录里一写就生效，
# 不必重启容器（CLI 每条会话启动时重读 settings）。
#
# 上游还留了 AGENT_MANAGED_SETTINGS_PATH 这个覆盖口，但它被
# `USER_TYPE === 'ant'` 挡着，而 USER_TYPE=ant 同时会放宽 Bash 的权限判定
# （src/tools/BashTool/bashPermissions.ts 里十来处分支据它放行），为了改一个
# 路径把权限面放开是反的。软链没有这个副作用。
MANAGED_SETTINGS_SRC="${AGENT_CONFIG_DIR}/staffos/managed-settings.d"
MANAGED_SETTINGS_DST="/etc/dataagent/managed-settings.d"
mkdir -p /etc/dataagent
if [ "$(readlink "${MANAGED_SETTINGS_DST}" 2>/dev/null || true)" != "${MANAGED_SETTINGS_SRC}" ]; then
  # 已存在的真目录、或指向别处的软链都要先清掉：ln -s 到一个已存在的目录会把
  # 链接建到那个目录**里面**去，静默地不生效。
  rm -rf "${MANAGED_SETTINGS_DST}"
  ln -s "${MANAGED_SETTINGS_SRC}" "${MANAGED_SETTINGS_DST}"
fi
echo "[entrypoint] managed settings: ${MANAGED_SETTINGS_DST} -> ${MANAGED_SETTINGS_SRC}"

# 把平台身份写进 adapters.json 的 staffos 节。bridge 读配置时该节优先于
# 环境变量，控制台后续改配置也从这里生效。幂等：同键覆盖，不动其它 adapter。
node /opt/staffos/inject-staffos-adapter.js || \
  echo "[entrypoint] adapters.json 注入失败，bridge 将回退环境变量" >&2

echo "[entrypoint] DataAgent image version: $(cat /opt/staffos/.dataagent-version)"
echo "[entrypoint] config dir: ${AGENT_CONFIG_DIR}"
echo "[entrypoint] workspace:  ${DATA_AGENT_DEFAULT_WORKSPACE}"
echo "[entrypoint] server:     ${SERVER_HOST}:${SERVER_PORT}"

# 显式给了命令就照跑（调试、docker run 进容器执行单条命令）。
if [ "$#" -gt 0 ] && [[ "${1}" != -* ]]; then
  exec "$@"
fi

cd /app

bun run src/server/index.ts \
  --host "${SERVER_HOST}" \
  --port "${SERVER_PORT}" \
  --workspace "${DATA_AGENT_DEFAULT_WORKSPACE}" &
server_pid=$!

# 按 adapters.json 里的 enabled 拉起 IM adapter。
#
# 引擎只写渠道配置、不负责拉起这些进程（桌面端是由用户点「启动」的），托管环境
# 里没人点，所以由这里代劳。`enabled` 是平台的约定字段，上游的 config.ts 不读它
# ——「关掉一个渠道」的语义因此只能是「下次启动不再拉起」，改完要重启容器。
#
# 工作目录必须显式给：adapter 的 resolveUserDefaultWorkDir() 在没有这个变量时会
# 退到 PWD/cwd，而这里的 cwd 是 /app（应用代码目录）——IM 会话的文件就会写进
# 镜像自己的目录里，既不在备份范围内，也和工作台会话各写各的。
export DATA_AGENT_ADAPTER_DEFAULT_WORK_DIR="${DATA_AGENT_ADAPTER_DEFAULT_WORK_DIR:-${DATA_AGENT_DEFAULT_WORKSPACE}}"

adapter_pids=""
for adapter_id in $(node /opt/staffos/list-enabled-adapters.js); do
  bun run "/app/adapters/${adapter_id}/index.ts" &
  adapter_pids="${adapter_pids}${adapter_pids:+ }$!"
  echo "[entrypoint] IM adapter 已拉起: ${adapter_id} (pid=$!)"
done

# 交给 bridge，让它在收到 SIGTERM 时把这些进程一起带走（见 src/index.ts）。
# 不转发的话它们会被 SIGKILL，正在回复的那条 IM 消息就断在半路。
export DATA_AGENT_ADAPTER_PIDS="${adapter_pids}"

# 把 server 的 pid 交给 bridge，让它在收到 SIGTERM 时能把引擎也带走。
#
# 这里**不能用 trap**：下面一行 exec 会用 bridge 替换掉本 shell 进程，trap 随之消失。
# 此前这里确实写过一个 `trap terminate TERM INT`，它从来没有生效过——SIGTERM 直接
# 送到 PID 1（也就是 bridge），本 shell 早已不存在。exec 之后 server 变成 bridge
# 的子进程，所以由 bridge 负责转发信号并等它退出（见 src/index.ts 的 shutdown）。
export DATA_AGENT_SERVER_PID="${server_pid}"

exec bun run /app/adapters/staffos/index.ts
