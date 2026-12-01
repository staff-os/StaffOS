# staffos-workbench

智能工作台前端（React 18 + Vite + TypeScript + Tailwind + shadcn 底座 + [assistant-ui](https://www.assistant-ui.com/)）。

重做 StaffOS 智能工作台的对话体验：Streaming 输出、中间状态、Tool Call 可视化、Thinking 可视化、Task Progress 可视化。后端零改动，复用 `staffos-backend` 的 `/api/v1/workbench/*` 接口与 SSE 事件协议。

## 架构

- **数据层**（与渲染库解耦）
  - `src/lib/agent-events.ts` — AgentEvent 事件协议
  - `src/lib/sse.ts` — SSE 流式消费
  - `src/store/agentRun.ts` — `applyEvent` reducer，把事件归并成结构化 `AgentRun`（Zustand + immer）
  - `src/store/workbench.ts` — 会话/实例/资源/发送/历史回放
- **渲染层**（assistant-ui）
  - `src/runtime/useWorkbenchRuntime.ts` + `convert.ts` — `useExternalStoreRuntime` 适配器：`AgentRun → ThreadMessageLike`（reasoning / tool-call / text parts）
  - `src/components/chat/*` — Thread、Markdown 文本、Thinking(reasoning)、Tool 卡片、PlanTimeline(Task Progress)、Composer 工具条/附件
  - `src/components/sidebar/*` — 会话侧栏、顶栏
- **认证体系**（react-i18next + zustand）
  - `src/stores/auth.ts` — 认证状态管理（token 存储、刷新、用户信息）
  - `src/stores/systemInit.ts` — 系统初始化状态检查
  - `src/views/LoginPage.tsx` — 账号密码 / 邮箱验证码登录
  - `src/views/SetupWizard.tsx` — 首次部署引导
  - `src/views/ForceChangePassword.tsx` — 强制修改密码
  - `src/views/AcceptInvite.tsx` — 邀请加入组织

## 开发

```bash
npm install
npm run dev        # http://localhost:4519 ，/api 代理到 http://localhost:4510（可用 API_PROXY_TARGET 覆盖）
npm run build      # tsc -b && vite build
npm run test       # vitest（applyEvent / convert 单测）
```

### 鉴权

本应用自带完整认证体系（登录页、首次部署引导、强制改密、邀请加入），不再依赖外部 portal 注入 token。

- 生产环境：nginx 托管静态产物 + `/api/` 反向代理到后端
- 本地 dev：Vite dev server 的 `/api/` 代理到 `http://localhost:4510`（可用 `API_PROXY_TARGET` 覆盖）

## 部署

`base` 为 `/`；构建产物由 nginx 托管为根路径应用，`/api/` 反向代理到后端服务。详见仓库根 `docker-compose.yml` 及 `deploy/` 部署脚本。
