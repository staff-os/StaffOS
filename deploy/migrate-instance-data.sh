#!/usr/bin/env bash
# ============================================================
# 存量实例数据目录迁移
#
# 背景：ad212c1e 把实例数据目录归拢到 <项目根>/volumes/instances 之后，存量部署
# 若没有在 .env 里把 STAFFOS_DATA_DIR 写死为老的绝对路径，后端就会改读新目录，
# 而已建好的实例容器 bind mount 仍指着老路径 —— 两边彻底脱钩：平台写进去的技能、
# 人设、MCP 配置引擎一概读不到，平台扫技能扫到空目录，还会把 InstanceSkill 记录
# 当 stale 软删。restart 走的是 `docker compose restart`，不重写 compose，永远不自愈。
#
# 本脚本把老目录整体搬到新目录，改写每个实例自己的 docker-compose.yml，再重建容器，
# 让 bind mount 指向新路径。老目录与新目录在同一分区时 mv 是秒级 rename，不拷数据。
#
# 用法:
#   ./deploy/migrate-instance-data.sh                  # dry-run，只打印将要做什么
#   ./deploy/migrate-instance-data.sh --apply          # 真正执行
#   ./deploy/migrate-instance-data.sh --apply --only <slug>   # 只迁一个实例（建议先试点）
#   ./deploy/migrate-instance-data.sh --apply --orphans       # 迁移无对应容器的孤儿数据目录
#
# 选项:
#   --apply            真正执行（默认 dry-run）
#   --only <slug>      只处理指定实例
#   --orphans          只处理老目录里没有对应容器的目录（纯搬运，不碰容器）
#   --old-root <path>  老数据目录根，默认 /root/.staffos/docker-instances
#   --new-root <path>  新数据目录根，默认 <项目根>/volumes/instances
# ============================================================
set -uo pipefail

PROJECT_ROOT="$(cd "$(dirname "$0")/.." && pwd)"

OLD_ROOT="/root/.staffos/docker-instances"
NEW_ROOT="${PROJECT_ROOT}/volumes/instances"
APPLY=0
ONLY=""
ORPHANS=0

# 平台自身用的目录，不参与迁移：shared-host 已经挂在新路径上正常服务，
# 老路径下那份是归拢之前的陈旧副本，合并回去会覆盖正在用的数据。
EXCLUDE=("builtin-host-1" "shared-files")

CYAN=$'\033[0;36m'
GREEN=$'\033[0;32m'
YELLOW=$'\033[0;33m'
RED=$'\033[0;31m'
RESET=$'\033[0m'

log()  { echo "${CYAN}[migrate]${RESET} $*"; }
ok()   { echo "${GREEN}[migrate]${RESET} $*"; }
warn() { echo "${YELLOW}[migrate] WARN:${RESET} $*"; }
err()  { echo "${RED}[migrate] ERROR:${RESET} $*" >&2; }

while [ $# -gt 0 ]; do
  case "$1" in
    --apply)    APPLY=1; shift ;;
    --only)     ONLY="${2:-}"; shift 2 ;;
    --orphans)  ORPHANS=1; shift ;;
    --old-root) OLD_ROOT="${2:-}"; shift 2 ;;
    --new-root) NEW_ROOT="${2:-}"; shift 2 ;;
    -h|--help)  sed -n '2,30p' "$0"; exit 0 ;;
    *) err "未知参数: $1"; exit 1 ;;
  esac
done

run() {
  if [ "$APPLY" -eq 1 ]; then
    "$@"
  else
    echo "    [dry-run] $*"
  fi
}

is_excluded() {
  local name="$1" e
  for e in "${EXCLUDE[@]}"; do
    [ "$name" = "$e" ] && return 0
  done
  return 1
}

# ── 前置检查 ────────────────────────────────────────────────
[ -d "$OLD_ROOT" ] || { ok "老目录 $OLD_ROOT 不存在，无需迁移"; exit 0; }
[ -d "$NEW_ROOT" ] || { err "新目录 $NEW_ROOT 不存在，请确认项目根路径"; exit 1; }

command -v rsync >/dev/null || { err "缺少 rsync"; exit 1; }
command -v docker >/dev/null || { err "缺少 docker"; exit 1; }

# 后端算出来的宿主机路径必须与本脚本的新目录一致，否则搬完还是对不上
BACKEND_HOST_DIR="$(docker compose --project-directory "${PROJECT_ROOT}" exec -T staffos-backend sh -c \
  'cd /app && PYTHONPATH=/app /app/.venv/bin/python -c "from app.services.docker_constants import DOCKER_HOST_DATA_DIR; print(DOCKER_HOST_DATA_DIR)"' 2>/dev/null | tr -d '\r')"
if [ -n "$BACKEND_HOST_DIR" ] && [ "$BACKEND_HOST_DIR" != "$NEW_ROOT" ]; then
  err "后端解析出的 DOCKER_HOST_DATA_DIR=$BACKEND_HOST_DIR 与目标 $NEW_ROOT 不一致，"
  err "搬过去后仍然对不上。先确认 .env 的 STAFFOS_DATA_DIR 与 compose 挂载。"
  exit 1
fi
[ -n "$BACKEND_HOST_DIR" ] && log "后端 DOCKER_HOST_DATA_DIR = $BACKEND_HOST_DIR（一致）"

if [ "$(stat -c %d "$OLD_ROOT")" != "$(stat -c %d "$NEW_ROOT")" ]; then
  warn "老目录与新目录不在同一分区，mv 会退化成整盘拷贝，请预留足够时间与空间。"
fi

[ "$APPLY" -eq 1 ] || warn "dry-run 模式，不会有任何实际改动。确认无误后加 --apply。"

# ── 收集待迁移实例 ──────────────────────────────────────────
declare -a TARGETS=()
if [ "$ORPHANS" -eq 1 ]; then
  # 老目录里没有对应容器的，纯搬数据。容器名一次取全，逐个 docker inspect 在
  # 几百个目录上要跑几分钟。
  container_names="$(docker ps -a --format '{{.Names}}')"
  while IFS= read -r d; do
    [ -n "$d" ] || continue
    is_excluded "$d" && continue
    [ -n "$ONLY" ] && [ "$d" != "$ONLY" ] && continue
    printf '%s\n' "$container_names" | grep -qxF "$d" && continue
    TARGETS+=("$d")
  done < <(ls "$OLD_ROOT" 2>/dev/null)
  log "孤儿数据目录: ${#TARGETS[@]} 个"
else
  # bind 仍指向老路径的容器（含已停止的）
  while IFS= read -r c; do
    [ -n "$c" ] || continue
    is_excluded "$c" && continue
    [ -n "$ONLY" ] && [ "$c" != "$ONLY" ] && continue
    docker inspect "$c" --format '{{range .Mounts}}{{if eq .Type "bind"}}{{.Source}}{{"\n"}}{{end}}{{end}}' 2>/dev/null \
      | grep -q "^${OLD_ROOT}/" && TARGETS+=("$c")
  done < <(docker ps -a --format '{{.Names}}')
  log "bind 仍指向老路径的容器: ${#TARGETS[@]} 个"
fi

[ "${#TARGETS[@]}" -gt 0 ] || { ok "没有需要迁移的对象"; exit 0; }

# ── 逐个迁移 ────────────────────────────────────────────────
migrated=0; skipped=0; failed=0
declare -a FAILED_LIST=()

for slug in "${TARGETS[@]}"; do
  old_dir="${OLD_ROOT}/${slug}"
  new_dir="${NEW_ROOT}/${slug}"
  compose_new="${new_dir}/docker-compose.yml"

  echo
  log "[$((migrated+skipped+failed+1))/${#TARGETS[@]}] $slug"

  if [ ! -d "$old_dir" ]; then
    echo "    老目录不存在，已迁移过，跳过"
    skipped=$((skipped+1)); continue
  fi

  # 容器迁移前的运行状态，迁完要还原
  was_running=0
  if [ "$ORPHANS" -eq 0 ] && docker inspect "$slug" >/dev/null 2>&1; then
    [ "$(docker inspect "$slug" --format '{{.State.Running}}')" = "true" ] && was_running=1
  fi

  (
    set -e

    # 1) 停并删除老容器（compose 文件此刻还在老目录里）
    if [ "$ORPHANS" -eq 0 ] && [ -f "${old_dir}/docker-compose.yml" ]; then
      echo "    停止并移除容器"
      run docker compose -f "${old_dir}/docker-compose.yml" down
    fi

    # 2) 把新目录里后端写进去的增量并回老目录（老目录是权威数据）
    if [ -d "${new_dir}/data" ]; then
      echo "    合并新目录增量 -> 老目录"
      run rsync -a "${new_dir}/data/" "${old_dir}/data/"
    fi

    # 3) 移走空壳，整目录搬到新位置
    echo "    搬运数据目录"
    run rm -rf "$new_dir"
    run mv "$old_dir" "$new_dir"

    # 4) 改写 compose 里的 bind source
    # dry-run 时 mv 没真执行，compose 还在老目录，这里放行以便完整打印步骤
    if [ "$APPLY" -eq 0 ] || [ -f "$compose_new" ]; then
      echo "    改写 compose bind source"
      run sed -i "s#${OLD_ROOT}/${slug}/data#${NEW_ROOT}/${slug}/data#g" "$compose_new"
    fi

    # 5) 重建容器，并还原迁移前的运行状态
    if [ "$ORPHANS" -eq 0 ] && { [ "$APPLY" -eq 0 ] || [ -f "$compose_new" ]; }; then
      echo "    重建容器"
      run docker compose -f "$compose_new" up -d
      if [ "$was_running" -eq 0 ]; then
        echo "    迁移前是停止状态，重新停下"
        run docker compose -f "$compose_new" stop
      fi
    fi
  )

  if [ $? -eq 0 ]; then
    ok "    完成"
    migrated=$((migrated+1))
  else
    err "    失败"
    FAILED_LIST+=("$slug")
    failed=$((failed+1))
  fi
done

echo
ok "迁移完成: 成功 ${migrated}，跳过 ${skipped}，失败 ${failed}"
if [ "${#FAILED_LIST[@]}" -gt 0 ]; then
  err "失败清单: ${FAILED_LIST[*]}"
  exit 1
fi
