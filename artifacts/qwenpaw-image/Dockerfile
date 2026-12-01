# 构建上下文为仓库根目录（需 COPY bridges/qwenpaw/ 和 artifacts/qwenpaw-image/），由 build.sh 统一处理
FROM python:3.12-slim

ARG QWENPAW_VERSION=2.0.0b5
ARG IMAGE_VERSION=v0.1.0
ARG PIP_INDEX_URL=""
ARG PIP_TRUSTED_HOST=""
ARG NPM_REGISTRY=""
ARG APT_MIRROR=""

ENV PIP_INDEX_URL=${PIP_INDEX_URL} \
    PIP_TRUSTED_HOST=${PIP_TRUSTED_HOST} \
    QWENPAW_WORKING_DIR=/root/.qwenpaw

# bubblewrap 是 QwenPaw 在 Linux 上的首选沙箱后端（次选 Landlock 需内核 >= 5.13）。
# 缺了它且内核低于 5.13 时，Bash 的 SANDBOX_FALLBACK 会被升级成人工审批，
# agent 每执行一条命令都要用户点一次。容器还需放开 seccomp 才能创建 user
# namespace，见 docker_provider._build_compose 的 security_opt。
RUN if [ -n "$APT_MIRROR" ]; then \
      sed -i "s|deb.debian.org|${APT_MIRROR}|g" /etc/apt/sources.list.d/debian.sources; \
    fi && \
    apt-get update && \
    apt-get install -y --no-install-recommends \
      ca-certificates curl git procps bubblewrap \
      pandoc fonts-noto-cjk fonts-liberation zip unzip && \
    rm -rf /var/lib/apt/lists/*

COPY artifacts/qwenpaw-image/python-constraints.txt /opt/qwenpaw/python-constraints.txt

# websockets 为 staffos 插件依赖，预装以免插件 loader 启动时联网 pip install
RUN pip install --no-cache-dir --constraint /opt/qwenpaw/python-constraints.txt \
      "qwenpaw==${QWENPAW_VERSION}" "websockets>=12.0" "httpx>=0.27"

# ---------- 内置技能依赖 ----------
# 技能脚本里的 pip install / npm install 在内网必然失败，依赖必须构建期装好。
# 装在 site-packages 与 /usr/local、/opt 下：实例只 bind mount /root/.qwenpaw
# （见 docker_provider._build_compose），这些路径不会被空目录遮盖。

# Debian 源里的 nodejs 过旧，从官方镜像取二进制。底座是 trixie（glibc 更新），
# bookworm 编出来的二进制向前兼容，能跑。
# 不可整体 COPY /usr/local —— 会覆盖 python:3.12-slim 自己的 Python 安装。
COPY --from=node:22-bookworm-slim /usr/local/bin/node /usr/local/bin/node
COPY --from=node:22-bookworm-slim /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/npm
RUN ln -sf /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm && \
    ln -sf /usr/local/lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx

# NODE_PATH 让技能脚本的 require() 直接命中全局包，
# 例如 minimax-pdf/scripts/render_cover.js 的 require("playwright")。
ENV NODE_PATH=/usr/local/lib/node_modules \
    PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright

# mermaid-cli 依赖 puppeteer，装它时默认会再拉一份 Chrome（约 150MB）。
# 跳过下载，指向 playwright 那份 —— 下面的 RUN 会把版本号目录软链成固定路径。
ENV PUPPETEER_SKIP_DOWNLOAD=1 \
    PUPPETEER_EXECUTABLE_PATH=/opt/ms-playwright/chrome

COPY artifacts/qwenpaw-image/skill-python-requirements.txt /opt/qwenpaw/skill-python-requirements.txt
RUN pip install --no-cache-dir \
      --constraint /opt/qwenpaw/python-constraints.txt \
      -r /opt/qwenpaw/skill-python-requirements.txt

# qwenpaw 传递依赖 Python 版 playwright，它在 /usr/local/bin/playwright 放了同名
# 命令，npm 全局装 playwright 会 EEXIST 中断。技能脚本要的是 Node 侧的
# require("playwright")，让 npm 版接管这个命令；Python 侧 import 不受影响，
# 其 CLI 仍可用 python -m playwright 调用。
COPY artifacts/qwenpaw-image/skill-npm-globals.txt /opt/qwenpaw/skill-npm-globals.txt
RUN if [ -n "$NPM_REGISTRY" ]; then npm config set registry "$NPM_REGISTRY"; fi && \
    rm -f /usr/local/bin/playwright && \
    npm install -g $(grep -vE '^\s*#|^\s*$' /opt/qwenpaw/skill-npm-globals.txt | awk '{print $1}') && \
    npx playwright install --with-deps chromium && \
    ln -sf "$(node -e "console.log(require('playwright').chromium.executablePath())")" \
      "${PUPPETEER_EXECUTABLE_PATH}" && \
    npm cache clean --force && \
    rm -rf /var/lib/apt/lists/*

# 容器以 root 运行，Chromium 的 setuid sandbox 起不来。playwright 默认就关了沙箱，
# puppeteer 没有，必须显式传参 —— mermaid-diagram 的 SKILL.md 引用同一个路径。
COPY artifacts/qwenpaw-image/puppeteer-config.json /opt/qwenpaw/puppeteer-config.json

# 依赖装不上就让构建失败，避免推到内网才发现
RUN python3 -c "import reportlab, pypdf, matplotlib, pandas, openpyxl, yaml, markitdown, docx" && \
    node -e "require('playwright'); require('pptxgenjs'); require('dotenv')" && \
    node -e "const {chromium} = require('playwright'); if (!require('fs').existsSync(chromium.executablePath())) { throw new Error('chromium missing'); }" && \
    NPM_PW="$(node -e "console.log(require('playwright/package.json').version)")" && \
    PIP_PW="$(python3 -c 'import importlib.metadata as m; print(m.version("playwright"))')" && \
    { [ "$NPM_PW" = "$PIP_PW" ] || \
      { echo "playwright 版本漂移 npm=$NPM_PW python=$PIP_PW，请同步 skill-npm-globals.txt 的 pin"; exit 1; }; } && \
    printf 'graph TD\n  A-->B\n' > /tmp/probe.mmd && \
    mmdc -i /tmp/probe.mmd -o /tmp/probe.svg -p /opt/qwenpaw/puppeteer-config.json && \
    test -s /tmp/probe.svg && \
    rm -f /tmp/probe.mmd /tmp/probe.svg

COPY bridges/qwenpaw/ /opt/qwenpaw/plugins-src/staffos/

COPY artifacts/qwenpaw-image/inject-staffos-channel.py /opt/qwenpaw/inject-staffos-channel.py
COPY artifacts/qwenpaw-image/docker-entrypoint.sh /opt/qwenpaw/docker-entrypoint.sh
RUN chmod +x /opt/qwenpaw/docker-entrypoint.sh

RUN echo "${IMAGE_VERSION}" > /opt/qwenpaw/.qwenpaw-version

EXPOSE 8088
WORKDIR /root

ENTRYPOINT ["/opt/qwenpaw/docker-entrypoint.sh"]
