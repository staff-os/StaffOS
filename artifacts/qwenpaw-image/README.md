# qwenpaw-image

QwenPaw 引擎镜像制品，供 StaffOS 平台部署 `runtime=qwenpaw` 类型实例。

## 镜像内容

- 基础镜像 `python:3.12-slim`，pip 安装 PyPI 包 `qwenpaw`（版本由 `QWENPAW_VERSION` 构建参数指定）
- 预装 `websockets` / `httpx`，避免 staffos 插件 loader 启动时联网安装依赖
- 预装内置技能依赖与 Node.js 22 运行时，详见下节
- `bridges/qwenpaw/` 目录插件随镜像打包到 `/opt/qwenpaw/plugins-src/staffos`，entrypoint 每次启动刷新到 `${QWENPAW_WORKING_DIR}/plugins/staffos`
- Web 控制台端口 `8088`（`qwenpaw app --host 0.0.0.0 --port 8088`）

## 内置技能依赖

内置技能的脚本原本要求用户运行时 `pip install` / `npm install -g` / `npx playwright install`，内网环境拿不到 PyPI 与 npm registry，技能实际不可用。依赖改为构建期预装，运行时零联网。

清单文件：

| 文件 | 内容 |
| --- | --- |
| `skill-python-requirements.txt` | reportlab、pypdf、matplotlib、pandas、openpyxl、pyyaml、markitdown[pptx]、python-docx |
| `skill-npm-globals.txt` | playwright、pptxgenjs、react、react-dom、react-icons、sharp、dotenv、@mermaid-js/mermaid-cli |
| `puppeteer-config.json` | mermaid-cli 渲染时的 Chromium 启动参数（关沙箱） |

覆盖的技能：minimax-pdf、minimax-xlsx、pptx-generator、mermaid-diagram、skill-creator、capability-evolver。multi-search-engine、tencent-docs、tencent-meeting-skill 无脚本依赖，本就可用。

三个必须保持的约束：

- **依赖不能装在 `/root/.qwenpaw` 下**。实例部署时宿主机数据目录 bind mount 到该路径（见 `docker_provider._build_compose`），空目录会遮盖镜像内预置文件。当前依赖分别落在 site-packages、`/usr/local/lib/node_modules`、`/opt/ms-playwright`，均在挂载点之外
- **Node.js 用多阶段从 `node:22-bookworm-slim` 取二进制**，不能整体 `COPY /usr/local` —— 会覆盖 `python:3.12-slim` 自己的 Python 安装。Debian 源里的 nodejs 版本过旧，不走 apt
- **`NODE_PATH=/usr/local/lib/node_modules` 必须保留**。技能脚本用 `require("playwright")` 直接加载全局包，例如 `minimax-pdf/scripts/render_cover.js`；缺了它会退回 `npm root -g` 探测路径

### 只保留一份 Chromium

镜像里有三方要用无头浏览器，都指向同一份：

- **npm playwright** — 技能脚本 `require("playwright")` 的来源，由它执行 `playwright install chromium`
- **Python playwright** — `qwenpaw` 的传递依赖，装在 site-packages。它与 npm 版共用 `PLAYWRIGHT_BROWSERS_PATH`，但只认自己版本对应的 revision 目录，所以 `skill-npm-globals.txt` 把 npm 版 **pin 到与之相同的版本**，构建期自检比对两侧版本号，qwenpaw 升级导致漂移时直接构建失败
- **puppeteer**（mermaid-cli 依赖）— 装它时默认会再下一份 Chrome，用 `PUPPETEER_SKIP_DOWNLOAD=1` 跳过，把 playwright 那份（路径带 revision）软链成固定的 `/opt/ms-playwright/chrome` 供 `PUPPETEER_EXECUTABLE_PATH` 指向

两个额外的坑：

- **`/usr/local/bin/playwright` 会撞名。** Python playwright 先占了这个命令，`npm install -g playwright` 直接 EEXIST 中断构建，所以 npm 安装前先 `rm -f` 掉。Node 侧 `require()` 与 Python 侧 `import` 都不经过这个文件，删了只是让 npm 版接管 CLI；Python 侧仍可用 `python -m playwright`
- **root 下的沙箱行为两者不同。** playwright 默认就关沙箱，puppeteer 不关，起不来。所以 mermaid-cli 调用必须带 `-p /opt/qwenpaw/puppeteer-config.json`，这一点写进了 mermaid-diagram 的 SKILL.md

新增带脚本的技能时，把依赖补进上述清单。`staffos-backend/tests/test_skill_dependencies.py` 会扫描技能目录里的安装声明与清单比对，漏项直接测试失败。

### 不在预装范围

- **find-skills**：`npx skills` 本身是从网上拉技能的包管理器，内网预装无意义
- **minimax-docx**：依赖 .NET SDK 8.0（约 1GB+），预装导致镜像膨胀过大且内网无法 restore NuGet 包。技能源码仍保留在镜像中，但运行时需要 .NET SDK 才能工作；如需启用，用户需在实例上手动安装 .NET SDK

find-skills 在 `test_skill_dependencies.py` 的 `_OUT_OF_SCOPE_SKILLS` 中豁免。

## entrypoint 行为

1. 读取 `STAFFOS_*` 环境变量
2. 首启前写 `.telemetry_collected` 标记 `opted_out=true`，永久关闭匿名遥测
3. 仅当 `config.json` 不存在时执行 `qwenpaw init --defaults --accept-security`（`--defaults` 在配置已存在时会直接覆盖，因此禁止重复执行）
4. 幂等补全 `config.json`：`channels.staffos` 缺失时补 `{"enabled": true}`，已显式配置则不改动
5. 前台 `exec qwenpaw app`，PID 1 接收 SIGTERM 以支持平台重启

## 构建

```bash
cd artifacts
./build.sh qwenpaw                       # 自动检测 PyPI 最新 2.x 版本
./build.sh qwenpaw --version 2.0.0b5     # 指定版本
```

构建上下文为仓库根目录（需要 COPY 根目录下的 `bridges/qwenpaw/` 和 `artifacts/qwenpaw-image/`），由 build.sh 统一处理。

## 版本说明

- StaffOS 插件要求 QwenPaw >= 2.0.0；上游 2.0.0 正式版发布前使用 beta 版（如 `2.0.0b5`），QwenPaw 的插件版本兼容检查会把 pre-release 归一化为其 base 版本（2.0.0b5 按 2.0.0 处理），可正常加载
- 上游 2.0.0 正式版发布到 PyPI 后，`./build.sh qwenpaw` 自动检测将优先选中正式版

## 环境变量

| 变量 | 说明 |
| --- | --- |
| `STAFFOS_API_URL` / `STAFFOS_TUNNEL_URL` | 平台 API / tunnel 地址（兼容 `STAFFOS_*`） |
| `STAFFOS_INSTANCE_ID` / `STAFFOS_TOKEN` | 实例标识与认证 token |
| `STAFFOS_WORKSPACE_ID` | 工作区标识 |
| `QWENPAW_WORKING_DIR` | 数据目录，默认 `/root/.qwenpaw` |
| `QWENPAW_SECRET_DIR` | 密钥目录，默认 `${QWENPAW_WORKING_DIR}/.secret`（改到卷内以持久化 provider 密钥） |
| `QWENPAW_HOST` / `QWENPAW_PORT` | Web 控制台绑定地址，默认 `0.0.0.0:8088` |
| `QWENPAW_AUTH_ENABLED` | 控制台鉴权开关，默认关闭；8088 仅应在集群内暴露，如需对外必须开启并配 `QWENPAW_AUTH_USERNAME` / `QWENPAW_AUTH_PASSWORD` |

## 已知注意点

- QwenPaw 自带 heartbeat（默认每 6h 触发一次 agent 心跳），如需关闭可在 `config.json` 调整
- 控制台管理 API 默认无鉴权，K8s Service 保持 ClusterIP，不配置 Ingress
