#!/usr/bin/env bash
# 质量门禁 images job：按镜像名试构建（linux/amd64，只构建不推送）并做集成验证。
# 引擎版本取 Dockerfile 里 <ENGINE>_VERSION 的默认值，引擎升级 PR 改了这个值就会验证新版本。
#
# 用法：scripts/ci_image_check.sh <backend|llm-proxy|workbench|qwenpaw|hermes|openclaw>
# 镜像推送、发版仍按规定由人执行，本脚本不推送任何镜像。

set -euo pipefail

name="${1:?用法: $0 <backend|llm-proxy|workbench|qwenpaw|hermes|openclaw>}"
cd "$(git rev-parse --show-toplevel)"
tag="staffos-ci/${name}:check"

# 读取 Dockerfile 中 ARG <key>=<value> 的默认值
arg_default() {
  sed -n "s/^ARG $2=\(.*\)$/\1/p" "$1" | head -1
}

case "${name}" in
  backend)
    docker build --platform linux/amd64 -f services/backend/Dockerfile -t "${tag}" .
    ;;
  llm-proxy | workbench)
    docker build --platform linux/amd64 -t "${tag}" "services/${name}"
    ;;
  qwenpaw | hermes | openclaw)
    upper=$(printf '%s' "${name}" | tr '[:lower:]' '[:upper:]')
    version=$(arg_default "artifacts/${name}-image/Dockerfile" "${upper}_VERSION")
    if [ -z "${version}" ]; then
      echo "::error::artifacts/${name}-image/Dockerfile 里找不到 ARG ${upper}_VERSION 的默认值"
      exit 1
    fi
    log=$(mktemp)
    # build.sh 自带的快速检查只打印结果、不改退出码，这里按输出里的缺失标记判定
    ./artifacts/build.sh "${name}" --version "${version}" --build-only | tee "${log}"
    if grep -Eq '缺失\)|有误|没建对' "${log}"; then
      echo "::error::${name} 镜像构建后的快速检查有缺失项，见上方输出"
      exit 1
    fi
    if [ "${name}" = openclaw ]; then
      # 与 build.sh 的标签规则一致：<registry>/staffos-<engine>:v<version>
      registry="${REGISTRY_HOST:-registry.example.com}/${REGISTRY_NAMESPACE:-staffos}/staffos-${name}"
      ./artifacts/verify.sh "${registry}:v${version#v}"
    fi
    ;;
  *)
    echo "未知镜像: ${name}" >&2
    exit 2
    ;;
esac

echo "${name}: 构建与验证通过"
