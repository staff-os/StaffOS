// mock-llm 的自测：node --test e2e/mock-llm/

import assert from 'node:assert/strict'
import { after, before, test } from 'node:test'

import { createMockServer, decide, MODEL_ID } from './server.mjs'

let server
let base

before(async () => {
  server = createMockServer()
  await new Promise((resolve) => server.listen(0, resolve))
  base = `http://127.0.0.1:${server.address().port}`
})

after(() => server.close())

const tools = [{ type: 'function', function: { name: 'run_shell', parameters: {} } }]

async function chat(body) {
  return fetch(`${base}/v1/chat/completions`, {
    method: 'POST',
    headers: { 'content-type': 'application/json', authorization: 'Bearer any' },
    body: JSON.stringify({ model: MODEL_ID, ...body }),
  })
}

async function readStream(res) {
  const text = await res.text()
  const events = text.split('\n\n').filter(Boolean).map((line) => line.replace(/^data: /, ''))
  assert.equal(events.at(-1), '[DONE]')
  return events.slice(0, -1).map((e) => JSON.parse(e))
}

test('decide: 文本、工具调用、工具结果', () => {
  assert.deepEqual(decide({ messages: [{ role: 'user', content: '你好' }] }), { type: 'text', text: 'E2E-REPLY: 你好' })
  assert.deepEqual(
    decide({ messages: [{ role: 'user', content: '请执行 [e2e-tool:run_shell {"cmd":"ls"}]' }], tools }),
    { type: 'tool', name: 'run_shell', args: '{"cmd":"ls"}' },
  )
  // 请求里没有这个工具时不发起调用，避免模型「调用不存在的工具」
  assert.equal(decide({ messages: [{ role: 'user', content: '[e2e-tool:missing]' }], tools }).type, 'text')
  assert.deepEqual(
    decide({ messages: [{ role: 'user', content: 'x' }, { role: 'tool', content: 'ok' }] }),
    { type: 'text', text: 'E2E-TOOL-RESULT: ok' },
  )
  // content 为分段数组时拼接文本
  assert.equal(decide({ messages: [{ role: 'user', content: [{ type: 'text', text: 'a' }, { type: 'text', text: 'b' }] }] }).text, 'E2E-REPLY: ab')
})

test('models 与 health，带或不带 /v1 前缀', async () => {
  for (const path of ['/v1/models', '/models']) {
    const body = await (await fetch(`${base}${path}`)).json()
    assert.equal(body.data[0].id, MODEL_ID)
  }
  assert.equal((await fetch(`${base}/health`)).status, 200)
})

test('非流式回复', async () => {
  const body = await (await chat({ messages: [{ role: 'user', content: 'ping' }] })).json()
  assert.equal(body.choices[0].message.content, 'E2E-REPLY: ping')
  assert.equal(body.choices[0].finish_reason, 'stop')
  assert.ok(body.usage.total_tokens > 0)
})

test('流式回复拼回完整文本，并按需带 usage', async () => {
  const res = await chat({ stream: true, stream_options: { include_usage: true }, messages: [{ role: 'user', content: '流式测试' }] })
  assert.equal(res.headers.get('content-type'), 'text/event-stream')
  const chunks = await readStream(res)
  const text = chunks.flatMap((c) => c.choices.map((ch) => ch.delta.content ?? '')).join('')
  assert.equal(text, 'E2E-REPLY: 流式测试')
  assert.ok(chunks.filter((c) => c.choices[0]?.delta?.content).length > 1, '应拆成多段')
  assert.equal(chunks.at(-2).choices[0].finish_reason, 'stop')
  assert.ok(chunks.at(-1).usage)
})

test('流式工具调用', async () => {
  const res = await chat({ stream: true, tools, messages: [{ role: 'user', content: '[e2e-tool:run_shell]' }] })
  const chunks = await readStream(res)
  const call = chunks.flatMap((c) => c.choices[0]?.delta?.tool_calls ?? [])[0]
  assert.equal(call.function.name, 'run_shell')
  assert.equal(call.function.arguments, '{}')
  assert.equal(chunks.at(-1).choices[0].finish_reason, 'tool_calls')
})

test('记录请求并可清空', async () => {
  await fetch(`${base}/__e2e/requests`, { method: 'DELETE' })
  await chat({ messages: [{ role: 'user', content: 'record me' }] })
  const { requests } = await (await fetch(`${base}/__e2e/requests`)).json()
  assert.equal(requests.length, 1)
  assert.equal(requests[0].body.messages[0].content, 'record me')
})

test('未知路径返回 404', async () => {
  assert.equal((await fetch(`${base}/v1/embeddings`, { method: 'POST' })).status, 404)
})
