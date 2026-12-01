import { describe, expect, it } from "vitest";
import { extractReasoning, ThinkingRouter, shouldSendDone } from "./thinking-router";

const chunk = (delta: Record<string, unknown>) => ({ choices: [{ delta }] });

describe("extractReasoning", () => {
  it("提取 reasoning_content（DeepSeek/国产推理模型）", () => {
    expect(extractReasoning(chunk({ reasoning_content: "先想一下" }))).toBe("先想一下");
  });

  it("reasoning 字段兜底（部分网关）", () => {
    expect(extractReasoning(chunk({ reasoning: "fallback" }))).toBe("fallback");
  });

  it("reasoning_content 优先于 reasoning", () => {
    expect(extractReasoning(chunk({ reasoning_content: "a", reasoning: "b" }))).toBe("a");
  });

  it("无推理字段时返回空串", () => {
    expect(extractReasoning(chunk({ content: "正文" }))).toBe("");
    expect(extractReasoning({})).toBe("");
    expect(extractReasoning({ choices: [] })).toBe("");
    expect(extractReasoning({ choices: [{}] })).toBe("");
    expect(extractReasoning(null)).toBe("");
    expect(extractReasoning(undefined)).toBe("");
  });

  it("非字符串推理值返回空串", () => {
    expect(extractReasoning(chunk({ reasoning_content: 123 }))).toBe("");
    expect(extractReasoning(chunk({ reasoning_content: null }))).toBe("");
    expect(extractReasoning(chunk({ reasoning: { x: 1 } }))).toBe("");
  });
});

describe("ThinkingRouter 首源锁定", () => {
  it("初始未认领任何来源", () => {
    expect(new ThinkingRouter().sentSseThinking).toBe(false);
  });

  it("bus 先认领：同源继续放行，跨源 SSE reasoning 被拒", () => {
    const r = new ThinkingRouter();
    expect(r.acceptBus()).toBe(true);
    expect(r.acceptBus()).toBe(true); // 同源继续允许
    expect(r.acceptSse()).toBe(false); // 跨源拒绝
    expect(r.sentSseThinking).toBe(false);
  });

  it("SSE 先认领：同源继续放行，跨源 bus thinking 被拒", () => {
    const r = new ThinkingRouter();
    expect(r.acceptSse()).toBe(true);
    expect(r.acceptSse()).toBe(true);
    expect(r.acceptBus()).toBe(false);
    expect(r.sentSseThinking).toBe(true);
  });
});

describe("shouldSendDone 流结束判定", () => {
  it("有可见正文 → done", () => {
    expect(shouldSendDone({ hasContent: true, forwardedEventsSeen: 0, sentSseThinking: false })).toBe(true);
  });

  it("有 bus 转发活动（纯工具/思考）→ done", () => {
    expect(shouldSendDone({ hasContent: false, forwardedEventsSeen: 2, sentSseThinking: false })).toBe(true);
  });

  it("纯 SSE 推理无正文 → done（不误判 empty_response）", () => {
    expect(shouldSendDone({ hasContent: false, forwardedEventsSeen: 0, sentSseThinking: true })).toBe(true);
  });

  it("全无产出 → error", () => {
    expect(shouldSendDone({ hasContent: false, forwardedEventsSeen: 0, sentSseThinking: false })).toBe(false);
  });
});
