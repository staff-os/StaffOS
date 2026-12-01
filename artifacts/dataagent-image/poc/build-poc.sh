#!/usr/bin/env bash
#
# DataAgent 自建镜像 PoC 构建脚本。
#
# 用法：
#   ./build-poc.sh --source /path/to/agent/dataagent [--tag <tag>] [--apt-mirror <url>]
#
# 与 artifacts/build.sh 的关系：这是验证脚本，不是替代品。跑通之后再决定要不要
# 把 dataagent 引成子模块、把这套流程并进 build.sh。

set -euo pipefail

# Git Bash 下 pwd 给的是 /e/... 这种 MSYS 路径，而 docker.exe 是 Windows 原生程序，
# --build-context 和 --secret 的 src 都会 stat 失败。pwd -W 拿的是 E:/... 形态。
abspath() { (cd "$1" 2>/dev/null && { pwd -W 2>/dev/null || pwd; }); }
towin() { echo "$(abspath "$(dirname "$1")")/$(basename "$1")"; }

SCRIPT_DIR="$(abspath "$(dirname "${BASH_SOURCE[0]}")")"
REPO_ROOT="$(abspath "$(dirname "${BASH_SOURCE[0]}")/../../..")"

DATAAGENT_SRC="${DATAAGENT_SRC:-}"
TAG="${TAG:-dataagent-poc:local}"
TARGET_ARCH="${TARGET_ARCH:-amd64}"
# 上游锁死清华源且走 http；只放行 443 的网络要换成 https 或别的镜像。
APT_MIRROR="${APT_MIRROR:-https://mirrors.tuna.tsinghua.edu.cn}"
WITH_BUILD_ESSENTIAL="${WITH_BUILD_ESSENTIAL:-1}"
PROGRESS="${PROGRESS:-plain}"

while [ "$#" -gt 0 ]; do
  case "$1" in
    --source)      DATAAGENT_SRC="$2"; shift 2 ;;
    --tag)         TAG="$2"; shift 2 ;;
    --arch)        TARGET_ARCH="$2"; shift 2 ;;
    --apt-mirror)  APT_MIRROR="$2"; shift 2 ;;
    --no-build-essential) WITH_BUILD_ESSENTIAL=0; shift ;;
    -h|--help)     sed -n '2,12p' "${BASH_SOURCE[0]}"; exit 0 ;;
    *) echo "未知参数: $1" >&2; exit 1 ;;
  esac
done

if [ -z "${DATAAGENT_SRC}" ]; then
  echo "[poc] 必须指定 --source <DataAgent 源码目录>（即 agent/dataagent）" >&2
  exit 1
fi
DATAAGENT_SRC="$(abspath "${DATAAGENT_SRC}")"

for f in Dockerfile Dockerfile.base package.json desktop/vendor/bun-runtime/manifest.json; do
  if [ ! -e "${DATAAGENT_SRC}/${f}" ]; then
    echo "[poc] ${DATAAGENT_SRC} 不像 DataAgent 源码目录，缺 ${f}" >&2
    exit 1
  fi
done

# 上游 build-docker-app.sh 从 <源码目录的父目录>/doc/deploy/https 取证书；两个环境变量可覆盖。
TLS_DIR="${DATA_AGENT_TLS_BUILD_DIR:-$(abspath "${DATAAGENT_SRC}/..")/doc/deploy/https}"
TLS_CERT="${DATA_AGENT_TLS_CERT_BUILD_PATH:-${TLS_DIR}/ssl_cert.pem}"
TLS_KEY="${DATA_AGENT_TLS_KEY_BUILD_PATH:-${TLS_DIR}/ssl_private.key}"
for f in "${TLS_CERT}" "${TLS_KEY}"; do
  if [ ! -s "$f" ]; then
    echo "[poc] 缺少 TLS 文件: $f" >&2
    echo "[poc] 用 DATA_AGENT_TLS_CERT_BUILD_PATH / DATA_AGENT_TLS_KEY_BUILD_PATH 指定，或放到 ${TLS_DIR}" >&2
    exit 1
  fi
done

UPSTREAM_VERSION="$(grep -m1 '"version"' "${DATAAGENT_SRC}/package.json" | cut -d'"' -f4)"
UPSTREAM_VERSION="${UPSTREAM_VERSION:-unknown}"

echo "[poc] 源码:      ${DATAAGENT_SRC}  (v${UPSTREAM_VERSION})"
echo "[poc] 主上下文:  ${REPO_ROOT}"
echo "[poc] 目标镜像:  ${TAG}  (linux/${TARGET_ARCH})"
echo "[poc] apt 源:    ${APT_MIRROR}"
echo "[poc] 工具链:    build-essential=${WITH_BUILD_ESSENTIAL}"
echo

# MSYS_NO_PATHCONV: Git Bash 会把 /run/secrets 之类的路径改写成 Windows 路径，关掉。
MSYS_NO_PATHCONV=1 docker build \
  --progress="${PROGRESS}" \
  --platform "linux/${TARGET_ARCH}" \
  --build-context "dataagent=${DATAAGENT_SRC}" \
  --build-arg "APT_MIRROR=${APT_MIRROR}" \
  --build-arg "WITH_BUILD_ESSENTIAL=${WITH_BUILD_ESSENTIAL}" \
  --build-arg "DATAAGENT_VERSION=${UPSTREAM_VERSION}" \
  --build-arg "IMAGE_VERSION=poc" \
  --secret "id=dataagent_tls_cert,src=$(towin "${TLS_CERT}")" \
  --secret "id=dataagent_tls_key,src=$(towin "${TLS_KEY}")" \
  --target runtime \
  -f "${SCRIPT_DIR}/Dockerfile" \
  -t "${TAG}" \
  "${REPO_ROOT}"

echo
echo "[poc] 构建完成。体积对比："
docker images --format '{{.Repository}}:{{.Tag}}\t{{.Size}}' | grep -E "dataagent|data-agent" || true
