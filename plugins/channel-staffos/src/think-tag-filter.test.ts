import { describe, expect, it } from "vitest";
import { ThinkTagStreamFilter } from "./think-tag-filter";

/** 一次性喂入整段，返回可见正文与捕获的思考。 */
function run(parts: string[]): { visible: string; thinking: string } {
  const f = new ThinkTagStreamFilter();
  let visible = "";
  let thinking = "";
  for (const p of parts) {
    visible += f.feed(p);
    thinking += f.consumeThinking();
  }
  visible += f.flush();
  thinking += f.consumeThinking();
  return { visible, thinking };
}

describe("ThinkTagStreamFilter 内联 think 剥离", () => {
  it("无 think 标签时原样透传", () => {
    expect(run(["你好，世界"])).toEqual({ visible: "你好，世界", thinking: "" });
  });

  it("剥离单个 think 块，正文不含标签，思考被捕获", () => {
    const { visible, thinking } = run(["前文<think>内部推理</think>正文"]);
    expect(visible).toBe("前文正文");
    expect(thinking).toBe("内部推理");
  });

  it("剥离多个 think 块", () => {
    const { visible, thinking } = run(["<think>a</think>答<think>b</think>复"]);
    expect(visible).toBe("答复");
    expect(thinking).toBe("ab");
  });

  it("带属性的 think 开标签也能识别", () => {
    const { visible, thinking } = run(['正<think type="x">隐</think>文']);
    expect(visible).toBe("正文");
    expect(thinking).toBe("隐");
  });

  it("开标签跨 chunk 切分", () => {
    const { visible, thinking } = run(["正文<thi", "nk>推理</think>结束"]);
    expect(visible).toBe("正文结束");
    expect(thinking).toBe("推理");
  });

  it("闭标签跨 chunk 切分", () => {
    const { visible, thinking } = run(["<think>长推理</thi", "nk>正文"]);
    expect(visible).toBe("正文");
    expect(thinking).toBe("长推理");
  });

  it("think 内容跨多个 chunk", () => {
    const { visible, thinking } = run(["<think>第一段", "第二段", "第三段</think>答"]);
    expect(visible).toBe("答");
    expect(thinking).toBe("第一段第二段第三段");
  });

  it("未闭合 think 在 flush 时收尾为思考，正文不泄漏标签", () => {
    const { visible, thinking } = run(["正文<think>未闭合的推理"]);
    expect(visible).toBe("正文");
    expect(thinking).toBe("未闭合的推理");
  });

  it("尾部半开标签不误判为正文，等待后续", () => {
    const f = new ThinkTagStreamFilter();
    // 单独喂入 "<" 不应作为正文输出（可能是 <think> 的开头）
    expect(f.feed("正文<")).toBe("正文");
    // 后续证明并非 think 标签，则补吐
    expect(f.feed("br>更多")).toBe("<br>更多");
    expect(f.consumeThinking()).toBe("");
  });

  it("纯 think 输出时可见正文为空", () => {
    const { visible, thinking } = run(["<think>只有思考没有正文</think>"]);
    expect(visible).toBe("");
    expect(thinking).toBe("只有思考没有正文");
  });
});
