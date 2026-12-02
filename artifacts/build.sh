#!/bin/bash
# build.sh — StaffOS 统一镜像构建入口
#
# 用法:
#   ./build.sh <engine> [--version <ver>] [--build-only] [--skip-verify] [--platform <amd64|arm64>]
#   ./build.sh <engine> --with-security --base-tag <tag> [--build-only]
#   ./build.sh all [--build-only] [--skip-verify] [--platform <amd64|arm64>]
#
# 省略 --version 时自动检测各引擎最新稳定版（openclaw→npm, qwenpaw→PyPI）
#
# 示例:
#   ./build.sh all                                    # 所有引擎最新版，构建并推送
#   ./build.sh all --build-only                       # 所有引擎最新版，仅构建
#   ./build.sh openclaw                               # 自动检测最新 OpenClaw
#   ./build.sh hermes                                 # 使用 Hermes 官方 release tag
#   ./build.sh qwenpaw                                # 自动检测 PyPI 最新 2.x（含 beta）
#   ./build.sh dataagent --version 1.4.8              # 派生上游 data-agent 业务镜像
#   ./build.sh openclaw --with-security --base-tag v2026.3.13
set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
source "${SCRIPT_DIR}/common.sh"

# ── 自动检测各引擎最新稳定版 ─────────────────────────
detect_latest_version() {
  local engine="$1"
  case "${engine}" in
    openclaw)
      npm view openclaw versions --json 2>/dev/null | node -e "
        const versions = JSON.parse(require('fs').readFileSync('/dev/stdin', 'utf8'));
        const stable = versions.filter(v => /^\d{4}\.\d{1,2}\.\d{1,2}$/.test(v));
        if (stable.length > 0) console.log(stable[stable.length - 1]);
      "
      ;;
    hermes)
      python3 - <<'PY'
import json
import urllib.request

with urllib.request.urlopen("https://api.github.com/repos/NousResearch/hermes-agent/releases/latest", timeout=20) as resp:
    payload = json.load(resp)

print(payload.get("tag_name", ""))
PY
      ;;
    qwenpaw)
      # StaffOS 插件要求 QwenPaw >= 2.0.0；正式版发布前允许 beta（如 2.0.0b5），
      # 同基线下优先级 final > rc > beta > alpha
      curl -sS https://pypi.org/pypi/qwenpaw/json 2>/dev/null | python3 -c "
import json, sys, re
data = json.load(sys.stdin)
def key(v):
    m = re.match(r'^(\d+)\.(\d+)\.(\d+)(?:(a|b|rc)(\d+))?(?:\.post(\d+))?$', v)
    if not m:
        return None
    pre_rank = {'a': 0, 'b': 1, 'rc': 2}.get(m.group(4), 3)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)),
            pre_rank, int(m.group(5) or 0), int(m.group(6) or 0))
cands = sorted((key(v), v) for v in data['releases'] if key(v) and key(v) >= (2, 0, 0, 0, 0, 0))
print(cands[-1][1] if cands else '')"
      ;;
    dataagent)
      # DataAgent 是内部仓库，没有公开的版本索引可查——版本必须显式指定，
      # 与上游 harbor 里 data-agent:<version>-<arch> 的 tag 对齐。
      echo ""
      ;;
  esac
}

ENGINE="$1"; shift || true
if [ -z "${ENGINE}" ]; then
  log_error "用法: ./build.sh <engine> [--version <ver>] [--build-only] [--skip-verify] [--platform <amd64|arm64>]"
  log_info "可用引擎: openclaw, hermes, qwenpaw, dataagent, all"
  exit 1
fi

# ── all 模式: 依次构建所有引擎 ────────────────────────
if [ "${ENGINE}" = "all" ]; then
  FAILED=0
  # dataagent 不在 all 里：它没有公开版本索引，--version 必须显式给，
  # 混进批量构建只会每次都在这一步失败。
  for e in openclaw hermes qwenpaw; do
    echo ""
    log_info "==============================="
    log_info "  构建 ${e}"
    log_info "==============================="
    "$0" "${e}" "$@" || { log_error "${e} 构建失败"; FAILED=1; }
  done
  echo ""
  if [ "${FAILED}" = 1 ]; then
    log_error "部分引擎构建失败"
    exit 1
  fi
  log_success "所有引擎构建完成"
  exit 0
fi

ENGINE_DIR="${SCRIPT_DIR}/${ENGINE}-image"
if [ ! -d "${ENGINE_DIR}" ]; then
  log_error "引擎目录不存在: ${ENGINE_DIR}"
  exit 1
fi

check_docker
parse_common_args "$@"
load_mirrors

REGISTRY="$(registry_for "${ENGINE}")"

# --- 版本号归一化：统一去掉用户输入的 v 前缀，tag 统一加 v ---
VERSION="${VERSION#v}"

# --- 安全层模式 ---
if [ "${WITH_SECURITY}" = true ]; then
  CONTEXT_DIR="${SCRIPT_DIR}/../"
  BASE_TAG="${BASE_TAG#v}"
  IMAGE_TAG="v${BASE_TAG}-sec"

  print_build_summary "${ENGINE} (security)" "${BASE_TAG}" "${REGISTRY}" "${TARGET_PLATFORM}" "security"

  docker_build "${CONTEXT_DIR}" "${REGISTRY}:${IMAGE_TAG}" "${TARGET_PLATFORM}" \
    -f "${ENGINE_DIR}/Dockerfile.security" \
    --build-arg BASE_TAG="v${BASE_TAG}" \
    --build-arg BASE_REGISTRY="${REGISTRY}"
else
  # --- Base 模式 ---
  if [ -z "${VERSION}" ]; then
    log_info "未指定版本，自动检测 ${ENGINE} 最新稳定版..."
    DETECTED=$(detect_latest_version "${ENGINE}")
    if [ -z "${DETECTED}" ]; then
      log_error "无法自动检测 ${ENGINE} 最新版本，请手动指定 --version"
      if [ "${ENGINE}" = "dataagent" ]; then
        log_info "DataAgent 版本对齐上游 harbor 的 data-agent:<version>-<arch> tag，如 --version 1.4.8"
      fi
      exit 1
    fi
    VERSION="${DETECTED#v}"
    log_success "检测到最新版本: ${DETECTED}"
  fi

  if [ "${ENGINE}" = "openclaw" ]; then
    log_info "验证 openclaw@${VERSION} 在 npm 上是否存在..."
    NPM_INFO=$(npm view "openclaw@${VERSION}" version 2>/dev/null || true)
    if [ -z "${NPM_INFO}" ]; then
      log_error "openclaw@${VERSION} 在 npm 上不存在"
      echo "可用的最新版本:"
      npm view openclaw versions --json 2>/dev/null | tail -10
      exit 1
    fi
    log_success "openclaw@${VERSION} 存在"
  fi

  IMAGE_TAG="v${VERSION}"

  BUILD_ARG_VERSION="${VERSION}"
  if [ "${ENGINE}" = "hermes" ]; then
    BUILD_ARG_VERSION="v${VERSION}"
  fi

  print_build_summary "${ENGINE}" "${VERSION}" "${REGISTRY}" "${TARGET_PLATFORM}" "base"

  ENGINE_UPPER="$(echo "${ENGINE}" | tr '[:lower:]' '[:upper:]')"

  if [ "${ENGINE}" = "hermes" ]; then
    HERMES_CONTEXT_DIR="${SCRIPT_DIR}/.."
    docker_build "${HERMES_CONTEXT_DIR}" "${REGISTRY}:${IMAGE_TAG}" "${TARGET_PLATFORM}" \
      -f "${ENGINE_DIR}/Dockerfile" \
      --build-arg "${ENGINE_UPPER}_VERSION=${BUILD_ARG_VERSION}" \
      --build-arg IMAGE_VERSION="${IMAGE_TAG}"
  elif [ "${ENGINE}" = "qwenpaw" ]; then
    # 构建上下文为仓库根目录：Dockerfile 需 COPY 根目录下的 bridges/qwenpaw/ 和 artifacts/qwenpaw-image/
    QWENPAW_CONTEXT_DIR="${SCRIPT_DIR}/.."
    docker_build "${QWENPAW_CONTEXT_DIR}" "${REGISTRY}:${IMAGE_TAG}" "${TARGET_PLATFORM}" \
      -f "${ENGINE_DIR}/Dockerfile" \
      --build-arg "${ENGINE_UPPER}_VERSION=${BUILD_ARG_VERSION}" \
      --build-arg IMAGE_VERSION="${IMAGE_TAG}"
  elif [ "${ENGINE}" = "dataagent" ]; then
    # 构建上下文为仓库根目录：Dockerfile 需 COPY bridges/dataagent/ 和 artifacts/dataagent-image/
    DATAAGENT_CONTEXT_DIR="${SCRIPT_DIR}/.."
    # 上游业务镜像的 tag 带架构后缀（data-agent:1.4.8-amd64），派生时要对齐
    DATAAGENT_ARCH="${TARGET_PLATFORM#linux/}"
    docker_build "${DATAAGENT_CONTEXT_DIR}" "${REGISTRY}:${IMAGE_TAG}" "${TARGET_PLATFORM}" \
      -f "${ENGINE_DIR}/Dockerfile" \
      --build-arg "${ENGINE_UPPER}_VERSION=${BUILD_ARG_VERSION}" \
      --build-arg DATAAGENT_IMAGE_REPOSITORY="${DATAAGENT_IMAGE_REPOSITORY:?set DATAAGENT_IMAGE_REPOSITORY}" \
      --build-arg DATAAGENT_HEADER_SOURCE="${DATAAGENT_HEADER_SOURCE:?set DATAAGENT_HEADER_SOURCE}" \
      --build-arg DATAAGENT_ARCH="${DATAAGENT_ARCH}" \
      --build-arg IMAGE_VERSION="${IMAGE_TAG}"
  else
    docker_build "${ENGINE_DIR}" "${REGISTRY}:${IMAGE_TAG}" "${TARGET_PLATFORM}" \
      --build-arg "${ENGINE_UPPER}_VERSION=${BUILD_ARG_VERSION}" \
      --build-arg IMAGE_VERSION="${IMAGE_TAG}"
  fi
fi

# --- 验证（可选）---
if [ "${SKIP_VERIFY}" = false ] && [ "${WITH_SECURITY}" = false ]; then
  log_info "验证镜像（Apple Silicon 上较慢，可用 --skip-verify 跳过）..."
  case "${ENGINE}" in
    openclaw)
      echo "  Node.js: $(docker run --rm --platform ${TARGET_PLATFORM} "${REGISTRY}:${IMAGE_TAG}" node --version)"
      echo "  OpenClaw: $(docker run --rm --platform ${TARGET_PLATFORM} "${REGISTRY}:${IMAGE_TAG}" openclaw --version 2>/dev/null || echo '(需启动后验证)')"
      echo "  版本标记: $(docker run --rm --platform ${TARGET_PLATFORM} "${REGISTRY}:${IMAGE_TAG}" cat /root/.openclaw-version)"
      ;;
    hermes)
      echo "  Python: $(docker run --rm --platform linux/amd64 "${REGISTRY}:${IMAGE_TAG}" python --version)"
      echo "  Hermes: $(docker run --rm --platform linux/amd64 "${REGISTRY}:${IMAGE_TAG}" hermes --help >/dev/null 2>&1 && echo 'hermes cli ok' || echo '(需启动后验证)')"
      echo "  Bridge: $(docker run --rm --platform linux/amd64 "${REGISTRY}:${IMAGE_TAG}" hermes-staffos-bridge --help >/dev/null 2>&1 && echo 'bridge cli ok' || echo '(需启动后验证)')"
      ;;
    qwenpaw)
      echo "  Python: $(docker run --rm --platform ${TARGET_PLATFORM} "${REGISTRY}:${IMAGE_TAG}" python --version)"
      echo "  QwenPaw: $(docker run --rm --platform ${TARGET_PLATFORM} "${REGISTRY}:${IMAGE_TAG}" pip show qwenpaw 2>/dev/null | grep Version || echo '(需启动后验证)')"
      echo "  插件: $(docker run --rm --platform ${TARGET_PLATFORM} "${REGISTRY}:${IMAGE_TAG}" test -f /opt/qwenpaw/plugins-src/staffos/plugin.json && echo 'staffos plugin ok' || echo '(插件文件缺失)')"
      echo "  Node: $(docker run --rm --platform ${TARGET_PLATFORM} "${REGISTRY}:${IMAGE_TAG}" node --version 2>/dev/null || echo '(缺失)')"
      echo "  技能依赖: $(docker run --rm --platform ${TARGET_PLATFORM} --entrypoint sh "${REGISTRY}:${IMAGE_TAG}" -c 'python3 -c "import reportlab,pypdf,matplotlib,pandas,openpyxl,yaml,markitdown,docx" && node -e "require(\"playwright\");require(\"pptxgenjs\")"' >/dev/null 2>&1 && echo 'python + npm 依赖 ok' || echo '(依赖缺失)')"
      echo "  Chromium: $(docker run --rm --platform ${TARGET_PLATFORM} --entrypoint sh "${REGISTRY}:${IMAGE_TAG}" -c 'test -d /opt/ms-playwright' >/dev/null 2>&1 && echo '已预装' || echo '(缺失)')"
      ;;
    dataagent)
      # 容器内的绝对路径不能出现在 argv 的开头：Git Bash 的 MSYS 会把它改写成
      # C:/Program Files/Git/... ，在 Windows 上验出一堆假的「缺失」。放进 sh -c 的
      # 字符串里，并且让该字符串以 exec / test 之类的词开头，别以斜杠开头。
      echo "  Bun: $(docker run --rm --platform ${TARGET_PLATFORM} --entrypoint sh "${REGISTRY}:${IMAGE_TAG}" -c 'exec /opt/dataagent/tools/bun/bin/bun --version' 2>/dev/null || echo '(缺失)')"
      echo "  Bridge: $(docker run --rm --platform ${TARGET_PLATFORM} --entrypoint sh "${REGISTRY}:${IMAGE_TAG}" -c 'test -f /app/adapters/staffos/index.ts' >/dev/null 2>&1 && echo 'bridge ok' || echo '(bridge 缺失)')"
      echo "  adapters/common: $(docker run --rm --platform ${TARGET_PLATFORM} --entrypoint sh "${REGISTRY}:${IMAGE_TAG}" -c 'test -f /app/adapters/common/ws-bridge.ts' >/dev/null 2>&1 && echo '可解析' || echo '(路径已变，bridge 起不来)')"
      echo "  IM adapter: $(docker run --rm --platform ${TARGET_PLATFORM} --entrypoint sh "${REGISTRY}:${IMAGE_TAG}" -c 'test -f /app/adapters/feishu/index.ts && test -f /app/adapters/dingtalk/index.ts' >/dev/null 2>&1 && echo '飞书 + 钉钉 ok' || echo '(缺失，渠道配了也不会上线)')"
      # 渠道拉起的判断全在这个脚本里，配错一个字段的症状是「渠道静默不上线」，
      # 那种失败要到实机才看得见。构建期就用一份构造的配置验一遍：启用且凭证齐的
      # 要列出来，凭证缺一半的不能列。
      echo "  渠道拉起判断: $(docker run --rm --platform ${TARGET_PLATFORM} --entrypoint sh "${REGISTRY}:${IMAGE_TAG}" -c 'mkdir -p /tmp/c && printf "%s" "{\"feishu\":{\"enabled\":true,\"appId\":\"a\",\"appSecret\":\"b\"},\"dingtalk\":{\"enabled\":true,\"clientId\":\"c\"}}" > /tmp/c/adapters.json && test "$(AGENT_CONFIG_DIR=/tmp/c node /opt/staffos/list-enabled-adapters.js 2>/dev/null)" = feishu' >/dev/null 2>&1 && echo 'ok' || echo '(判断有误，渠道会漏起或错起)')"
      # 托管级策略的软链：ln -s 到一个已存在的目录会静默建到目录**里面**去，
      # 那种错的症状是「平台策略永远不生效」，实机上很难看出来。直接跑一遍
      # entrypoint 的那段逻辑，再验软链确实指向数据目录。
      echo "  托管策略软链: $(docker run --rm --platform ${TARGET_PLATFORM} --entrypoint sh "${REGISTRY}:${IMAGE_TAG}" -c 'mkdir -p /etc/dataagent/managed-settings.d && exec bash /opt/staffos/docker-entrypoint.sh readlink -f /etc/dataagent/managed-settings.d' 2>/dev/null | tail -1 | grep -q "data-agent/staffos/managed-settings.d$" && echo 'ok' || echo '(软链没建对，平台策略不会生效)')"
      echo "  版本标记: $(docker run --rm --platform ${TARGET_PLATFORM} --entrypoint sh "${REGISTRY}:${IMAGE_TAG}" -c 'cat /opt/staffos/.dataagent-version' 2>/dev/null || echo '(缺失)')"
      ;;
  esac
fi

# --- 推送 ---
log_success "构建完成"

if [ "${BUILD_ONLY}" = true ]; then
  log_info "仅构建模式，跳过推送"
  echo "如需推送，运行: docker push ${REGISTRY}:${IMAGE_TAG}"
  exit 0
fi

docker_push "${REGISTRY}:${IMAGE_TAG}"
print_done "${REGISTRY}:${IMAGE_TAG}"
