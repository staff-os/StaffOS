#!/usr/bin/env bash
# 服务管理：docker compose 服务的启动 / 停止 / 重启 / 状态 / 日志 / 镜像更新。
# 镜像构建请用 ./deploy/build.sh（--push 推送到镜像仓库）。
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$SCRIPT_DIR"

CYAN=$'\033[0;36m'
GREEN=$'\033[0;32m'
YELLOW=$'\033[0;33m'
RED=$'\033[0;31m'
RESET=$'\033[0m'

log()  { echo "${CYAN}[svc]${RESET} $*"; }
ok()   { echo "${GREEN}[svc]${RESET} $*"; }
warn() { echo "${YELLOW}[svc] WARN:${RESET} $*"; }
err()  { echo "${RED}[svc] ERROR:${RESET} $*" >&2; }

usage() {
  cat <<EOF
用法: ./deploy/service.sh <命令> [ce|ee] [选项] [服务名...]

命令:
  start     启动服务（up -d）
  stop      停止服务（保留容器与数据）
  down      停止并移除容器（数据卷保留）
  restart   重启服务
  status    查看服务状态（ps）
  logs      跟随查看日志
  update    更新镜像并重建（pull + up -d，需镜像已推送到仓库）

模式:
  (无参数)   自动检测：ee/ 目录存在 -> EE，否则 CE
  ce / ee    强制指定模式

选项:
  --version TAG     镜像标签（默认读 .env 中 STAFFOS_VERSION，其次环境变量，
                    最后回退 local)
  --tail N          logs 初始显示行数（默认 200）
  --help            显示本帮助

说明:
  - 服务名可选，缺省对全部服务操作，如: ./deploy/service.sh restart portal
  - stop / down / restart / status / logs 始终叠加全部 overlay，
    覆盖所有可能在运行的服务；start / update 仅按 --with-* 选项叠加
  - update 从镜像仓库拉取指定标签的最新镜像并重建变更的容器，数据卷保留

示例:
  ./deploy/service.sh start                        # 启动（自动检测 CE/EE）
  ./deploy/service.sh restart staffos-backend  # 重启单个服务
  ./deploy/service.sh logs portal                 # 跟随查看 portal 日志
  ./deploy/service.sh update --version v0.9.15    # 拉取 v0.9.15 镜像并重建
  ./deploy/service.sh stop                        # 停止全部服务
EOF
  exit 0
}

read_env() {
  [[ -f .env ]] || return 0
  grep -E "^${1}=" .env | tail -n1 | cut -d= -f2- || true
}

COMMAND=""
MODE=""
VERSION=""
LOG_TAIL=200
SERVICES=()

while [[ $# -gt 0 ]]; do
  case "$1" in
    start|stop|down|restart|status|logs|update)
      if [[ -n "$COMMAND" ]]; then
        SERVICES+=("$1")  # 命令之后的同名参数视为服务名
      else
        COMMAND="$1"
      fi ;;
    ce|ee)             MODE="$1" ;;
    --version)
      if [[ -z "${2:-}" || "${2:-}" == --* ]]; then
        err "--version 需要参数（如 --version v0.9.15）"
        exit 1
      fi
      VERSION="$2"; shift ;;
    --tail)
      if [[ -z "${2:-}" || ! "${2:-}" =~ ^[0-9]+$ ]]; then
        err "--tail 需要数字参数（如 --tail 500）"
        exit 1
      fi
      LOG_TAIL="$2"; shift ;;
    --help|-h)         usage ;;
    -*)                err "未知参数: $1"; usage ;;
    *)                 SERVICES+=("$1") ;;
  esac
  shift
done

if [[ -z "$COMMAND" ]]; then
  err "缺少命令"
  usage
fi

# 模式已废弃，统一运行

if [[ -z "$VERSION" ]]; then
  VERSION="$(read_env STAFFOS_VERSION)"
  VERSION="${VERSION:-${STAFFOS_VERSION:-local}}"
fi
export STAFFOS_VERSION="$VERSION"
export DOCKER_DEFAULT_PLATFORM="${BUILD_PLATFORM:-linux/amd64}"

if ! docker info &>/dev/null; then
  err "Docker 未运行或不可用，请先启动 Docker"
  exit 1
fi

# Windows（Git Bash / MSYS）创建容器的命令必须显式设置 Docker 实例数据目录
if [[ "$COMMAND" == start || "$COMMAND" == update ]]; then
  if [[ -n "${MSYSTEM:-}" || -n "${MINGW_PREFIX:-}" || "$(uname -s)" == MINGW* ]]; then
    if [[ -z "${STAFFOS_DATA_DIR:-}" && -z "$(read_env STAFFOS_DATA_DIR)" ]]; then
      err "Windows 环境必须设置 STAFFOS_DATA_DIR（环境变量或 .env），例如 D:/staffos-data"
      exit 1
    fi
  fi
fi

# compose 里那几个 bind source 用的是长语法，缺目录不会自动补，daemon 直接甩
# "bind source path does not exist" 拒绝创建容器。compose 文件里已经写了
# create_host_path: true，但老版本 compose 不认这个字段，这里再兜一层：
# 首次部署时 volumes/instances 必然不存在（仓库只提交了 volumes/.gitkeep）。
# 宿主数据目录名 builtin-host-1 与 docker-compose.yml 里 shared-host 的挂载同源，
# 多宿主时那边复制了几个服务，这里就跟着加几行。
if [[ "$COMMAND" == start || "$COMMAND" == update ]]; then
  DATA_DIR="${STAFFOS_DATA_DIR:-$(read_env STAFFOS_DATA_DIR)}"
  DATA_DIR="${DATA_DIR:-./volumes/instances}"
  mkdir -p "$DATA_DIR/builtin-host-1/data"
fi

COMPOSE_FILES=(-f docker-compose.yml)

# 服务名参数统一用 ${SERVICES[@]+...} 展开：set -u 下空数组保护（兼容 bash 4.2）
compose() { docker compose "${COMPOSE_FILES[@]}" "$@"; }

log "命令: ${COMMAND}    模式: ${MODE}    镜像标签: ${STAFFOS_VERSION}"
if [[ ${#SERVICES[@]} -gt 0 ]]; then
  log "目标服务: ${SERVICES[*]}"
fi

case "$COMMAND" in
  start)
    compose up -d ${SERVICES[@]+"${SERVICES[@]}"}
    ok "服务已启动"
    compose ps
    ;;
  stop)
    compose stop ${SERVICES[@]+"${SERVICES[@]}"}
    ok "服务已停止（容器与数据保留，./deploy/service.sh start 可恢复）"
    ;;
  down)
    if [[ ${#SERVICES[@]} -gt 0 ]]; then
      err "down 不支持指定服务名（停止单个服务请用 stop）"
      exit 1
    fi
    compose down
    ok "容器已移除（数据卷保留）"
    ;;
  restart)
    compose restart ${SERVICES[@]+"${SERVICES[@]}"}
    ok "服务已重启"
    compose ps
    ;;
  status)
    compose ps ${SERVICES[@]+"${SERVICES[@]}"}
    ;;
  logs)
    compose logs -f --tail="$LOG_TAIL" ${SERVICES[@]+"${SERVICES[@]}"}
    ;;
  update)
    log "拉取镜像（标签: ${STAFFOS_VERSION}）..."
    compose pull ${SERVICES[@]+"${SERVICES[@]}"}
    log "重建变更的容器..."
    compose up -d ${SERVICES[@]+"${SERVICES[@]}"}
    ok "镜像已更新并重建"
    compose ps
    ;;
esac
