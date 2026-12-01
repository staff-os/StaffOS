var __defProp = Object.defineProperty;
var __getOwnPropDesc = Object.getOwnPropertyDescriptor;
var __getOwnPropNames = Object.getOwnPropertyNames;
var __hasOwnProp = Object.prototype.hasOwnProperty;
var __esm = (fn, res) => function __init() {
  return fn && (res = (0, fn[__getOwnPropNames(fn)[0]])(fn = 0)), res;
};
var __export = (target, all) => {
  for (var name in all)
    __defProp(target, name, { get: all[name], enumerable: true });
};
var __copyProps = (to, from, except, desc) => {
  if (from && typeof from === "object" || typeof from === "function") {
    for (let key of __getOwnPropNames(from))
      if (!__hasOwnProp.call(to, key) && key !== except)
        __defProp(to, key, { get: () => from[key], enumerable: !(desc = __getOwnPropDesc(from, key)) || desc.enumerable });
  }
  return to;
};
var __toCommonJS = (mod) => __copyProps(__defProp({}, "__esModule", { value: true }), mod);

// src/send.ts
var send_exports = {};
__export(send_exports, {
  sendMarkdownMessage: () => sendMarkdownMessage,
  sendTextMessage: () => sendTextMessage,
  storeSessionWebhook: () => storeSessionWebhook
});
function storeSessionWebhook(entry) {
  const key = `${entry.conversationId}:${entry.senderStaffId}`;
  webhookStore.set(key, entry);
}
function getSessionWebhook(conversationId, staffId) {
  const key = `${conversationId}:${staffId}`;
  const entry = webhookStore.get(key);
  if (!entry) return null;
  if (Date.now() >= entry.expiredTime) {
    webhookStore.delete(key);
    return null;
  }
  return entry.webhook;
}
async function getAccessToken(account) {
  if (cachedToken && Date.now() < cachedToken.expiresAt) {
    return cachedToken.token;
  }
  const resp = await fetch(`${DINGTALK_API}/v1.0/oauth2/accessToken`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      appKey: account.clientId,
      appSecret: account.clientSecret
    })
  });
  if (!resp.ok) {
    throw new Error(`DingTalk accessToken failed: ${resp.status}`);
  }
  const body = await resp.json();
  const ttlMs = (body.expireIn > 0 ? body.expireIn : 7200) * 1e3 - TOKEN_CACHE_SAFETY_MARGIN_MS;
  cachedToken = {
    token: body.accessToken,
    expiresAt: Date.now() + Math.max(ttlMs, 6e4)
  };
  return body.accessToken;
}
async function sendViaWebhook(webhook, content, msgType = "text") {
  const body = msgType === "markdown" ? { msgtype: "markdown", markdown: { title: "Reply", text: content } } : { msgtype: "text", text: { content } };
  const resp = await fetch(webhook, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body)
  });
  return resp.ok;
}
async function sendViaRobotApi(account, staffId, content, msgType = "text") {
  const token = await getAccessToken(account);
  const robotCode = account.robotCode || account.clientId;
  const msgParam = msgType === "markdown" ? JSON.stringify({ title: "Reply", text: content }) : JSON.stringify({ content });
  const msgKey = msgType === "markdown" ? "sampleMarkdown" : "sampleText";
  const resp = await fetch(`${DINGTALK_API}/v1.0/robot/oToMessages/batchSend`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "x-acs-dingtalk-access-token": token
    },
    body: JSON.stringify({
      robotCode,
      userIds: [staffId],
      msgKey,
      msgParam
    })
  });
  if (!resp.ok) {
    const text = await resp.text().catch(() => "");
    console.error("[dingtalk-send] Robot API failed:", resp.status, text);
    return false;
  }
  return true;
}
async function sendTextMessage(account, to, content) {
  const [conversationId, staffId] = parseTarget(to);
  if (conversationId && staffId) {
    const webhook = getSessionWebhook(conversationId, staffId);
    if (webhook) {
      const ok = await sendViaWebhook(webhook, content);
      if (ok) {
        return { channel: "dingtalk", messageId: `dt-wh-${Date.now()}` };
      }
    }
  }
  if (staffId) {
    const ok = await sendViaRobotApi(account, staffId, content);
    if (ok) {
      return { channel: "dingtalk", messageId: `dt-api-${Date.now()}` };
    }
  }
  throw new Error(`DingTalk send failed: no valid delivery path for target "${to}"`);
}
async function sendMarkdownMessage(account, to, content) {
  const [conversationId, staffId] = parseTarget(to);
  if (conversationId && staffId) {
    const webhook = getSessionWebhook(conversationId, staffId);
    if (webhook) {
      const ok = await sendViaWebhook(webhook, content, "markdown");
      if (ok) {
        return { channel: "dingtalk", messageId: `dt-wh-${Date.now()}` };
      }
    }
  }
  if (staffId) {
    const ok = await sendViaRobotApi(account, staffId, content, "markdown");
    if (ok) {
      return { channel: "dingtalk", messageId: `dt-api-${Date.now()}` };
    }
  }
  throw new Error(`DingTalk markdown send failed for target "${to}"`);
}
function parseTarget(to) {
  if (to.includes(":")) {
    const [conversationId, staffId] = to.split(":", 2);
    return [conversationId || null, staffId || null];
  }
  return [null, to || null];
}
var DINGTALK_API, TOKEN_CACHE_SAFETY_MARGIN_MS, webhookStore, cachedToken;
var init_send = __esm({
  "src/send.ts"() {
    DINGTALK_API = "https://api.dingtalk.com";
    TOKEN_CACHE_SAFETY_MARGIN_MS = 5 * 60 * 1e3;
    webhookStore = /* @__PURE__ */ new Map();
    cachedToken = null;
  }
});

// index.ts
var index_exports = {};
__export(index_exports, {
  default: () => index_default
});
module.exports = __toCommonJS(index_exports);
var import_plugin_sdk = require("openclaw/plugin-sdk");

// src/runtime.ts
var runtime = null;
function setDingTalkRuntime(next) {
  runtime = next;
}
function getDingTalkRuntime() {
  if (!runtime) {
    throw new Error("DingTalk runtime not initialized");
  }
  return runtime;
}

// src/channel.ts
init_send();
var CHANNEL_KEY = "dingtalk";
var DEFAULT_ACCOUNT_ID = "default";
function getChannelSection(cfg) {
  return cfg.channels?.[CHANNEL_KEY];
}
function resolveAccount(cfg, accountId) {
  const section = getChannelSection(cfg);
  const accounts = section?.accounts ?? {};
  const id = accountId ?? DEFAULT_ACCOUNT_ID;
  const raw = accounts[id];
  if (!raw) {
    return {
      accountId: id,
      enabled: false,
      configured: false,
      clientId: "",
      clientSecret: "",
      robotCode: "",
      corpId: ""
    };
  }
  return {
    accountId: id,
    enabled: raw.enabled !== false,
    configured: Boolean(raw.clientId && raw.clientSecret),
    clientId: raw.clientId ?? "",
    clientSecret: raw.clientSecret ?? "",
    robotCode: raw.robotCode ?? raw.clientId ?? "",
    corpId: raw.corpId ?? ""
  };
}
var dingtalkPlugin = {
  id: CHANNEL_KEY,
  meta: {
    id: CHANNEL_KEY,
    label: "DingTalk",
    selectionLabel: "DingTalk (\u9489\u9489)",
    docsPath: "/channels/dingtalk",
    blurb: "DingTalk enterprise messaging via Stream protocol.",
    aliases: ["ding"]
  },
  capabilities: {
    chatTypes: ["direct", "channel"]
  },
  config: {
    listAccountIds: (cfg) => {
      const section = getChannelSection(cfg);
      return Object.keys(section?.accounts ?? {});
    },
    resolveAccount: (cfg, accountId) => resolveAccount(cfg, accountId),
    isConfigured: (account) => account.configured,
    isEnabled: (account) => account.enabled,
    describeAccount: (account) => ({
      accountId: account.accountId,
      enabled: account.enabled,
      configured: account.configured
    })
  },
  outbound: {
    deliveryMode: "direct",
    sendText: async ({ cfg, to, text, accountId }) => {
      const account = resolveAccount(cfg, accountId);
      const result = await sendTextMessage(account, to, text);
      getDingTalkRuntime().channel.activity.record({
        channel: CHANNEL_KEY,
        accountId: account.accountId,
        direction: "outbound"
      });
      return result;
    },
    sendMedia: async ({ cfg, to, text, mediaUrl, accountId }) => {
      const account = resolveAccount(cfg, accountId);
      const body = mediaUrl ? `${text || ""}
[${mediaUrl}]`.trim() : text || "";
      const result = await sendMarkdownMessage(account, to, body);
      getDingTalkRuntime().channel.activity.record({
        channel: CHANNEL_KEY,
        accountId: account.accountId,
        direction: "outbound"
      });
      return result;
    }
  },
  status: {
    buildAccountSnapshot: ({ account }) => ({
      accountId: account.accountId,
      enabled: account.enabled,
      configured: account.configured
    })
  }
};

// src/stream.ts
var import_ws = require("ws");
var DINGTALK_API2 = "https://api.dingtalk.com";
var OPEN_CONNECTION_PATH = "/v1.0/gateway/connections/open";
var ROBOT_TOPIC = "/v1.0/im/bot/messages/get";
var PING_TOPIC = "/v1.0/gateway/connections/ping";
var RECONNECT_BASE_MS = 3e3;
var RECONNECT_MAX_MS = 6e4;
var DingTalkStreamClient = class {
  account;
  ws = null;
  onMessage;
  stopped = false;
  reconnectAttempt = 0;
  constructor(account, onMessage) {
    this.account = account;
    this.onMessage = onMessage;
  }
  async start() {
    this.stopped = false;
    this.reconnectAttempt = 0;
    await this.connect();
  }
  stop() {
    this.stopped = true;
    if (this.ws) {
      try {
        this.ws.close();
      } catch {
      }
      this.ws = null;
    }
  }
  async connect() {
    if (this.stopped) return;
    try {
      const endpoint = await this.openConnection();
      this.setupWebSocket(endpoint);
      this.reconnectAttempt = 0;
    } catch (err) {
      console.error("[dingtalk-stream] Failed to open connection:", err);
      this.scheduleReconnect();
    }
  }
  async openConnection() {
    const resp = await fetch(`${DINGTALK_API2}${OPEN_CONNECTION_PATH}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        clientId: this.account.clientId,
        clientSecret: this.account.clientSecret,
        subscriptions: [
          { type: "EVENT", topic: "*" },
          { type: "CALLBACK", topic: ROBOT_TOPIC }
        ]
      })
    });
    if (!resp.ok) {
      const text = await resp.text().catch(() => "");
      throw new Error(`DingTalk gateway returned ${resp.status}: ${text}`);
    }
    const body = await resp.json();
    if (!body.endpoint || !body.ticket) {
      throw new Error("DingTalk gateway missing endpoint/ticket");
    }
    return { endpoint: body.endpoint, ticket: body.ticket };
  }
  setupWebSocket(ep) {
    const url = `${ep.endpoint}?ticket=${encodeURIComponent(ep.ticket)}`;
    const ws = new import_ws.WebSocket(url);
    this.ws = ws;
    ws.onopen = () => {
      console.log("[dingtalk-stream] WebSocket connected");
    };
    ws.onmessage = (event) => {
      try {
        const frame = JSON.parse(String(event.data));
        this.handleFrame(frame, ws);
      } catch (err) {
        console.error("[dingtalk-stream] Failed to parse frame:", err);
      }
    };
    ws.onerror = (event) => {
      console.error("[dingtalk-stream] WebSocket error:", event);
    };
    ws.onclose = () => {
      console.log("[dingtalk-stream] WebSocket closed");
      this.ws = null;
      if (!this.stopped) {
        this.scheduleReconnect();
      }
    };
  }
  handleFrame(frame, ws) {
    const topic = frame.headers?.topic;
    const messageId = frame.headers?.messageId;
    if (topic === PING_TOPIC || frame.type === "SYSTEM") {
      this.sendAck(ws, messageId);
      return;
    }
    if (frame.type === "CALLBACK" && topic === ROBOT_TOPIC) {
      try {
        const msg = JSON.parse(frame.data);
        this.onMessage(msg, this.account);
      } catch (err) {
        console.error("[dingtalk-stream] Failed to parse robot message:", err);
      }
      this.sendAck(ws, messageId);
      return;
    }
    if (messageId) {
      this.sendAck(ws, messageId);
    }
  }
  sendAck(ws, messageId) {
    if (ws.readyState !== import_ws.WebSocket.OPEN) return;
    const ack = {
      code: 200,
      headers: messageId ? { contentType: "application/json", messageId } : {},
      message: "OK",
      data: JSON.stringify({ response: "OK" })
    };
    try {
      ws.send(JSON.stringify(ack));
    } catch (err) {
      console.error("[dingtalk-stream] Failed to send ACK:", err);
    }
  }
  scheduleReconnect() {
    if (this.stopped) return;
    const delay = Math.min(
      RECONNECT_BASE_MS * Math.pow(2, this.reconnectAttempt),
      RECONNECT_MAX_MS
    );
    this.reconnectAttempt++;
    console.log(`[dingtalk-stream] Reconnecting in ${delay}ms (attempt ${this.reconnectAttempt})`);
    setTimeout(() => this.connect(), delay);
  }
};

// index.ts
init_send();
var GATEWAY_PORT_DEFAULT = 3e3;
var streamClient = null;
function getGatewayToken() {
  return process.env.GATEWAY_TOKEN || process.env.OPENCLAW_GATEWAY_TOKEN || "";
}
function getGatewayPort() {
  return parseInt(process.env.OPENCLAW_GATEWAY_PORT ?? "", 10) || GATEWAY_PORT_DEFAULT;
}
async function routeInboundMessage(msg, account) {
  if (msg.sessionWebhook) {
    storeSessionWebhook({
      webhook: msg.sessionWebhook,
      expiredTime: msg.sessionWebhookExpiredTime,
      conversationId: msg.conversationId,
      senderStaffId: msg.senderStaffId
    });
  }
  const text = msg.text?.content?.trim();
  if (!text) return;
  const gatewayPort = getGatewayPort();
  const token = getGatewayToken();
  const url = `http://localhost:${gatewayPort}/v1/chat/completions`;
  const sessionKey = `dingtalk:${msg.conversationId}:${msg.senderStaffId}`;
  const replyTarget = `${msg.conversationId}:${msg.senderStaffId}`;
  try {
    const resp = await fetch(url, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${token}`,
        "X-OpenClaw-Session-Key": sessionKey
      },
      body: JSON.stringify({
        // openclaw 的 OpenAI 兼容端点只接受 "openclaw" 或 "openclaw/<agentId>"
        // "main" 是单实例镜像里固定的默认 agent（/root/.openclaw/agents/main）
        model: "openclaw/main",
        messages: [{ role: "user", content: text }],
        stream: true
      })
    });
    if (!resp.ok || !resp.body) {
      console.error("[dingtalk] Gateway returned", resp.status);
      return;
    }
    let fullResponse = "";
    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      const chunk = decoder.decode(value, { stream: true });
      for (const line of chunk.split("\n")) {
        if (!line.startsWith("data: ")) continue;
        const data = line.slice(6).trim();
        if (data === "[DONE]") continue;
        try {
          const parsed = JSON.parse(data);
          const delta = parsed.choices?.[0]?.delta?.content;
          if (delta) fullResponse += delta;
        } catch {
        }
      }
    }
    if (fullResponse.trim()) {
      const { sendTextMessage: sendTextMessage2 } = await Promise.resolve().then(() => (init_send(), send_exports));
      await sendTextMessage2(account, replyTarget, fullResponse.trim());
    }
  } catch (err) {
    console.error("[dingtalk] Failed to route message to gateway:", err);
  }
}
var plugin = {
  id: "dingtalk",
  name: "DingTalk",
  description: "DingTalk channel plugin via Stream protocol",
  configSchema: (0, import_plugin_sdk.emptyPluginConfigSchema)(),
  register(api) {
    setDingTalkRuntime(api.runtime);
    api.registerChannel({ plugin: dingtalkPlugin });
    const accounts = dingtalkPlugin.config.listAccountIds(api.config);
    for (const accountId of accounts) {
      const account = resolveAccount(api.config, accountId);
      if (!account.configured || !account.enabled) continue;
      if (streamClient) {
        streamClient.stop();
      }
      streamClient = new DingTalkStreamClient(account, routeInboundMessage);
      streamClient.start().catch((err) => {
        console.error("[dingtalk] Failed to start Stream client:", err);
      });
      console.log(`[dingtalk] Stream client started for account "${accountId}"`);
      break;
    }
  }
};
var index_default = plugin;
