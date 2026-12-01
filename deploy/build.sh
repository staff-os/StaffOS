#!/usr/bin/env bash
# 一键打包：更新主仓库与子模块，构建 docker compose 部署所需的全部镜像。
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$SCRIPT_DIR"

CYAN=$'\033[0;36m'
GREEN=$'\033[0;32m'
YELLOW=$'\033[0;33m'
RED=$'\033[0;31m'
RESET=$'\033[0m'

log()  { echo "${CYAN}[build]${RESET} $*"; }
ok()   { echo "${GREEN}[build]${RESET} $*"; }
warn() { echo "${YELLOW}[build] WARN:${RESET} $*"; }
err()  { echo "${RED}[build] ERROR:${RESET} $*" >&2; }

usage() {
  cat <<EOF
用法: ./deploy/build.sh [ce|ee] [version] [选项]

一键完成：git pull → 子模块更新 → 构建 docker compose 部署所需的全部镜像，
构建完成后默认推送镜像到镜像仓库（--no-push 可关闭，推送需先 docker login）。
默认仅构建 base（backend / llm-proxy / portal / workbench）。

模式:
  (无参数)   默认 CE 模式
  ce         CE 模式
  ee         EE 模式（额外构建 admin 镜像）

参数:
  version           镜像标签（如 v0.9.14）。缺省时默认读取 .env 中的
                    STAFFOS_VERSION，其次环境变量 STAFFOS_VERSION，最后回退 local

选项:
  --mirrors NAME    使用 deploy/mirrors/<NAME>.env 依赖镜像源预设，默认 cn
                    （--mirrors none 关闭预设，与 deploy/release.sh 同款选项）
  --remote          子模块更新到远端最新提交（默认检出主仓库记录的提交）
  --skip-pull       跳过仓库与子模块更新，只构建镜像
  --no-cache        compose 构建不使用 Docker 缓存
  --no-push         构建完成后不推送镜像（默认构建后推送）
  --push            已废弃（现为默认行为），保留以兼容旧用法
  --help            显示本帮助

环境变量:
  BUILD_PLATFORM           构建目标平台，默认 linux/amd64
  MIRRORS                  等价于 --mirrors（如 MIRRORS=cn）
  NPM_REGISTRY / PIP_INDEX_URL / APT_MIRROR / ALPINE_MIRROR  依赖镜像源（可选，
                           --mirrors 预设即批量设置这些变量）
EOF
  exit 0
}

# 从根目录 .env 读取变量值（不存在时输出空）
read_env() {
  [[ -f .env ]] || return 0
  grep -E "^${1}=" .env | tail -n1 | cut -d= -f2- || true
}

# 加载 deploy/mirrors/<name>.env 镜像源预设（与 deploy/release.sh --mirrors 同款）。
# compose 通过环境变量插值读取构建参数，故 set -a 导出预设中的全部变量
load_mirrors() {
  local mirrors="$1"
  if [[ -z "$mirrors" || "$mirrors" == none ]]; then
    log "未启用镜像源预设（--mirrors none）"
    return 0
  fi

  local mirrors_file="deploy/mirrors/${mirrors}.env"
  if [[ ! -f "$mirrors_file" ]]; then
    err "镜像预设不存在: $mirrors_file"
    echo "可用预设:"
    for f in deploy/mirrors/*.env; do
      [[ -f "$f" ]] && echo "  $(basename "$f" .env)"
    done
    exit 1
  fi
  set -a
  # shellcheck disable=SC1090
  source "$mirrors_file"
  set +a
  log "使用镜像预设: $mirrors"
}

MODE=""
VERSION=""
SUBMODULE_REMOTE=false
SKIP_PULL=false
# 默认构建完成后推送镜像，--no-push 可关闭
PUSH=true
# 依赖镜像源预设默认 cn（国内网络构建），--mirrors none 可关闭
MIRRORS="${MIRRORS:-cn}"
NO_CACHE=()

while [[ $# -gt 0 ]]; do
  case "$1" in
    ce|ee)            MODE="$1" ;;
    --mirrors)
      if [[ -z "${2:-}" || "${2:-}" == --* ]]; then
        err "--mirrors 需要参数（如 --mirrors cn）"
        exit 1
      fi
      MIRRORS="$2"; shift ;;
    --remote)         SUBMODULE_REMOTE=true ;;
    --skip-pull)      SKIP_PULL=true ;;
    --no-cache)       NO_CACHE=(--no-cache) ;;
    --push)           PUSH=true ;;   # 已废弃：推送现为默认行为
    --no-push)        PUSH=false ;;
    --help|-h)        usage ;;
    -*)               err "未知参数: $1"; usage ;;
    *)                VERSION="$1" ;;
  esac
  shift
done

load_mirrors "$MIRRORS"

MODE="${MODE:-ce}"
if [[ "$MODE" == ee && ! -d ee/staffos-frontend ]]; then
  err "EE 模式需要 ee/staffos-frontend 目录，请先运行 scripts/setup-ee.sh 或改用 ce 模式"
  exit 1
fi

if [[ -z "$VERSION" ]]; then
  VERSION="$(read_env STAFFOS_VERSION)"
  VERSION="${VERSION:-${STAFFOS_VERSION:-local}}"
fi
export STAFFOS_VERSION="$VERSION"
# 目标部署集群为 amd64（项目规则：Docker 操作必须指定 linux/amd64）
export DOCKER_DEFAULT_PLATFORM="${BUILD_PLATFORM:-linux/amd64}"

if ! docker info &>/dev/null; then
  err "Docker 未运行或不可用，请先启动 Docker"
  exit 1
fi

# ── 1. 更新仓库与子模块 ──────────────────────────────
if [[ "$SKIP_PULL" != true ]]; then
  log "更新主仓库..."
  if git rev-parse --abbrev-ref --symbolic-full-name '@{u}' &>/dev/null; then
    git pull --ff-only || warn "git pull 失败（可能存在本地改动或分叉），继续使用当前代码构建"
  else
    warn "当前分支未设置上游分支，跳过 git pull"
  fi

  log "更新子模块..."
  git submodule sync --recursive
  if [[ "$SUBMODULE_REMOTE" == true ]]; then
    git submodule update --init --recursive --remote
  else
    git submodule update --init --recursive
  fi
else
  log "跳过仓库与子模块更新（--skip-pull）"
fi

# ── 2. 组装 compose 文件列表 ─────────────────────────
COMPOSE_FILES=(-f docker-compose.yml)
[[ "$MODE" == ee ]] && COMPOSE_FILES+=(-f docker-compose.ee.yml)

log "模式: ${MODE}    镜像标签: ${STAFFOS_VERSION}"
log "构建平台: ${DOCKER_DEFAULT_PLATFORM}"
log "compose 文件: ${COMPOSE_FILES[*]}"

# ── 3. 构建 base 镜像（compose）──────────────────────
log "开始构建 base 镜像..."
docker compose "${COMPOSE_FILES[@]}" build "${NO_CACHE[@]}"

# ── 4. 推送镜像（--push）────────────────────────────
if [[ "$PUSH" == true ]]; then
  log "推送 base 镜像（compose push 自动跳过无 build 段的外部镜像）..."
  docker compose "${COMPOSE_FILES[@]}" push
  ok "镜像推送完成"
fi

echo ""
ok "全部镜像构建完成。部署所需镜像清单："
docker compose "${COMPOSE_FILES[@]}" config --images | sed 's/^/  /'
echo ""
ok "下一步：./deploy/service.sh start ${MODE} --version ${STAFFOS_VERSION} 一键启动"
