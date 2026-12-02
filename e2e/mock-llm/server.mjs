// E2E 用的 OpenAI 兼容模型服务：按请求内容返回确定性回复，不访问外网。
//
// 回复规则（与用例约定一致，改动时同步 e2e/AGENTS.md）：
// - 最后一条是工具结果（role=tool）：回复 "E2E-TOOL-RESULT: <工具结果>"
// - 用户消息含 [e2e-tool:<name>] 或 [e2e-tool:<name> <json 参数>]，且请求的 tools 里有该工具：返回一次工具调用
// - 其他：回复 "E2E-REPLY: <用户消息>"
// 同时支持流式（SSE）与非流式。GET /__e2e/requests 查看最近收到的请求，DELETE 同一路径清空。
//
// 运行：node e2e/mock-llm/server.mjs（PORT 默认 8090）

import { createServer } from 'node:http'
import { pathToFileURL } from 'node:url'

export const MODEL_ID = 'e2e-mock'
const MAX_RECORDED = 50
const TOOL_MARK = /\[e2e-tool:([\w.-]+)(?:\s+(\{.*?\}))?\]/

function textOf(content) {
  if (typeof content === 'string') return content
  if (Array.isArray(content)) {
    return content.map((part) => (typeof part === 'string' ? part : part?.text ?? '')).join('')
  }
  return ''
}

function toolNames(tools) {
  return new Set((tools ?? []).map((tool) => tool?.function?.name ?? tool?.name).filter(Boolean))
}

/** 根据请求决定回复：{ type: 'text', text } 或 { type: 'tool', name, args } */
export function decide(body) {
  const messages = Array.isArray(body?.messages) ? body.messages : []
  const last = messages.at(-1)
  if (last?.role === 'tool') {
    return { type: 'text', text: `E2E-TOOL-RESULT: ${textOf(last.content)}` }
  }
  const lastUser = [...messages].reverse().find((m) => m?.role === 'user')
  const userText = textOf(lastUser?.content).trim()
  const match = userText.match(TOOL_MARK)
  if (match && toolNames(body?.tools).has(match[1])) {
    return { type: 'tool', name: match[1], args: match[2] ?? '{}' }
  }
  return { type: 'text', text: `E2E-REPLY: ${userText}` }
}

function usage(text) {
  const completion = Math.max(1, Math.ceil(text.length / 4))
  return { prompt_tokens: 10, completion_tokens: completion, total_tokens: 10 + completion }
}

function completion(decision, model) {
  const base = { id: 'chatcmpl-e2e', object: 'chat.completion', created: 0, model }
  if (decision.type === 'tool') {
    const call = { id: 'call_e2e_1', type: 'function', function: { name: decision.name, arguments: decision.args } }
    return {
      ...base,
      choices: [{ index: 0, message: { role: 'assistant', content: null, tool_calls: [call] }, finish_reason: 'tool_calls' }],
      usage: usage(decision.args),
    }
  }
  return {
    ...base,
    choices: [{ index: 0, message: { role: 'assistant', content: decision.text }, finish_reason: 'stop' }],
    usage: usage(decision.text),
  }
}

/** 流式回复的 SSE 数据块（不含 data: 前缀） */
export function streamChunks(decision, model, includeUsage = false) {
  const base = { id: 'chatcmpl-e2e', object: 'chat.completion.chunk', created: 0, model }
  const chunk = (delta, finish = null) => ({ ...base, choices: [{ index: 0, delta, finish_reason: finish }] })
  const chunks = [chunk({ role: 'assistant', content: '' })]
  let finish = 'stop'
  if (decision.type === 'tool') {
    chunks.push(chunk({
      tool_calls: [{ index: 0, id: 'call_e2e_1', type: 'function', function: { name: decision.name, arguments: decision.args } }],
    }))
    finish = 'tool_calls'
  } else {
    // 拆成几段，让前端真正经历流式渲染
    const size = Math.max(1, Math.ceil(decision.text.length / 3))
    for (let i = 0; i < decision.text.length; i += size) {
      chunks.push(chunk({ content: decision.text.slice(i, i + size) }))
    }
  }
  chunks.push(chunk({}, finish))
  if (includeUsage) {
    chunks.push({ ...base, choices: [], usage: usage(decision.type === 'tool' ? decision.args : decision.text) })
  }
  return chunks
}

async function readJson(req) {
  let raw = ''
  for await (const part of req) raw += part
  return raw ? JSON.parse(raw) : {}
}

function sendJson(res, status, payload) {
  res.writeHead(status, { 'content-type': 'application/json' })
  res.end(JSON.stringify(payload))
}

export function createMockServer() {
  const recorded = []

  return createServer(async (req, res) => {
    const url = new URL(req.url ?? '/', 'http://localhost')
    // 兼容 base_url 带或不带 /v1 两种写法
    const path = url.pathname.replace(/^\/v1(?=\/)/, '')
    try {
      if (req.method === 'GET' && path === '/health') return sendJson(res, 200, { status: 'ok' })
      if (req.method === 'GET' && path === '/models') {
        return sendJson(res, 200, { object: 'list', data: [{ id: MODEL_ID, object: 'model', owned_by: 'e2e' }] })
      }
      if (path === '/__e2e/requests') {
        if (req.method === 'DELETE') recorded.length = 0
        return sendJson(res, 200, { requests: recorded })
      }
      if (req.method === 'POST' && path === '/chat/completions') {
        const body = await readJson(req)
        recorded.push({ at: new Date().toISOString(), body })
        if (recorded.length > MAX_RECORDED) recorded.shift()
        const decision = decide(body)
        const model = body.model ?? MODEL_ID
        if (!body.stream) return sendJson(res, 200, completion(decision, model))
        res.writeHead(200, { 'content-type': 'text/event-stream', 'cache-control': 'no-cache', connection: 'keep-alive' })
        for (const chunk of streamChunks(decision, model, Boolean(body.stream_options?.include_usage))) {
          res.write(`data: ${JSON.stringify(chunk)}\n\n`)
        }
        res.end('data: [DONE]\n\n')
        return
      }
      sendJson(res, 404, { error: { message: `mock-llm: 不支持 ${req.method} ${url.pathname}`, type: 'not_found' } })
    } catch (err) {
      sendJson(res, 400, { error: { message: String(err), type: 'invalid_request_error' } })
    }
  })
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? '').href) {
  const port = Number(process.env.PORT ?? 8090)
  createMockServer().listen(port, () => {
    console.log(`mock-llm listening on :${port}`)
  })
}
