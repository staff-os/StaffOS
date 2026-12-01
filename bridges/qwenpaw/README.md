# qwenpaw bridge (bridges/qwenpaw)

QwenPaw 目录插件:注册 `staffos` channel,把 QwenPaw 实例接入 StaffOS 平台 tunnel。

## 工作方式

- 插件按 QwenPaw 目录插件规范交付(`plugin.json` + `main.py` 导出 `plugin` 对象),部署时放入 `~/.qwenpaw/plugins/staffos/`。
- `StaffOSChannel.start()` 建立到 `STAFFOS_TUNNEL_URL`(缺省由 `STAFFOS_API_URL` 推导)的 WebSocket 连接并完成实例认证。
- tunnel 下发的 `chat.request` 转成 QwenPaw `AgentRequest` 入队,走完整 agent 循环(会话、记忆、Skills、沙箱全部生效);会话键为 `workspace:<workspace_id>`。
- agent 产出的消息事件回传为 `chat.response.chunk`(reasoning 消息回传为 `.thinking`),请求结束发送 `.done`,失败发送 `.error`。
- `no_reply=true` 的上下文注入请求:消息照常进入会话,但立即回 `.done` 并丢弃回复。

## 配置

优先读取 QwenPaw 渠道配置字段(控制台可见),缺省回退环境变量:

| 配置字段 | 环境变量 | 说明 |
|---------|---------|------|
| `api_url` | `STAFFOS_API_URL` | 平台 API 地址(如 `http://backend:4510/api/v1`) |
| `tunnel_url` | `STAFFOS_TUNNEL_URL` | tunnel WebSocket 地址,缺省由 API 地址推导 |
| `instance_id` | `STAFFOS_INSTANCE_ID` | 实例 ID |
| `token` | `STAFFOS_TOKEN` | 实例 Token |

启用方式:`~/.qwenpaw/config.json` 中 `channels.staffos = {"enabled": true}`(镜像 entrypoint 自动写入)。

## 测试

```bash
cd bridges/qwenpaw
python -m pytest tests/ -v
```

测试通过 stub 的 qwenpaw 模块加载插件(加载方式与 QwenPaw PluginLoader 一致),不依赖真实 QwenPaw 安装。
