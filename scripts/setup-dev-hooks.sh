#!/bin/sh
# 安装本仓库的 Git 钩子（.githooks/），并检查可选工具。
# 用法：在仓库任意目录执行 sh scripts/setup-dev-hooks.sh
# 卸载：git config --unset core.hooksPath

set -eu

root=$(git rev-parse --show-toplevel)
cd "${root}"

git config core.hooksPath .githooks
chmod +x .githooks/* 2>/dev/null || true
echo "已设置 core.hooksPath=.githooks（pre-commit、commit-msg）"

missing=0
check() {
  if command -v "$1" >/dev/null 2>&1; then
    echo "  [有] $1"
  else
    echo "  [缺] $1：$2"
    missing=1
  fi
}

echo ""
echo "必选工具："
if command -v python3 >/dev/null 2>&1 || command -v python >/dev/null 2>&1; then
  echo "  [有] python"
else
  echo "  [缺] python：钩子无法运行，请安装 Python 3.12+"
  missing=1
fi

echo ""
echo "可选工具（缺失时对应检查跳过，CI 仍会运行）："
check uv "Ruff 检查需要，见 https://docs.astral.sh/uv/"
check gitleaks "暂存区密钥扫描，见 https://github.com/gitleaks/gitleaks"
check shellcheck "Shell 脚本检查，见 https://www.shellcheck.net/"
if [ -x services/workbench/node_modules/.bin/eslint ]; then
  echo "  [有] 工作台 ESLint"
else
  echo "  [缺] 工作台 ESLint：cd services/workbench && npm install"
  missing=1
fi

if [ "${missing}" -ne 0 ]; then
  echo ""
  echo "部分工具缺失，不影响提交，只是对应检查会被跳过。"
fi
