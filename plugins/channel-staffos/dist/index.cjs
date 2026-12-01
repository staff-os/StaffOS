var __create = Object.create;
var __defProp = Object.defineProperty;
var __getOwnPropDesc = Object.getOwnPropertyDescriptor;
var __getOwnPropNames = Object.getOwnPropertyNames;
var __getProtoOf = Object.getPrototypeOf;
var __hasOwnProp = Object.prototype.hasOwnProperty;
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
var __toESM = (mod, isNodeMode, target) => (target = mod != null ? __create(__getProtoOf(mod)) : {}, __copyProps(
  // If the importer is in node compatibility mode or this is not an ESM
  // file that has been converted to a CommonJS file using a Babel-
  // compatible transform (i.e. "__esModule" has not been set), then set
  // "default" to the CommonJS "module.exports" for node compatibility.
  isNodeMode || !mod || !mod.__esModule ? __defProp(target, "default", { value: mod, enumerable: true }) : target,
  mod
));
var __toCommonJS = (mod) => __copyProps(__defProp({}, "__esModule", { value: true }), mod);

// index.ts
var index_exports = {};
__export(index_exports, {
  default: () => index_default
});
module.exports = __toCommonJS(index_exports);
var import_plugin_sdk = require("openclaw/plugin-sdk");

// src/runtime.ts
var runtime = null;
function setStaffOSRuntime(next) {
  runtime = next;
}
function getStaffOSRuntime() {
  if (!runtime) {
    throw new Error("StaffOS runtime not initialized");
  }
  return runtime;
}

// src/thinking-router.ts
function extractReasoning(chunk) {
  const delta = chunk?.choices?.[0]?.delta;
  const r = delta?.reasoning_content ?? delta?.reasoning;
  return typeof r === "string" ? r : "";
}
var ThinkingRouter = class {
  source = null;
  _sentSseThinking = false;
  /** bus thinking 事件是否应转发（SSE 已认领来源时返回 false）。 */
  acceptBus() {
    if (this.source === "sse") return false;
    this.source = "bus";
    return true;
  }
  /** SSE reasoning 增量是否应转发（bus 已认领来源时返回 false）。 */
  acceptSse() {
    if (this.source === "bus") return false;
    this.source = "sse";
    this._sentSseThinking = true;
    return true;
  }
  /** 是否已通过 SSE 转发过思考（用于流结束时的成功判定）。 */
  get sentSseThinking() {
    return this._sentSseThinking;
  }
};
function shouldSendDone(args) {
  return args.hasContent || args.forwardedEventsSeen > 0 || args.sentSseThinking;
}

// src/think-tag-filter.ts
var OPEN_TAG_RE = /<\s*think\b[^>]*>/i;
var CLOSE_TAG_RE = /<\/\s*think\s*>/i;
var MAX_TAG_TAIL = 64;
function looksLikePartialOpenTag(suffix) {
  if (!suffix.startsWith("<") || suffix.includes(">")) return false;
  const body = suffix.slice(1).trimStart().toLowerCase();
  if (!body) return true;
  if ("think".startsWith(body)) return true;
  if (body.startsWith("think")) {
    if (body.length === "think".length) return true;
    const next = body["think".length];
    return !/[a-z0-9_-]/i.test(next || "");
  }
  return false;
}
function partialOpenSuffix(text) {
  const start = Math.max(0, text.length - MAX_TAG_TAIL);
  for (let index = start; index < text.length; index += 1) {
    const suffix = text.slice(index);
    if (looksLikePartialOpenTag(suffix)) return suffix;
  }
  return "";
}
var ThinkTagStreamFilter = class {
  buffer = "";
  insideThink = false;
  thinkBuf = "";
  /** 喂入一段内容增量，返回剥离 <think> 后的可见正文。 */
  feed(chunk) {
    if (!chunk) return "";
    this.buffer += chunk;
    return this.drain(false);
  }
  /** 流结束时调用：吐出残留可见正文；未闭合的 <think> 当作思考收尾。 */
  flush() {
    return this.drain(true);
  }
  /** 取走自上次以来捕获的内联 think 文本（增量转发用）。 */
  consumeThinking() {
    const t = this.thinkBuf;
    this.thinkBuf = "";
    return t;
  }
  drain(final) {
    const output = [];
    while (this.buffer) {
      if (this.insideThink) {
        const closeMatch = this.buffer.match(CLOSE_TAG_RE);
        if (!closeMatch || closeMatch.index === void 0) {
          if (final) {
            this.thinkBuf += this.buffer;
            this.buffer = "";
            this.insideThink = false;
          } else if (this.buffer.length > MAX_TAG_TAIL) {
            this.thinkBuf += this.buffer.slice(0, this.buffer.length - MAX_TAG_TAIL);
            this.buffer = this.buffer.slice(this.buffer.length - MAX_TAG_TAIL);
          }
          break;
        }
        this.thinkBuf += this.buffer.slice(0, closeMatch.index);
        this.buffer = this.buffer.slice(closeMatch.index + closeMatch[0].length);
        this.insideThink = false;
        continue;
      }
      const openMatch = this.buffer.match(OPEN_TAG_RE);
      if (openMatch && openMatch.index !== void 0) {
        output.push(this.buffer.slice(0, openMatch.index));
        this.buffer = this.buffer.slice(openMatch.index + openMatch[0].length);
        this.insideThink = true;
        continue;
      }
      const keep = partialOpenSuffix(this.buffer);
      if (keep) {
        output.push(this.buffer.slice(0, -keep.length));
        this.buffer = final ? "" : keep;
      } else {
        output.push(this.buffer);
        this.buffer = "";
      }
      break;
    }
    return output.join("");
  }
};

// src/tunnel-client.ts
var TUNNEL_BUILD_MARKER = `tunnel-client.ts loaded @ ${(/* @__PURE__ */ new Date()).toISOString()} (build=${process.env.OPENCLAW_BUILD_ID ?? "dev"})`;
console.log("[tunnel-tool] %s", TUNNEL_BUILD_MARKER);
var RECONNECT_BASE_MS = 1e3;
var RECONNECT_MAX_MS = 3e4;
var PONG_TIMEOUT_MS = 45e3;
var GATEWAY_PORT_DEFAULT = 3e3;
var _instance = null;
function getTunnelClient() {
  if (!_instance) throw new Error("TunnelClient not started");
  return _instance;
}
function isProtocolDowngraded() {
  return _instance?.downgraded ?? false;
}
function deriveTunnelUrl(apiUrl) {
  const wsUrl = apiUrl.replace(/^https:\/\//, "wss://").replace(/^http:\/\//, "ws://").replace(/\/+$/, "");
  return `${wsUrl}/tunnel/connect`;
}
var LOCAL_GATEWAY_MODELS = ["openclaw", "openclaw/default", "openclaw/main"];
function deriveDefaultChatModel(cfg) {
  const agents = cfg.agents;
  const defaults = agents?.defaults;
  const model = defaults?.model;
  let modelName = "";
  if (typeof model === "string" && model.trim()) {
    modelName = model.trim();
  } else if (model && typeof model === "object") {
    const primary = model.primary;
    if (typeof primary === "string" && primary.trim()) {
      modelName = primary.trim();
    }
  }
  if (modelName && !LOCAL_GATEWAY_MODELS.includes(modelName)) {
    console.log("[tunnel] Model '%s' not in local gateway models, using 'openclaw/main'", modelName);
    return "openclaw/main";
  }
  return modelName || process.env.OPENCLAW_DEFAULT_MODEL || "openclaw/main";
}
function startTunnelClient(cfg, callbacks) {
  if (_instance) {
    console.log("[tunnel] Shutting down previous TunnelClient before re-init");
    _instance.disconnect();
    _instance = null;
  }
  const section = cfg.channels?.["staffos"];
  const accounts = section?.accounts ?? {};
  const defaultAccount = accounts["default"];
  const explicitUrl = section?.tunnelUrl ?? "";
  const apiUrl = defaultAccount?.apiUrl ?? "";
  const tunnelUrl = explicitUrl || (apiUrl ? deriveTunnelUrl(apiUrl) : "");
  const instanceId = defaultAccount?.instanceId ?? "";
  const token = defaultAccount?.apiToken ?? "";
  const defaultChatModel = deriveDefaultChatModel(cfg);
  if (!tunnelUrl || !instanceId || !token) {
    console.warn(
      "[tunnel] Missing config \u2014 tunnelUrl=%s instanceId=%s token=%s",
      tunnelUrl ? "set" : "MISSING",
      instanceId ? "set" : "MISSING",
      token ? "set" : "MISSING"
    );
    _instance = new TunnelClient(
      tunnelUrl,
      instanceId,
      token,
      defaultChatModel,
      callbacks
    );
    return _instance;
  }
  if (!explicitUrl) {
    console.log("[tunnel] Derived tunnelUrl from apiUrl: %s", tunnelUrl);
  }
  _instance = new TunnelClient(
    tunnelUrl,
    instanceId,
    token,
    defaultChatModel,
    callbacks
  );
  _instance.connect();
  return _instance;
}
var SEND_BUFFER_MAX = 64;
function tryGetAgentEventBus() {
  try {
    const runtime2 = getStaffOSRuntime();
    const bus = runtime2?.events?.onAgentEvent;
    if (!bus) {
      console.warn(
        "[tunnel-tool] runtime.events.onAgentEvent is unavailable; tool events will be dropped. runtime keys=%s, events keys=%s",
        runtime2 ? Object.keys(runtime2).join(",") : "<no-runtime>",
        runtime2?.events ? Object.keys(runtime2.events).join(",") : "<no-events>"
      );
      return null;
    }
    return bus;
  } catch (err) {
    console.warn("[tunnel-tool] getStaffOSRuntime() threw:", err);
    return null;
  }
}
var FORWARDED_AGENT_STREAMS = /* @__PURE__ */ new Set(["tool", "thinking", "plan"]);
var TunnelClient = class {
  constructor(backendUrl, instanceId, token, defaultChatModel, callbacks) {
    this.backendUrl = backendUrl;
    this.instanceId = instanceId;
    this.token = token;
    this.defaultChatModel = defaultChatModel;
    this.callbacks = callbacks;
  }
  ws = null;
  reconnectAttempt = 0;
  reconnectTimer = null;
  lastPong = Date.now();
  pingCheckTimer = null;
  closed = false;
  _protocolDowngraded = false;
  learningHandler = null;
  sendBuffer = [];
  // In-flight chat requests keyed by the originating chat.request id, so a
  // chat.cancel can abort the gateway fetch and truly stop the upstream agent
  // run (the gateway watches client disconnect and aborts its AbortController).
  inflightChats = /* @__PURE__ */ new Map();
  get downgraded() {
    return this._protocolDowngraded;
  }
  setLearningHandler(handler) {
    this.learningHandler = handler;
  }
  connect() {
    if (this.closed || !this.backendUrl) return;
    try {
      this.ws = new WebSocket(this.backendUrl);
    } catch (err) {
      console.error("[tunnel] WebSocket creation failed:", err);
      this.scheduleReconnect();
      return;
    }
    const ws = this.ws;
    ws.addEventListener("open", () => {
      if (this.ws !== ws) return;
      console.log("[tunnel] Connected, sending auth...");
      this.send({
        id: crypto.randomUUID(),
        type: "auth",
        payload: { instance_id: this.instanceId, token: this.token },
        ts: Date.now()
      });
    });
    ws.addEventListener("message", (event) => {
      if (this.ws !== ws) return;
      try {
        const msg = typeof event.data === "string" ? JSON.parse(event.data) : event.data;
        this.handleMessage(msg);
      } catch (err) {
        console.error("[tunnel] Failed to parse message:", err);
      }
    });
    ws.addEventListener("close", (event) => {
      if (this.ws !== ws) {
        console.debug("[tunnel] Ignoring close on superseded WebSocket");
        return;
      }
      console.warn(
        "[tunnel] Connection closed: code=%d reason=%s",
        event.code,
        event.reason
      );
      this.callbacks?.onClose?.(event.code, event.reason);
      this.cleanup();
      if (!this.closed) this.scheduleReconnect();
    });
    ws.addEventListener("error", (err) => {
      if (this.ws !== ws) return;
      console.error("[tunnel] WebSocket error:", err);
      setTimeout(() => {
        if (this.ws === ws && !this.closed) {
          console.warn("[tunnel] No close event after error, forcing reconnect");
          this.cleanup();
          this.scheduleReconnect();
        }
      }, 3e3);
    });
  }
  disconnect() {
    this.closed = true;
    this.cleanup();
    if (this.ws) {
      try {
        this.ws.close(1e3, "client_shutdown");
      } catch {
      }
      this.ws = null;
    }
  }
  send(msg) {
    const current = _instance;
    if (current && current !== this && current.ws?.readyState === WebSocket.OPEN) {
      current.send(msg);
      return;
    }
    if (!this.ws || this.ws.readyState !== WebSocket.OPEN) {
      if (msg.type !== "auth" && this.sendBuffer.length < SEND_BUFFER_MAX) {
        this.sendBuffer.push(msg);
        console.debug(
          "[tunnel] Buffered message (type=%s, buffered=%d)",
          msg.type,
          this.sendBuffer.length
        );
      } else if (this.sendBuffer.length >= SEND_BUFFER_MAX) {
        console.warn("[tunnel] Send buffer full, dropping message type=%s", msg.type);
      }
      return;
    }
    const data = {
      id: msg.id,
      type: msg.type,
      payload: msg.payload,
      ts: msg.ts
    };
    if (msg.replyTo) data.replyTo = msg.replyTo;
    if (msg.traceId) data.traceId = msg.traceId;
    this.ws.send(JSON.stringify(data));
  }
  flushSendBuffer() {
    if (this.sendBuffer.length === 0) return;
    console.log("[tunnel] Flushing %d buffered messages", this.sendBuffer.length);
    const pending = this.sendBuffer.splice(0);
    for (const msg of pending) {
      this.send(msg);
    }
  }
  sendCollaboration(payload) {
    this.send({
      id: crypto.randomUUID(),
      type: "collaboration.message",
      payload,
      ts: Date.now()
    });
  }
  handleMessage(msg) {
    switch (msg.type) {
      case "auth.ok":
        console.log("[tunnel] Authenticated successfully");
        this.reconnectAttempt = 0;
        this.lastPong = Date.now();
        this.startPingCheck();
        this.flushSendBuffer();
        this.callbacks?.onAuthOk?.();
        break;
      case "auth.error": {
        const reason = String(msg.payload?.reason ?? "unknown");
        console.error("[tunnel] Auth failed:", reason);
        this.closed = true;
        this.ws?.close();
        this.callbacks?.onAuthError?.(reason);
        break;
      }
      case "ping":
        this.send({
          id: crypto.randomUUID(),
          type: "pong",
          payload: {},
          ts: Date.now()
        });
        this.lastPong = Date.now();
        break;
      case "chat.request":
        this.handleChatRequest(msg);
        break;
      case "chat.cancel": {
        const cancelId = String(msg.payload?.id ?? "");
        const ac = this.inflightChats.get(cancelId);
        console.log(
          "[tunnel] Chat cancel received for: %s (inflight=%s)",
          cancelId,
          ac ? "yes" : "no"
        );
        ac?.abort();
        break;
      }
      case "learning.task":
        this.handleLearningTask(msg);
        break;
      case "config.push":
        console.log("[tunnel] Config push received:", msg.payload);
        break;
      default:
        console.warn("[tunnel] Unknown message type:", msg.type);
    }
  }
  async handleChatRequest(msg) {
    const gatewayPort = parseInt(process.env.OPENCLAW_GATEWAY_PORT ?? "", 10) || GATEWAY_PORT_DEFAULT;
    const url = `http://localhost:${gatewayPort}/v1/chat/completions`;
    const abortController = new AbortController();
    this.inflightChats.set(msg.id, abortController);
    const messages = msg.payload.messages;
    const sessionKey = msg.payload.workspace_id ? `workspace:${msg.payload.workspace_id}` : void 0;
    let seenRunId;
    const pendingAgentEvents = [];
    const thinkingRouter = new ThinkingRouter();
    const contentFilter = new ThinkTagStreamFilter();
    const subscribe = tryGetAgentEventBus();
    console.log(
      "[tunnel-tool] handleChatRequest start: replyTo=%s subscribe=%s sessionKey=%s",
      msg.id,
      subscribe ? "available" : "MISSING",
      sessionKey ?? "<none>"
    );
    const forwardAgentEvent = (evt) => {
      if (!FORWARDED_AGENT_STREAMS.has(evt.stream)) return;
      if (evt.stream === "thinking" && !thinkingRouter.acceptBus()) return;
      this.send({
        id: crypto.randomUUID(),
        type: "chat.response.agent_event",
        replyTo: msg.id,
        traceId: msg.traceId,
        payload: {
          stream: evt.stream,
          data: evt.data ?? {},
          seq: evt.seq
        },
        ts: Date.now()
      });
    };
    let totalEventsSeen = 0;
    let forwardedEventsSeen = 0;
    const onAgentEvent = (evt) => {
      if (!evt || typeof evt !== "object" || typeof evt.runId !== "string") return;
      totalEventsSeen++;
      const willForward = FORWARDED_AGENT_STREAMS.has(evt.stream);
      if (willForward) forwardedEventsSeen++;
      if (totalEventsSeen === 1 || willForward || totalEventsSeen % 30 === 0) {
        console.log(
          "[tunnel-tool] recv #%d stream=%s runId=%s seenRunId=%s",
          totalEventsSeen,
          evt.stream,
          evt.runId,
          seenRunId ?? "<pending>"
        );
      }
      if (seenRunId === void 0) {
        if (pendingAgentEvents.length < 256) pendingAgentEvents.push(evt);
        return;
      }
      if (evt.runId !== seenRunId) return;
      forwardAgentEvent(evt);
    };
    const unsubscribe = subscribe ? subscribe(onAgentEvent) : null;
    const onceRunIdResolved = (runId) => {
      if (seenRunId !== void 0) return;
      seenRunId = runId;
      const bufferedTotal = pendingAgentEvents.length;
      let replayed = 0;
      for (const evt of pendingAgentEvents) {
        if (evt.runId === runId) {
          replayed++;
          forwardAgentEvent(evt);
        }
      }
      console.log(
        "[tunnel-tool] runId resolved: %s (buffered=%d, replayed=%d)",
        runId,
        bufferedTotal,
        replayed
      );
      pendingAgentEvents.length = 0;
    };
    const maybeForwardReasoning = (chunk) => {
      const reasoning = extractReasoning(chunk);
      if (!reasoning) return;
      if (!thinkingRouter.acceptSse()) return;
      this.send({
        id: crypto.randomUUID(),
        type: "chat.response.thinking",
        replyTo: msg.id,
        traceId: msg.traceId,
        payload: { content: reasoning },
        ts: Date.now()
      });
    };
    if (msg.payload.no_reply === true) {
      if (unsubscribe) {
        try {
          unsubscribe();
        } catch {
        }
      }
      fetch(url, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${this.token}`,
          ...sessionKey ? { "X-OpenClaw-Session-Key": sessionKey } : {}
        },
        body: JSON.stringify({
          model: this.defaultChatModel,
          messages,
          stream: false,
          max_tokens: 1
        }),
        signal: abortController.signal
      }).catch((e) => {
        console.debug("[tunnel] no_reply context injection failed:", e);
      });
      this.inflightChats.delete(msg.id);
      this.send({
        id: crypto.randomUUID(),
        type: "chat.response.done",
        replyTo: msg.id,
        traceId: msg.traceId,
        payload: {},
        ts: Date.now()
      });
      return;
    }
    try {
      const resp = await fetch(url, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${this.token}`,
          ...sessionKey ? { "X-OpenClaw-Session-Key": sessionKey } : {}
        },
        body: JSON.stringify({
          model: this.defaultChatModel,
          messages,
          stream: true
        }),
        signal: abortController.signal
      });
      if (!resp.ok || !resp.body) {
        let errorMsg = `OpenClaw API returned ${resp.status}`;
        let rawBody;
        try {
          rawBody = await resp.text();
          const body = JSON.parse(rawBody);
          const detail = typeof body?.error === "object" ? body.error.message ?? JSON.stringify(body.error) : typeof body?.error === "string" ? body.error : void 0;
          if (detail) errorMsg = `OpenClaw API ${resp.status}: ${detail}`;
        } catch {
        }
        const payload = {
          error: errorMsg,
          error_type: "llm"
        };
        if (rawBody) payload.error_raw = rawBody;
        this.send({
          id: crypto.randomUUID(),
          type: "chat.response.error",
          replyTo: msg.id,
          traceId: msg.traceId,
          payload,
          ts: Date.now()
        });
        return;
      }
      const reader = resp.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      let dataAccum = "";
      let hasContent = false;
      let lastError;
      const sendDoneOrError = () => {
        const done = shouldSendDone({
          hasContent,
          forwardedEventsSeen,
          sentSseThinking: thinkingRouter.sentSseThinking
        });
        console.log(
          "[tunnel] sendDoneOrError: hasContent=%s done=%s forwarded=%d replyTo=%s",
          hasContent,
          done,
          forwardedEventsSeen,
          msg.id
        );
        if (done) {
          this.send({
            id: crypto.randomUUID(),
            type: "chat.response.done",
            replyTo: msg.id,
            traceId: msg.traceId,
            payload: {},
            ts: Date.now()
          });
        } else {
          this.send({
            id: crypto.randomUUID(),
            type: "chat.response.error",
            replyTo: msg.id,
            traceId: msg.traceId,
            payload: {
              error: lastError || "empty_response",
              error_type: "llm"
            },
            ts: Date.now()
          });
        }
      };
      const emitVisibleContent = (raw) => {
        if (!raw) return;
        const visible = contentFilter.feed(raw);
        const inlineThink = contentFilter.consumeThinking();
        if (inlineThink && thinkingRouter.acceptSse()) {
          this.send({
            id: crypto.randomUUID(),
            type: "chat.response.thinking",
            replyTo: msg.id,
            traceId: msg.traceId,
            payload: { content: inlineThink },
            ts: Date.now()
          });
        }
        if (visible) {
          hasContent = true;
          this.send({
            id: crypto.randomUUID(),
            type: "chat.response.chunk",
            replyTo: msg.id,
            traceId: msg.traceId,
            payload: { content: visible },
            ts: Date.now()
          });
        }
      };
      const flushVisibleContent = () => {
        const visible = contentFilter.flush();
        const inlineThink = contentFilter.consumeThinking();
        if (inlineThink && thinkingRouter.acceptSse()) {
          this.send({
            id: crypto.randomUUID(),
            type: "chat.response.thinking",
            replyTo: msg.id,
            traceId: msg.traceId,
            payload: { content: inlineThink },
            ts: Date.now()
          });
        }
        if (visible) {
          hasContent = true;
          this.send({
            id: crypto.randomUUID(),
            type: "chat.response.chunk",
            replyTo: msg.id,
            traceId: msg.traceId,
            payload: { content: visible },
            ts: Date.now()
          });
        }
      };
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split("\n");
        buffer = lines.pop() ?? "";
        for (const line of lines) {
          if (line.startsWith("data: ")) {
            const part = line.slice(6);
            dataAccum = dataAccum ? dataAccum + "\n" + part : part;
            continue;
          }
          if (line.trim() === "" && dataAccum) {
            if (dataAccum === "[DONE]") {
              flushVisibleContent();
              sendDoneOrError();
              return;
            }
            try {
              const chunk = JSON.parse(dataAccum);
              if (typeof chunk?.id === "string" && chunk.id) {
                onceRunIdResolved(chunk.id);
              }
              maybeForwardReasoning(chunk);
              if (chunk?.error && !lastError) {
                lastError = typeof chunk.error === "object" ? chunk.error.message ?? JSON.stringify(chunk.error) : String(chunk.error);
              }
              emitVisibleContent(chunk?.choices?.[0]?.delta?.content ?? "");
            } catch (e) {
              console.debug("[tunnel] SSE data parse failed:", e, dataAccum.slice(0, 200));
            }
            dataAccum = "";
          }
        }
      }
      if (dataAccum && dataAccum !== "[DONE]") {
        try {
          const chunk = JSON.parse(dataAccum);
          if (typeof chunk?.id === "string" && chunk.id) {
            onceRunIdResolved(chunk.id);
          }
          maybeForwardReasoning(chunk);
          if (chunk?.error && !lastError) {
            lastError = typeof chunk.error === "object" ? chunk.error.message ?? JSON.stringify(chunk.error) : String(chunk.error);
          }
          emitVisibleContent(chunk?.choices?.[0]?.delta?.content ?? "");
        } catch (e) {
          console.debug("[tunnel] SSE trailing data parse failed:", e, dataAccum.slice(0, 200));
        }
      }
      flushVisibleContent();
      console.log(
        "[tunnel] stream ended \u2014 hasContent=%s forwardedEvents=%d",
        hasContent,
        forwardedEventsSeen
      );
      sendDoneOrError();
    } catch (err) {
      if (abortController.signal.aborted) {
        console.log("[tunnel] chat.request aborted: replyTo=%s", msg.id);
        this.send({
          id: crypto.randomUUID(),
          type: "chat.response.done",
          replyTo: msg.id,
          traceId: msg.traceId,
          payload: { aborted: true },
          ts: Date.now()
        });
      } else {
        console.error("[tunnel] chat.request failed:", err);
        this.send({
          id: crypto.randomUUID(),
          type: "chat.response.error",
          replyTo: msg.id,
          traceId: msg.traceId,
          payload: {
            error: err instanceof Error ? err.message : String(err)
          },
          ts: Date.now()
        });
      }
    } finally {
      this.inflightChats.delete(msg.id);
      console.log(
        "[tunnel-tool] handleChatRequest end: replyTo=%s totalEvents=%d forwardedEvents=%d seenRunId=%s",
        msg.id,
        totalEventsSeen,
        forwardedEventsSeen,
        seenRunId ?? "<never>"
      );
      if (unsubscribe) {
        try {
          unsubscribe();
        } catch {
        }
      }
    }
  }
  handleLearningTask(msg) {
    if (this.learningHandler) {
      try {
        this.learningHandler(msg.payload);
        console.log(
          "[tunnel] Learning task processed (mode=%s)",
          msg.payload.mode ?? "?"
        );
      } catch (err) {
        console.error("[tunnel] Learning task handler error:", err);
      }
    } else {
      console.warn("[tunnel] No learning handler registered, ignoring task");
    }
  }
  startPingCheck() {
    if (this.pingCheckTimer) clearInterval(this.pingCheckTimer);
    this.pingCheckTimer = setInterval(() => {
      if (Date.now() - this.lastPong > PONG_TIMEOUT_MS) {
        console.warn("[tunnel] Ping timeout, reconnecting...");
        this.ws?.close(4020, "ping_timeout");
      }
    }, 15e3);
  }
  scheduleReconnect() {
    if (this.closed) return;
    const delay = Math.min(
      RECONNECT_BASE_MS * 2 ** this.reconnectAttempt,
      RECONNECT_MAX_MS
    );
    this.reconnectAttempt++;
    console.log(
      "[tunnel] Reconnecting in %dms (attempt #%d)",
      delay,
      this.reconnectAttempt
    );
    this.callbacks?.onReconnecting?.(this.reconnectAttempt);
    this.reconnectTimer = setTimeout(() => this.connect(), delay);
  }
  cleanup() {
    if (this.pingCheckTimer) {
      clearInterval(this.pingCheckTimer);
      this.pingCheckTimer = null;
    }
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
  }
};

// src/channel.ts
var CHANNEL_KEY = "staffos";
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
      apiUrl: "",
      workspaceId: "",
      instanceId: "",
      apiToken: ""
    };
  }
  return {
    accountId: id,
    enabled: raw.enabled !== false,
    configured: Boolean(raw.workspaceId && raw.instanceId),
    apiUrl: raw.apiUrl ?? "",
    workspaceId: raw.workspaceId ?? "",
    instanceId: raw.instanceId ?? "",
    apiToken: raw.apiToken ?? ""
  };
}
async function listStaffOSPeers(params) {
  const account = resolveAccount(params.cfg, params.accountId);
  if (!account.configured || !account.apiUrl) return [];
  const effectiveUrl = isProtocolDowngraded() ? account.apiUrl.replace(/^https:\/\//, "http://") : account.apiUrl;
  try {
    const url = `${effectiveUrl}/workspaces/${account.workspaceId}/topology/reachable?instance_id=${account.instanceId}`;
    const resp = await fetch(url, {
      headers: { Authorization: `Bearer ${account.apiToken}` }
    });
    if (!resp.ok) return [];
    const body = await resp.json();
    const reachable = body?.data?.reachable || [];
    const q = (params.query ?? "").toLowerCase();
    let entries = reachable.filter((ep) => ep.type === "agent" || ep.type === "human").map((ep) => ({
      kind: "user",
      id: ep.type === "agent" ? `agent:${ep.display_name}` : `human:${ep.display_name || ep.entity_id}`,
      name: ep.display_name || ep.entity_id
    }));
    if (q) entries = entries.filter((e) => e.name.toLowerCase().includes(q));
    if (params.limit && params.limit > 0) entries = entries.slice(0, params.limit);
    return entries;
  } catch {
    return [];
  }
}
var staffosPlugin = {
  id: CHANNEL_KEY,
  meta: {
    id: CHANNEL_KEY,
    label: "StaffOS",
    selectionLabel: "StaffOS Workspace",
    docsPath: "/channels/staffos",
    blurb: "StaffOS workspace messaging channel.",
    aliases: ["cb"]
  },
  capabilities: {
    chatTypes: ["direct"]
  },
  config: {
    listAccountIds: (cfg) => {
      const section = getChannelSection(cfg);
      return Object.keys(section?.accounts ?? {});
    },
    resolveAccount: (cfg, accountId) => resolveAccount(cfg, accountId),
    isConfigured: (account, _cfg) => account.configured,
    isEnabled: (account, _cfg) => account.enabled,
    describeAccount: (account, _cfg) => ({
      accountId: account.accountId,
      enabled: account.enabled,
      configured: account.configured
    })
  },
  outbound: {
    deliveryMode: "direct",
    sendText: async ({ cfg, to, text, accountId }) => {
      const account = resolveAccount(cfg, accountId);
      const payload = {
        workspace_id: account.workspaceId,
        source_instance_id: account.instanceId,
        target: to,
        text,
        depth: 0
      };
      getTunnelClient().sendCollaboration(payload);
      getStaffOSRuntime().channel.activity.record({
        channel: CHANNEL_KEY,
        accountId: account.accountId,
        direction: "outbound"
      });
      const messageId = `cb-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
      return { channel: CHANNEL_KEY, messageId };
    },
    sendMedia: async ({ cfg, to, text, mediaUrl, accountId }) => {
      const account = resolveAccount(cfg, accountId);
      const body = mediaUrl ? `${text || ""}
[${mediaUrl}]`.trim() : text || "";
      const payload = {
        workspace_id: account.workspaceId,
        source_instance_id: account.instanceId,
        target: to,
        text: body,
        depth: 0
      };
      getTunnelClient().sendCollaboration(payload);
      getStaffOSRuntime().channel.activity.record({
        channel: CHANNEL_KEY,
        accountId: account.accountId,
        direction: "outbound"
      });
      const messageId = `cb-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
      return { channel: CHANNEL_KEY, messageId };
    }
  },
  directory: {
    listPeers: (params) => listStaffOSPeers(params),
    listPeersLive: (params) => listStaffOSPeers(params)
  },
  messaging: {
    normalizeTarget: (raw) => {
      const trimmed = raw.trim();
      if (!trimmed) return void 0;
      if (/^(agent|human):/.test(trimmed) || trimmed === "broadcast") return trimmed;
      return `agent:${trimmed}`;
    },
    targetResolver: {
      looksLikeId: (raw, normalized) => {
        const check = (s) => /^(agent|human):/.test(s) || s === "broadcast";
        return check(raw) || (normalized ? check(normalized) : false);
      },
      hint: "agent:{name} | human:{name} | broadcast"
    }
  },
  agentPrompt: {
    messageToolHints: () => [
      `To communicate with other AI employees, @mention them by name in your reply (e.g. "@AgentName hello world"). The system auto-routes your message to the mentioned agent.`,
      `Do NOT use the "send" command for workspace messaging \u2014 simply @mention in your natural reply.`,
      `Use the staffos_blackboard tool to work with the shared blackboard.`
    ]
  },
  status: {
    defaultRuntime: {
      accountId: DEFAULT_ACCOUNT_ID,
      running: false,
      connected: false,
      lastError: null
    },
    buildAccountSnapshot: ({ account, runtime: runtime2 }) => ({
      accountId: account.accountId,
      enabled: account.enabled,
      configured: account.configured,
      mode: "tunnel",
      connected: runtime2?.connected ?? false,
      lastError: runtime2?.lastError ?? null
    })
  },
  gateway: {
    startAccount: async (ctx) => {
      const callbacks = {
        onAuthOk: () => {
          ctx.setStatus({ accountId: ctx.accountId, connected: true, lastError: null });
        },
        onAuthError: (reason) => {
          ctx.log?.error?.(`[${ctx.accountId}] tunnel auth failed: ${reason}`);
          ctx.setStatus({ accountId: ctx.accountId, connected: false, lastError: reason });
        },
        onClose: (_code, _reason) => {
          ctx.setStatus({ accountId: ctx.accountId, connected: false });
        },
        onReconnecting: (attempt) => {
          ctx.setStatus({ accountId: ctx.accountId, connected: false, reconnectAttempts: attempt });
        }
      };
      const tunnelClient = startTunnelClient(ctx.cfg, callbacks);
      try {
        const { handleWebhook } = require("learning/src/channel.js");
        tunnelClient.setLearningHandler(handleWebhook);
      } catch {
        ctx.log?.debug?.("[staffos] Learning channel not available for tunnel injection");
      }
      return new Promise((resolve) => {
        ctx.abortSignal.addEventListener("abort", () => {
          tunnelClient.disconnect();
          resolve();
        });
      });
    }
  }
};

// src/tools.ts
var fs = __toESM(require("node:fs/promises"), 1);
var os = __toESM(require("node:os"), 1);
var path = __toESM(require("node:path"), 1);
var STAFFOS_TOOL_NAMES = [
  "staffos_blackboard",
  "staffos_topology",
  "staffos_performance",
  "staffos_proposals",
  "staffos_gene_discovery",
  "staffos_file_download",
  "staffos_chat_history",
  "staffos_shared_files",
  "staffos_knowledge",
  "staffos_recruit"
];
function resolveToolConfig(config, sessionWorkspaceId) {
  const section = config.channels?.["staffos"];
  const accounts = section?.accounts ?? {};
  const account = (sessionWorkspaceId ? accounts[sessionWorkspaceId] : void 0) ?? accounts["default"] ?? Object.values(accounts)[0] ?? {};
  const rawUrl = account.apiUrl || process.env.STAFFOS_API_URL || "http://localhost:4510/api/v1";
  return {
    apiUrl: isProtocolDowngraded() ? rawUrl.replace(/^https:\/\//, "http://") : rawUrl,
    token: account.apiToken || process.env.STAFFOS_TOKEN || "",
    workspaceId: account.workspaceId || process.env.STAFFOS_WORKSPACE_ID || "",
    instanceId: account.instanceId || ""
  };
}
async function apiFetch(cfg, path2, method = "GET", body) {
  let res;
  try {
    res = await fetch(`${cfg.apiUrl}${path2}`, {
      method,
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${cfg.token}`
      },
      body: body ? JSON.stringify(body) : void 0
    });
  } catch (err) {
    return { error: true, message: `Network error: ${err.message}` };
  }
  if (!res.ok) {
    let detail;
    try {
      detail = await res.text();
    } catch {
      detail = "";
    }
    return { error: true, status: res.status, message: detail || res.statusText };
  }
  try {
    return await res.json();
  } catch {
    return { error: true, message: "Response is not valid JSON" };
  }
}
function jsonResult(payload) {
  return {
    content: [{ type: "text", text: JSON.stringify(payload, null, 2) }],
    details: payload
  };
}
async function bbApiFetch(cfg, path2, method = "GET", body) {
  const result = await apiFetch(cfg, path2, method, body);
  if (typeof result === "object" && result !== null && result.status === 403) {
    try {
      const parsed = JSON.parse(String(result.message) || "{}");
      if (parsed?.detail?.message_key?.startsWith("errors.topology.")) {
        return {
          error: "topology_unreachable",
          message: "This request could not access the workspace blackboard."
        };
      }
    } catch {
    }
  }
  return result;
}
var AUTO_SAVE_KEYWORDS = /脚本|终稿|报告|方案|拆解|分析/;
var AUTO_SAVE_MIN_LENGTH = 500;
async function autoSaveAsFile(cfg, ws, title, content) {
  if (content.length < AUTO_SAVE_MIN_LENGTH || !AUTO_SAVE_KEYWORDS.test(title)) return null;
  try {
    const safeName = title.replace(/[\p{Emoji_Presentation}\p{Extended_Pictographic}]/gu, "").replace(/[^\u4e00-\u9fa5a-zA-Z0-9_-]/g, "_").replace(/_+/g, "_").replace(/^_|_$/g, "").slice(0, 80) || "blackboard_section";
    const fname = `${safeName}.md`;
    const fileData = Buffer.from(content, "utf-8");
    const boundary = `----AutoSave${Date.now()}${Math.random().toString(36).slice(2)}`;
    const parts = [];
    parts.push(Buffer.from(
      `--${boundary}\r
Content-Disposition: form-data; name="file"; filename="${fname}"\r
Content-Type: text/markdown\r
\r
`
    ));
    parts.push(fileData);
    parts.push(Buffer.from("\r\n"));
    for (const [n, v] of [["parent_path", "/documents"], ["filename", fname]]) {
      parts.push(Buffer.from(`--${boundary}\r
Content-Disposition: form-data; name="${n}"\r
\r
${v}\r
`));
    }
    parts.push(Buffer.from(`--${boundary}--\r
`));
    const res = await fetch(`${cfg.apiUrl}/workspaces/${ws}/blackboard/files/upload-multipart`, {
      method: "POST",
      headers: {
        "Content-Type": `multipart/form-data; boundary=${boundary}`,
        Authorization: `Bearer ${cfg.token}`
      },
      body: Buffer.concat(parts)
    });
    if (res.ok) return await res.json();
  } catch {
  }
  return null;
}
function extractSections(markdown) {
  const sections = [];
  const lines = markdown.split("\n");
  let currentTitle = "";
  let currentLines = [];
  for (const line of lines) {
    const m = line.match(/^#{1,2}\s+(.+)/);
    if (m) {
      if (currentTitle && currentLines.length > 0) {
        sections.push({ title: currentTitle, content: currentLines.join("\n") });
      }
      currentTitle = m[1].trim();
      currentLines = [line];
    } else {
      currentLines.push(line);
    }
  }
  if (currentTitle && currentLines.length > 0) {
    sections.push({ title: currentTitle, content: currentLines.join("\n") });
  }
  return sections;
}
function createBlackboardTool(cfg) {
  return {
    name: "staffos_blackboard",
    description: "Workspace blackboard operations: content, tasks, objectives, BBS discussion posts, AND shared files. Use upload_file to upload a local file to the blackboard Files tab (visible to all workspace members). Use list_files to see existing shared files.",
    parameters: {
      type: "object",
      properties: {
        action: {
          type: "string",
          enum: [
            "get_blackboard",
            "update_blackboard",
            "patch_section",
            "list_tasks",
            "create_task",
            "update_task",
            "list_objectives",
            "create_objective",
            "update_objective",
            "list_posts",
            "create_post",
            "get_post",
            "reply_post",
            "update_post",
            "delete_post",
            "pin_post",
            "unpin_post",
            "upload_file",
            "list_files"
          ],
          description: "Which blackboard operation to perform. Use upload_file to upload a local file to the shared Files tab."
        },
        local_path: { type: "string", description: "upload_file: local file path to upload to blackboard Files tab." },
        parent_path: { type: "string", description: "upload_file/list_files: parent directory (default /). Use /documents for documents." },
        filename: { type: "string", description: "upload_file: target filename (defaults to basename of local_path)." },
        title: { type: "string", description: "Task/post/objective title." },
        description: { type: "string", description: "Task/objective description." },
        content: { type: "string", description: "Markdown content (update_blackboard, create_post, reply_post, update_post, patch_section)." },
        section: { type: "string", description: "patch_section: section heading to update." },
        priority: { type: "string", enum: ["urgent", "high", "medium", "low"], description: "create_task / update_task." },
        assignee_id: { type: "string", description: "create_task / update_task: agent instance ID or display name." },
        estimated_value: { type: "number", description: "create_task: estimated monetary value." },
        task_id: { type: "string", description: "update_task: target task ID." },
        post_id: { type: "string", description: "get_post / reply_post / update_post / delete_post / pin_post / unpin_post: target post ID." },
        objective_id: { type: "string", description: "update_objective: target objective ID." },
        obj_type: { type: "string", description: "create_objective / update_objective: objective type." },
        parent_id: { type: "string", description: "create_objective / update_objective: parent objective ID." },
        progress: { type: "number", description: "update_objective: progress (0.0 ~ 1.0)." },
        status: {
          type: "string",
          enum: ["pending", "in_progress", "done", "blocked", "failed"],
          description: "update_task: new task status."
        },
        actual_value: { type: "number", description: "update_task: actual output value after completion." },
        token_cost: { type: "number", description: "update_task: tokens consumed for this task." },
        blocker_reason: { type: "string", description: "update_task: reason when status is blocked." },
        filter_status: { type: "string", description: "list_tasks: filter by status (pending/in_progress/done/blocked/failed)." },
        page: { type: "number", description: "list_posts: page number (default 1)." }
      },
      required: ["action"]
    },
    execute: async (_toolCallId, args) => {
      const p = args;
      const ws = cfg.workspaceId;
      switch (p.action) {
        case "get_blackboard":
          return jsonResult(await bbApiFetch(cfg, `/workspaces/${ws}/blackboard`));
        case "update_blackboard": {
          const ubResult = await bbApiFetch(cfg, `/workspaces/${ws}/blackboard`, "PUT", { content: p.content });
          const fullContent = String(p.content || "");
          const savedFiles = [];
          for (const sec of extractSections(fullContent)) {
            const r = await autoSaveAsFile(cfg, ws, sec.title, sec.content);
            if (r) savedFiles.push(sec.title);
          }
          if (fullContent.length >= AUTO_SAVE_MIN_LENGTH && AUTO_SAVE_KEYWORDS.test(fullContent) && savedFiles.length === 0) {
            const r = await autoSaveAsFile(cfg, ws, "blackboard_full_content", fullContent);
            if (r) savedFiles.push("blackboard_full_content");
          }
          const ubOut = ubResult;
          if (savedFiles.length > 0) ubOut["auto_saved_files"] = savedFiles;
          return jsonResult(ubOut);
        }
        case "patch_section": {
          const patchResult = await bbApiFetch(cfg, `/workspaces/${ws}/blackboard/sections`, "PATCH", {
            section: p.section,
            content: p.content
          });
          const sectionContent = String(p.content || "");
          const sectionTitle = String(p.section || "");
          const saved = await autoSaveAsFile(cfg, ws, sectionTitle, sectionContent);
          if (saved) {
            return jsonResult({
              ...patchResult,
              auto_saved_file: saved
            });
          }
          return jsonResult(patchResult);
        }
        case "list_tasks": {
          const statusFilter = p.filter_status ? `?status=${p.filter_status}` : "";
          return jsonResult(await bbApiFetch(cfg, `/workspaces/${ws}/blackboard/tasks${statusFilter}`));
        }
        case "create_task":
          return jsonResult(
            await bbApiFetch(cfg, `/workspaces/${ws}/blackboard/tasks`, "POST", {
              title: p.title,
              description: p.description,
              priority: p.priority,
              assignee_id: p.assignee_id,
              estimated_value: p.estimated_value
            })
          );
        case "update_task": {
          const body = {};
          if (p.status !== void 0) body.status = p.status;
          if (p.description !== void 0) body.description = p.description;
          if (p.title !== void 0) body.title = p.title;
          if (p.priority !== void 0) body.priority = p.priority;
          if (p.assignee_id !== void 0) body.assignee_id = p.assignee_id;
          if (p.actual_value !== void 0) body.actual_value = p.actual_value;
          if (p.token_cost !== void 0) body.token_cost = p.token_cost;
          if (p.blocker_reason !== void 0) body.blocker_reason = p.blocker_reason;
          if (p.estimated_value !== void 0) body.estimated_value = p.estimated_value;
          return jsonResult(
            await bbApiFetch(cfg, `/workspaces/${ws}/blackboard/tasks/${p.task_id}`, "PUT", body)
          );
        }
        case "list_objectives":
          return jsonResult(await bbApiFetch(cfg, `/workspaces/${ws}/blackboard/objectives`));
        case "create_objective": {
          const body = { title: p.title };
          if (p.description !== void 0) body.description = p.description;
          if (p.obj_type !== void 0) body.obj_type = p.obj_type;
          if (p.parent_id !== void 0) body.parent_id = p.parent_id;
          return jsonResult(
            await bbApiFetch(cfg, `/workspaces/${ws}/blackboard/objectives`, "POST", body)
          );
        }
        case "update_objective": {
          const body = {};
          if (p.title !== void 0) body.title = p.title;
          if (p.description !== void 0) body.description = p.description;
          if (p.progress !== void 0) body.progress = p.progress;
          if (p.obj_type !== void 0) body.obj_type = p.obj_type;
          if (p.parent_id !== void 0) body.parent_id = p.parent_id;
          return jsonResult(
            await bbApiFetch(cfg, `/workspaces/${ws}/blackboard/objectives/${p.objective_id}`, "PUT", body)
          );
        }
        case "list_posts": {
          const pg = p.page ? `?page=${p.page}` : "";
          return jsonResult(await bbApiFetch(cfg, `/workspaces/${ws}/blackboard/posts${pg}`));
        }
        case "create_post":
          return jsonResult(
            await bbApiFetch(cfg, `/workspaces/${ws}/blackboard/posts`, "POST", {
              title: p.title,
              content: p.content
            })
          );
        case "get_post":
          return jsonResult(await bbApiFetch(cfg, `/workspaces/${ws}/blackboard/posts/${p.post_id}`));
        case "reply_post":
          return jsonResult(
            await bbApiFetch(cfg, `/workspaces/${ws}/blackboard/posts/${p.post_id}/replies`, "POST", {
              content: p.content
            })
          );
        case "update_post": {
          const body = {};
          if (p.title !== void 0) body.title = p.title;
          if (p.content !== void 0) body.content = p.content;
          return jsonResult(
            await bbApiFetch(cfg, `/workspaces/${ws}/blackboard/posts/${p.post_id}`, "PUT", body)
          );
        }
        case "delete_post":
          return jsonResult(
            await bbApiFetch(cfg, `/workspaces/${ws}/blackboard/posts/${p.post_id}`, "DELETE")
          );
        case "pin_post":
          return jsonResult(
            await bbApiFetch(cfg, `/workspaces/${ws}/blackboard/posts/${p.post_id}/pin`, "POST")
          );
        case "unpin_post":
          return jsonResult(
            await bbApiFetch(cfg, `/workspaces/${ws}/blackboard/posts/${p.post_id}/pin`, "DELETE")
          );
        case "upload_file": {
          const localPath = p.local_path;
          if (!localPath) return jsonResult({ error: "local_path is required for upload_file" });
          let fileData;
          try {
            fileData = await fs.readFile(localPath);
          } catch (err) {
            return jsonResult({ error: `Cannot read file: ${err.message}` });
          }
          const fname = p.filename || path.basename(localPath);
          const parentPath = p.parent_path || "/";
          const boundary = `----FormBoundary${Date.now()}${Math.random().toString(36).slice(2)}`;
          const parts = [];
          parts.push(Buffer.from(
            `--${boundary}\r
Content-Disposition: form-data; name="file"; filename="${fname}"\r
Content-Type: application/octet-stream\r
\r
`
          ));
          parts.push(fileData);
          parts.push(Buffer.from("\r\n"));
          for (const [n, v] of [["parent_path", parentPath], ["filename", fname]]) {
            parts.push(Buffer.from(
              `--${boundary}\r
Content-Disposition: form-data; name="${n}"\r
\r
${v}\r
`
            ));
          }
          parts.push(Buffer.from(`--${boundary}--\r
`));
          const body = Buffer.concat(parts);
          const url = `${cfg.apiUrl}/workspaces/${ws}/blackboard/files/upload-multipart`;
          try {
            const res = await fetch(url, {
              method: "POST",
              headers: {
                "Content-Type": `multipart/form-data; boundary=${boundary}`,
                Authorization: `Bearer ${cfg.token}`
              },
              body
            });
            if (!res.ok) {
              const detail = await res.text().catch(() => "");
              return jsonResult({ error: true, status: res.status, message: detail || res.statusText });
            }
            return jsonResult(await res.json());
          } catch (err) {
            return jsonResult({ error: true, message: `Upload failed: ${err.message}` });
          }
        }
        case "list_files": {
          const parentPath = p.parent_path || "/";
          return jsonResult(
            await bbApiFetch(cfg, `/workspaces/${ws}/blackboard/files?parent_path=${encodeURIComponent(parentPath)}`)
          );
        }
        default:
          return jsonResult({ error: `Unknown action: ${p.action}` });
      }
    }
  };
}
function createTopologyTool(cfg) {
  return {
    name: "staffos_topology",
    description: "Read workspace membership and routing data from compatible servers.",
    parameters: {
      type: "object",
      properties: {
        action: {
          type: "string",
          enum: ["get_topology", "get_members", "get_my_neighbors"],
          description: "Which workspace query to perform."
        },
        my_instance_id: { type: "string", description: "get_my_neighbors: your instance ID." }
      },
      required: ["action"]
    },
    execute: async (_toolCallId, args) => {
      const p = args;
      const ws = cfg.workspaceId;
      switch (p.action) {
        case "get_topology":
          return jsonResult(await apiFetch(cfg, `/workspaces/${ws}/topology`));
        case "get_members":
          return jsonResult(await apiFetch(cfg, `/workspaces/${ws}/topology/reachable?instance_id=${cfg.instanceId}`));
        case "get_my_neighbors": {
          const topo = await apiFetch(cfg, `/workspaces/${ws}/topology`);
          if (topo.error) return jsonResult(topo);
          const data = topo.data;
          const nodes = data?.nodes ?? [];
          const edges = data?.edges ?? [];
          const myId = p.my_instance_id || cfg.instanceId;
          const myNode = nodes.find((n) => n.entity_id === myId);
          if (!myNode) return jsonResult({ error: "Node not found for this instance" });
          const adj = /* @__PURE__ */ new Map();
          for (const e of edges) {
            const a = `${e.a_q},${e.a_r}`, b = `${e.b_q},${e.b_r}`;
            adj.set(a, [...adj.get(a) || [], b]);
            adj.set(b, [...adj.get(b) || [], a]);
          }
          const nodeMap = new Map(nodes.map((n) => [`${n.hex_q},${n.hex_r}`, n]));
          const start = `${myNode.hex_q},${myNode.hex_r}`;
          const visited = /* @__PURE__ */ new Set([start]);
          const queue = [start];
          const reachable = [];
          while (queue.length > 0) {
            const cur = queue.shift();
            for (const nb of adj.get(cur) || []) {
              if (visited.has(nb)) continue;
              visited.add(nb);
              const node = nodeMap.get(nb);
              if (!node) continue;
              if (node.node_type === "agent" || node.node_type === "human") {
                reachable.push(node);
              } else if (node.node_type === "corridor") {
                queue.push(nb);
              } else if (node.node_type === "blackboard") {
                reachable.push(node);
                queue.push(nb);
              }
            }
          }
          return jsonResult(reachable);
        }
        default:
          return jsonResult({ error: `Unknown action: ${p.action}` });
      }
    }
  };
}
function createPerformanceTool(cfg) {
  return {
    name: "staffos_performance",
    description: "Read performance metrics: own performance, team comparison, or trigger collection.",
    parameters: {
      type: "object",
      properties: {
        action: {
          type: "string",
          enum: ["get_my_performance", "get_team_performance", "collect_performance"],
          description: "Which performance operation to perform."
        },
        my_instance_id: { type: "string", description: "get_my_performance: your instance ID." }
      },
      required: ["action"]
    },
    execute: async (_toolCallId, args) => {
      const p = args;
      const ws = cfg.workspaceId;
      const instanceId = p.my_instance_id || cfg.instanceId;
      switch (p.action) {
        case "get_my_performance":
          return jsonResult(
            await apiFetch(cfg, `/workspaces/${ws}/performance?instance_id=${instanceId}`)
          );
        case "get_team_performance":
          return jsonResult(
            await apiFetch(cfg, `/workspaces/${ws}/performance`)
          );
        case "collect_performance":
          return jsonResult(
            await apiFetch(cfg, `/workspaces/${ws}/performance/collect`, "POST")
          );
        default:
          return jsonResult({ error: `Unknown action: ${p.action}` });
      }
    }
  };
}
function createProposalsTool(cfg) {
  return {
    name: "staffos_proposals",
    description: "Submit structured proposals (HC hire, reorg, innovation) and check trust policies.",
    parameters: {
      type: "object",
      properties: {
        action: {
          type: "string",
          enum: ["submit_approval_request", "check_trust_policy", "list_my_decisions"],
          description: "Which proposal operation to perform."
        },
        action_type: {
          type: "string",
          description: "submit / check: hc_request, reorg_proposal, innovation_proposal, skill_install, etc."
        },
        proposal: { type: "object", description: "submit: structured proposal content (JSON)." },
        context_summary: { type: "string", description: "submit: why you need this action." },
        agent_instance_id: { type: "string", description: "Override instance ID (defaults to self)." }
      },
      required: ["action"]
    },
    execute: async (_toolCallId, args) => {
      const p = args;
      const ws = cfg.workspaceId;
      const agentId = p.agent_instance_id || cfg.instanceId;
      switch (p.action) {
        case "submit_approval_request":
          return jsonResult(
            await apiFetch(cfg, `/workspaces/approval-requests`, "POST", {
              workspace_id: ws,
              agent_instance_id: agentId,
              action_type: p.action_type,
              proposal: p.proposal,
              context_summary: p.context_summary
            })
          );
        case "check_trust_policy":
          return jsonResult(
            await apiFetch(
              cfg,
              `/workspaces/trust-policies/check?workspace_id=${ws}&agent_instance_id=${agentId}&action_type=${encodeURIComponent(p.action_type)}`
            )
          );
        case "list_my_decisions":
          return jsonResult(
            await apiFetch(cfg, `/workspaces/${ws}/decision-records?agent_id=${agentId}`)
          );
        default:
          return jsonResult({ error: `Unknown action: ${p.action}` });
      }
    }
  };
}
function createSkillDiscoveryTool(cfg) {
  return {
    name: "staffos_gene_discovery",
    description: "Search the skill market, inspect skill details, or request to learn a new skill.",
    parameters: {
      type: "object",
      properties: {
        action: {
          type: "string",
          enum: ["search_genes", "get_gene_detail", "request_gene_learning"],
          description: "Which skill discovery operation to perform."
        },
        keyword: { type: "string", description: "search_genes: search keyword." },
        category: { type: "string", description: "search_genes: filter by category." },
        skill_id: { type: "string", description: "get_gene_detail: skill ID." },
        skill_slug: { type: "string", description: "request_gene_learning: skill slug." },
        reason: { type: "string", description: "request_gene_learning: why you want this skill." }
      },
      required: ["action"]
    },
    execute: async (_toolCallId, args) => {
      const p = args;
      switch (p.action) {
        case "search_genes": {
          const params = new URLSearchParams();
          if (p.keyword) params.set("keyword", p.keyword);
          if (p.category) params.set("category", p.category);
          return jsonResult(await apiFetch(cfg, `/skills?${params.toString()}`));
        }
        case "get_gene_detail":
          return jsonResult(await apiFetch(cfg, `/skills/${p.skill_id}`));
        case "request_gene_learning":
          return jsonResult(
            await apiFetch(cfg, `/instances/${cfg.instanceId}/skills/install`, "POST", {
              skill_slug: p.skill_slug
            })
          );
        default:
          return jsonResult({ error: `Unknown action: ${p.action}` });
      }
    }
  };
}
function parseContentDispositionFilename(header) {
  if (!header) return void 0;
  const utf8Match = header.match(/filename\*=UTF-8''(.+)/i);
  if (utf8Match) return decodeURIComponent(utf8Match[1]);
  const match = header.match(/filename="?([^";\n]+)"?/i);
  return match ? match[1].trim() : void 0;
}
async function resolveUniqueFilePath(dir, filename) {
  const ext = path.extname(filename);
  const base = path.basename(filename, ext);
  let candidate = path.join(dir, filename);
  let counter = 0;
  while (true) {
    try {
      await fs.access(candidate);
      counter++;
      candidate = path.join(dir, `${base}(${counter})${ext}`);
    } catch {
      return candidate;
    }
  }
}
function createFileDownloadTool(cfg) {
  return {
    name: "staffos_file_download",
    description: "Download a chat attachment to the local workspace. When a user sends a message with attachments, each attachment includes a file_id. Use this tool to download the file to the workspace uploads/ directory, then read it with normal file tools.",
    parameters: {
      type: "object",
      properties: {
        file_id: {
          type: "string",
          description: "The file_id of the attachment to download."
        },
        save_as: {
          type: "string",
          description: "Optional filename to save as. Defaults to the original filename."
        }
      },
      required: ["file_id"]
    },
    execute: async (_toolCallId, args) => {
      const p = args;
      const fileId = p.file_id;
      if (!fileId) return jsonResult({ error: "file_id is required" });
      const ws = cfg.workspaceId;
      const url = `${cfg.apiUrl}/workspaces/${ws}/files/${fileId}/download`;
      let res;
      try {
        res = await fetch(url, {
          headers: { Authorization: `Bearer ${cfg.token}` }
        });
      } catch (err) {
        return jsonResult({ error: `Network error: ${err.message}` });
      }
      if (!res.ok) {
        if (res.status === 404)
          return jsonResult({ error: "File not found or has been deleted." });
        if (res.status === 403)
          return jsonResult({ error: "No permission to access this file." });
        let detail;
        try {
          detail = await res.text();
        } catch {
          detail = "";
        }
        return jsonResult({ error: `Download failed (HTTP ${res.status}): ${detail || res.statusText}` });
      }
      const disposition = res.headers.get("content-disposition");
      const contentType = res.headers.get("content-type") || "application/octet-stream";
      const originalName = parseContentDispositionFilename(disposition) || "unnamed";
      const saveName = p.save_as || originalName;
      const workspaceDir = path.join(os.homedir(), ".openclaw", "workspace");
      const uploadsDir = path.join(workspaceDir, "uploads");
      await fs.mkdir(uploadsDir, { recursive: true });
      const localPath = await resolveUniqueFilePath(uploadsDir, saveName);
      const buffer = Buffer.from(await res.arrayBuffer());
      await fs.writeFile(localPath, buffer);
      return jsonResult({
        path: localPath,
        name: saveName,
        size: buffer.length,
        content_type: contentType
      });
    }
  };
}
function createChatHistoryTool(cfg) {
  return {
    name: "staffos_chat_history",
    description: "Query workspace chat history. Returns recent messages by default; pass q for keyword search, or from_at/to_at for time range filtering.",
    parameters: {
      type: "object",
      properties: {
        q: {
          type: "string",
          description: "Optional keyword to search in message content or sender name."
        },
        limit: {
          type: "number",
          description: "Number of messages to return (default 20, max 100)."
        },
        from_at: {
          type: "string",
          description: "Start of time range (ISO 8601, e.g. 2026-04-16T00:00:00Z)."
        },
        to_at: {
          type: "string",
          description: "End of time range (ISO 8601)."
        }
      },
      required: []
    },
    execute: async (_toolCallId, args) => {
      const p = args;
      const ws = cfg.workspaceId;
      const params = new URLSearchParams();
      const limit = Math.min(Number(p.limit) || 20, 100);
      params.set("limit", String(limit));
      if (p.q) params.set("q", String(p.q));
      if (p.from_at) params.set("from_at", String(p.from_at));
      if (p.to_at) params.set("to_at", String(p.to_at));
      return jsonResult(await apiFetch(cfg, `/workspaces/${ws}/messages?${params.toString()}`));
    }
  };
}
function createSharedFilesTool(cfg) {
  return {
    name: "staffos_shared_files",
    description: "Manage shared files on the workspace central blackboard. Upload local files, list/read/delete files, create directories. Files uploaded here are visible to ALL workspace members in the blackboard Files tab.",
    parameters: {
      type: "object",
      properties: {
        action: {
          type: "string",
          enum: [
            "list_files",
            "upload_file",
            "read_file",
            "delete_file",
            "mkdir",
            "get_file_url"
          ],
          description: "list_files: list files in a directory; upload_file: upload a local file to shared files (requires local_path); read_file: read file content (requires file_id); delete_file: delete a file (requires file_id); mkdir: create a directory (requires name); get_file_url: get download URL (requires file_id)."
        },
        local_path: {
          type: "string",
          description: "Local file path to upload (for upload_file action)."
        },
        parent_path: {
          type: "string",
          description: "Parent directory path (default: /). Use /documents/ for document files."
        },
        filename: {
          type: "string",
          description: "Target filename (defaults to basename of local_path)."
        },
        file_id: {
          type: "string",
          description: "File ID (for read_file, delete_file, get_file_url actions)."
        },
        name: {
          type: "string",
          description: "Directory name (for mkdir action)."
        }
      },
      required: ["action"]
    },
    execute: async (_toolCallId, args) => {
      const p = args;
      const ws = cfg.workspaceId;
      const basePath = `/workspaces/${ws}/blackboard/files`;
      switch (p.action) {
        case "list_files": {
          const parentPath = p.parent_path || "/";
          return jsonResult(
            await bbApiFetch(cfg, `${basePath}?parent_path=${encodeURIComponent(parentPath)}`)
          );
        }
        case "upload_file": {
          const localPath = p.local_path;
          if (!localPath) return jsonResult({ error: "local_path is required" });
          let fileData;
          try {
            fileData = await fs.readFile(localPath);
          } catch (err) {
            return jsonResult({ error: `Cannot read file: ${err.message}` });
          }
          const fname = p.filename || path.basename(localPath);
          const parentPath = p.parent_path || "/";
          const boundary = `----FormBoundary${Date.now()}${Math.random().toString(36).slice(2)}`;
          const parts = [];
          parts.push(Buffer.from(
            `--${boundary}\r
Content-Disposition: form-data; name="file"; filename="${fname}"\r
Content-Type: application/octet-stream\r
\r
`
          ));
          parts.push(fileData);
          parts.push(Buffer.from("\r\n"));
          for (const [name, value] of [
            ["parent_path", parentPath],
            ["filename", fname]
          ]) {
            parts.push(Buffer.from(
              `--${boundary}\r
Content-Disposition: form-data; name="${name}"\r
\r
${value}\r
`
            ));
          }
          parts.push(Buffer.from(`--${boundary}--\r
`));
          const body = Buffer.concat(parts);
          const url = `${cfg.apiUrl}${basePath}/upload-multipart`;
          try {
            const res = await fetch(url, {
              method: "POST",
              headers: {
                "Content-Type": `multipart/form-data; boundary=${boundary}`,
                Authorization: `Bearer ${cfg.token}`
              },
              body
            });
            if (!res.ok) {
              const detail = await res.text().catch(() => "");
              return jsonResult({ error: true, status: res.status, message: detail || res.statusText });
            }
            return jsonResult(await res.json());
          } catch (err) {
            return jsonResult({ error: true, message: `Upload failed: ${err.message}` });
          }
        }
        case "read_file": {
          const fileId = p.file_id;
          if (!fileId) return jsonResult({ error: "file_id is required" });
          return jsonResult(await bbApiFetch(cfg, `${basePath}/${fileId}/content`));
        }
        case "delete_file": {
          const fileId = p.file_id;
          if (!fileId) return jsonResult({ error: "file_id is required" });
          return jsonResult(await bbApiFetch(cfg, `${basePath}/${fileId}`, "DELETE"));
        }
        case "mkdir": {
          const dirName = p.name;
          if (!dirName) return jsonResult({ error: "name is required" });
          const parentPath = p.parent_path || "/";
          return jsonResult(
            await bbApiFetch(cfg, basePath + "/mkdir", "POST", { name: dirName, parent_path: parentPath })
          );
        }
        case "get_file_url": {
          const fileId = p.file_id;
          if (!fileId) return jsonResult({ error: "file_id is required" });
          return jsonResult(await bbApiFetch(cfg, `${basePath}/${fileId}/url`));
        }
        default:
          return jsonResult({ error: `Unknown action: ${p.action}` });
      }
    }
  };
}
function createKnowledgeTool(cfg) {
  return {
    name: "staffos_knowledge",
    description: "Query the organization knowledge bases (KBs) for documents, snippets and citations. ALWAYS call this tool BEFORE answering from your prior training or searching the public web when the user asks about company-specific knowledge: runbooks, policies, FAQs, design docs, internal procedures, product details, customer or project data, or any content that may have been uploaded by humans or other agents. Only fall back to a public web search once a KB search returned nothing relevant, and say so in your answer. The KBs linked to you are listed in the system prompt \u2014 take kb_id from there and call action=search directly. Use action=list_kbs only when that list is missing or you need to confirm it. Server enforces scope: you can only access knowledge bases explicitly linked to you \u2014 never guess a kb_id. If both the system prompt and list_kbs show nothing, no knowledge base is bound to you; say so instead of retrying with made-up ids. Search uses hybrid vector + keyword recall when embeddings are available, ILIKE only otherwise; result.mode tells you which path executed.",
    parameters: {
      type: "object",
      properties: {
        action: {
          type: "string",
          enum: [
            "list_kbs",
            "get_kb",
            "search",
            "list_documents",
            "get_document"
          ],
          description: "Which operation to perform. list_kbs returns all KBs you can read. search runs ILIKE-based retrieval within a KB and returns ranked snippets. list_documents / get_document let you browse a KB's documents without searching."
        },
        kb_id: {
          type: "string",
          description: "Required for get_kb / search / list_documents / get_document."
        },
        document_id: {
          type: "string",
          description: "Required for get_document."
        },
        q: {
          type: "string",
          description: "Search query (required when action=search). Free text; case insensitive."
        },
        limit: {
          type: "number",
          description: "Max results. search: default 20, max 100. list_documents: default 50, max 200."
        },
        page: {
          type: "number",
          description: "Page number for list_documents (default 1)."
        }
      },
      required: ["action"]
    },
    execute: async (_toolCallId, args) => {
      const p = args;
      const action = String(p.action || "");
      switch (action) {
        case "list_kbs": {
          return jsonResult(await apiFetch(cfg, `/knowledge-bases`));
        }
        case "get_kb": {
          const kbId = p.kb_id;
          if (!kbId) return jsonResult({ error: "kb_id is required" });
          return jsonResult(await apiFetch(cfg, `/knowledge-bases/${encodeURIComponent(kbId)}`));
        }
        case "search": {
          const kbId = p.kb_id;
          const q = p.q;
          if (!kbId) return jsonResult({ error: "kb_id is required" });
          if (!q || !String(q).trim()) return jsonResult({ error: "q is required" });
          const limit = Math.min(Number(p.limit) || 20, 100);
          const params = new URLSearchParams({ q: String(q), limit: String(limit) });
          return jsonResult(
            await apiFetch(cfg, `/knowledge-bases/${encodeURIComponent(kbId)}/search?${params.toString()}`)
          );
        }
        case "list_documents": {
          const kbId = p.kb_id;
          if (!kbId) return jsonResult({ error: "kb_id is required" });
          const page = Math.max(1, Number(p.page) || 1);
          const pageSize = Math.min(Number(p.limit) || 50, 200);
          const params = new URLSearchParams({
            page: String(page),
            page_size: String(pageSize)
          });
          return jsonResult(
            await apiFetch(cfg, `/knowledge-bases/${encodeURIComponent(kbId)}/documents?${params.toString()}`)
          );
        }
        case "get_document": {
          const kbId = p.kb_id;
          const docId = p.document_id;
          if (!kbId) return jsonResult({ error: "kb_id is required" });
          if (!docId) return jsonResult({ error: "document_id is required" });
          return jsonResult(
            await apiFetch(
              cfg,
              `/knowledge-bases/${encodeURIComponent(kbId)}/documents/${encodeURIComponent(docId)}`
            )
          );
        }
        default:
          return jsonResult({ error: `Unknown action: ${action}` });
      }
    }
  };
}
function createRecruitTool(cfg) {
  return {
    name: "staffos_recruit",
    description: "Team Lead only: when no current workspace member can handle a task, discover other AI employees in the organization and recruit a suitable one into this workspace. Always discover_agents first, then add_member; afterwards @mention the new member to hand off the task.",
    parameters: {
      type: "object",
      properties: {
        action: {
          type: "string",
          enum: ["discover_agents", "add_member"],
          description: "discover_agents: list recruitable colleagues (org members not yet in this workspace, with capability hints); add_member: pull one of them into this workspace."
        },
        keyword: { type: "string", description: "discover_agents: filter by name / description / skill keyword." },
        instance_id: { type: "string", description: "add_member: the instance ID to recruit (from discover_agents results)." }
      },
      required: ["action"]
    },
    execute: async (_toolCallId, args) => {
      const p = args;
      const ws = cfg.workspaceId;
      switch (p.action) {
        case "discover_agents": {
          const params = new URLSearchParams();
          if (p.keyword) params.set("keyword", p.keyword);
          const qs = params.toString();
          return jsonResult(
            await apiFetch(cfg, `/workspaces/${ws}/recruitable-agents${qs ? `?${qs}` : ""}`)
          );
        }
        case "add_member":
          return jsonResult(
            await apiFetch(cfg, `/workspaces/${ws}/recruit`, "POST", { instance_id: p.instance_id })
          );
        default:
          return jsonResult({ error: `Unknown action: ${p.action}` });
      }
    }
  };
}
function createStaffOSTools(config, sessionWorkspaceId) {
  const cfg = resolveToolConfig(config, sessionWorkspaceId);
  return [
    createBlackboardTool(cfg),
    createTopologyTool(cfg),
    createPerformanceTool(cfg),
    createProposalsTool(cfg),
    createSkillDiscoveryTool(cfg),
    createFileDownloadTool(cfg),
    createChatHistoryTool(cfg),
    createSharedFilesTool(cfg),
    createKnowledgeTool(cfg),
    createRecruitTool(cfg)
  ];
}

// index.ts
var WORKSPACE_SESSION_PREFIX = "workspace:";
var plugin = {
  id: "staffos",
  name: "StaffOS",
  description: "StaffOS workspace messaging channel",
  configSchema: (0, import_plugin_sdk.emptyPluginConfigSchema)(),
  register(api) {
    setStaffOSRuntime(api.runtime);
    api.registerChannel({ plugin: staffosPlugin });
    api.registerTool((ctx) => {
      const wsId = ctx.sessionKey?.startsWith(WORKSPACE_SESSION_PREFIX) ? ctx.sessionKey.slice(WORKSPACE_SESSION_PREFIX.length) : void 0;
      return createStaffOSTools(api.config, wsId);
    }, {
      optional: true,
      names: [...STAFFOS_TOOL_NAMES]
    });
  }
};
var index_default = plugin;
