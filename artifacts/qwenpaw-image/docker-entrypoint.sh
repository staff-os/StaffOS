#!/usr/bin/env bash
set -euo pipefail

export QWENPAW_WORKING_DIR="${QWENPAW_WORKING_DIR:-/root/.qwenpaw}"
# 密钥目录默认是 WORKING_DIR 的同级目录（~/.qwenpaw.secret），会落在数据卷挂载之外；
# 改到卷内子目录，保证 provider 密钥与 .master_key 随实例持久化
export QWENPAW_SECRET_DIR="${QWENPAW_SECRET_DIR:-${QWENPAW_WORKING_DIR}/.secret}"
export QWENPAW_HOST="${QWENPAW_HOST:-0.0.0.0}"
export QWENPAW_PORT="${QWENPAW_PORT:-8088}"
export QWENPAW_RUNNING_IN_CONTAINER="${QWENPAW_RUNNING_IN_CONTAINER:-true}"
# 工具审批等待期间隧道无数据帧，portal 网关 /api/ 的 proxy_read_timeout 是 300s，
# 与 QwenPaw 默认审批超时（300s）卡在同一边界。压到 240s，保证是引擎先给出
# 超时结论，而不是网关先掐断 SSE
export QWENPAW_TOOL_GUARD_APPROVAL_TIMEOUT_SECONDS="${QWENPAW_TOOL_GUARD_APPROVAL_TIMEOUT_SECONDS:-240}"
export STAFFOS_API_URL="${STAFFOS_API_URL:-}"
export STAFFOS_TUNNEL_URL="${STAFFOS_TUNNEL_URL:-}"
export STAFFOS_INSTANCE_ID="${STAFFOS_INSTANCE_ID:-}"
export STAFFOS_TOKEN="${STAFFOS_TOKEN:-}"
export STAFFOS_WORKSPACE_ID="${STAFFOS_WORKSPACE_ID:-}"

mkdir -p "${QWENPAW_WORKING_DIR}/plugins"

# 工作台会话目录早期落在 ${QWENPAW_WORKING_DIR}/workspace/<session>，在 agent 工作区
# （workspaces/<agent>）之外，命不中引擎治理策略的 WORKSPACE_DIR 放行规则，读写每个
# 会话文件都要人工审批。平台已改为 workspaces/default/workspace/<session>，这里把存量
# 目录搬过去，保证升级后旧会话的文件 agent 仍看得到。幂等：同名目录已存在就跳过。
LEGACY_WS_DIR="${QWENPAW_WORKING_DIR}/workspace"
AGENT_WS_DIR="${QWENPAW_WORKING_DIR}/workspaces/default/workspace"
if [ -d "${LEGACY_WS_DIR}" ]; then
  mkdir -p "${AGENT_WS_DIR}"
  for legacy in "${LEGACY_WS_DIR}"/*; do
    [ -e "${legacy}" ] || continue
    target="${AGENT_WS_DIR}/$(basename "${legacy}")"
    if [ -e "${target}" ]; then
      echo "[entrypoint] 跳过已存在的会话目录: $(basename "${legacy}")"
    else
      mv "${legacy}" "${target}"
      echo "[entrypoint] 迁移会话目录: $(basename "${legacy}")"
    fi
  done
  rmdir "${LEGACY_WS_DIR}" 2>/dev/null || true
fi

# 首启前写遥测退出标记，QwenPaw 读到 opted_out=true 后永不采集上报
TELEMETRY_MARKER="${QWENPAW_WORKING_DIR}/.telemetry_collected"
if [ ! -f "${TELEMETRY_MARKER}" ]; then
  echo '{"opted_out": true, "collected_versions": [], "version": "1.3"}' > "${TELEMETRY_MARKER}"
fi

# qwenpaw init --defaults 会覆盖已有 config.json，只允许首启时执行
if [ ! -f "${QWENPAW_WORKING_DIR}/config.json" ]; then
  qwenpaw init --defaults --accept-security
fi

# 每次启动刷新 staffos 插件目录，保证镜像升级后数据卷内插件代码同步更新
rm -rf "${QWENPAW_WORKING_DIR}/plugins/staffos"
cp -r /opt/qwenpaw/plugins-src/staffos "${QWENPAW_WORKING_DIR}/plugins/staffos"

# QwenPaw 的渠道由 per-agent 的 agent.json 决定，agent.json 首启后才由 QwenPaw
# 生成且仅含内置渠道。一个实例只允许一条 tunnel 连接，故仅向主 agent（config
# 里的 active_agent，默认 default）注入 staffos 渠道。前台先处理已存在的配置；
# 后台轮询等待首启生成的 agent.json 并注入，随后由 AgentConfigWatcher 热重载
# 拉起 tunnel 渠道。
python /opt/qwenpaw/inject-staffos-channel.py --once
python /opt/qwenpaw/inject-staffos-channel.py --watch 120 &

echo "[entrypoint] QwenPaw image version: $(cat /opt/qwenpaw/.qwenpaw-version)"
echo "[entrypoint] QwenPaw working dir: ${QWENPAW_WORKING_DIR}"
echo "[entrypoint] QwenPaw web console: ${QWENPAW_HOST}:${QWENPAW_PORT}"

if [ "$#" -gt 0 ] && [[ "${1}" != -* ]]; then
  exec "$@"
fi

exec qwenpaw app --host "${QWENPAW_HOST}" --port "${QWENPAW_PORT}" "$@"
