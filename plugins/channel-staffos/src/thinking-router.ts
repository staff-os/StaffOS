/**
 * 思考流式转发的纯逻辑单元 —— 从 tunnel-client.ts 抽出以便单测，
 * 不依赖 WebSocket / OpenClaw 运行时，可独立验证。
 */

/**
 * 从 chat-completions SSE chunk 提取模型推理增量。
 * 兼容两种 OpenAI 兼容字段：`reasoning_content`（DeepSeek / 多数国产推理模型）、
 * `reasoning`（部分网关）。对齐 hermes-staffos-bridge 的 `_extract_reasoning`，
 * 避免推理模型的思考在 SSE 里被静默丢弃（只取 delta.content 时）。
 */
export function extractReasoning(chunk: unknown): string {
  const delta = (chunk as { choices?: Array<{ delta?: Record<string, unknown> }> })
    ?.choices?.[0]?.delta;
  const r = delta?.reasoning_content ?? delta?.reasoning;
  return typeof r === "string" ? r : "";
}

/**
 * 思考来源首源锁定：OpenClaw in-process bus 的 thinking 流，与 chat-completions
 * SSE 的 reasoning_content 两路互斥。首个产出者认领来源，另一路后续 thinking 一律
 * 丢弃，避免在工作台同时渲染两份思考。
 */
export class ThinkingRouter {
  private source: "bus" | "sse" | null = null;
  private _sentSseThinking = false;

  /** bus thinking 事件是否应转发（SSE 已认领来源时返回 false）。 */
  acceptBus(): boolean {
    if (this.source === "sse") return false;
    this.source = "bus";
    return true;
  }

  /** SSE reasoning 增量是否应转发（bus 已认领来源时返回 false）。 */
  acceptSse(): boolean {
    if (this.source === "bus") return false;
    this.source = "sse";
    this._sentSseThinking = true;
    return true;
  }

  /** 是否已通过 SSE 转发过思考（用于流结束时的成功判定）。 */
  get sentSseThinking(): boolean {
    return this._sentSseThinking;
  }
}

/**
 * 流结束时判定应发 chat.response.done 还是 error。
 * 有可见正文、有 bus 转发活动、或有 SSE 思考，任一成立即视为成功，
 * 避免纯推理 / 纯工具的回合被误判为 empty_response。
 */
export function shouldSendDone(args: {
  hasContent: boolean;
  forwardedEventsSeen: number;
  sentSseThinking: boolean;
}): boolean {
  return args.hasContent || args.forwardedEventsSeen > 0 || args.sentSseThinking;
}
