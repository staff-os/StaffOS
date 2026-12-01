// 内联 <think> 流式过滤器。
//
// 部分模型/网关把推理以 <think>...</think> 内联在 chat-completions 的
// delta.content 里，而非走 reasoning_content 或 in-process bus。若不处理，
// 这些标签会泄漏进工作台正文。本过滤器在内容流上剥离 <think> 块（保证正文
// 干净），同时把剥离出的推理文本捕获下来（consumeThinking）以便单独转发为
// chat.response.thinking，确保思考可见且正文完整。
//
// 逻辑移植自 portal 的 AgentThinkingStreamFilter（src/utils/agentOutput.ts），
// 额外增加 think 内容捕获。处理跨 chunk 切分的开/闭标签与尾部半标签。

const OPEN_TAG_RE = /<\s*think\b[^>]*>/i;
const CLOSE_TAG_RE = /<\/\s*think\s*>/i;
const MAX_TAG_TAIL = 64;

function looksLikePartialOpenTag(suffix: string): boolean {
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

function partialOpenSuffix(text: string): string {
  const start = Math.max(0, text.length - MAX_TAG_TAIL);
  for (let index = start; index < text.length; index += 1) {
    const suffix = text.slice(index);
    if (looksLikePartialOpenTag(suffix)) return suffix;
  }
  return "";
}

export class ThinkTagStreamFilter {
  private buffer = "";
  private insideThink = false;
  private thinkBuf = "";

  /** 喂入一段内容增量，返回剥离 <think> 后的可见正文。 */
  feed(chunk: string): string {
    if (!chunk) return "";
    this.buffer += chunk;
    return this.drain(false);
  }

  /** 流结束时调用：吐出残留可见正文；未闭合的 <think> 当作思考收尾。 */
  flush(): string {
    return this.drain(true);
  }

  /** 取走自上次以来捕获的内联 think 文本（增量转发用）。 */
  consumeThinking(): string {
    const t = this.thinkBuf;
    this.thinkBuf = "";
    return t;
  }

  private drain(final: boolean): string {
    const output: string[] = [];

    while (this.buffer) {
      if (this.insideThink) {
        const closeMatch = this.buffer.match(CLOSE_TAG_RE);
        if (!closeMatch || closeMatch.index === undefined) {
          if (final) {
            // 未闭合：剩余全部作为思考内容收尾。
            this.thinkBuf += this.buffer;
            this.buffer = "";
            this.insideThink = false;
          } else if (this.buffer.length > MAX_TAG_TAIL) {
            // 闭合标签可能跨 chunk 切分：保留尾部 MAX_TAG_TAIL 待下次重测，
            // 其余确定属于思考内容，先捕获。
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
      if (openMatch && openMatch.index !== undefined) {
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
}
