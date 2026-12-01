import { describe, expect, test } from 'bun:test'
import {
  flattenToolOutput,
  jsonText,
  normalizeUsage,
  structuredParams,
  truncate,
  STRUCTURED_PARAMS_MAX_BYTES,
  TOOL_RESULT_MAX_CHARS,
  TurnMapper,
  type OutboundFrame,
} from '../src/eventMapper.js'

/** 固定时钟，让 latency_ms 可断言。 */
function mapperAt(times: number[]): TurnMapper {
  let i = 0
  return new TurnMapper(() => times[Math.min(i++, times.length - 1)] ?? 0)
}

describe('TurnMapper 文本与思考', () => {
  test('content_delta 的 text 转成 chunk', () => {
    const mapper = new TurnMapper()
    expect(mapper.map({ type: 'content_delta', text: '你好' })).toEqual([
      { kind: 'chunk', content: '你好' },
    ])
  })

  test('thinking 转成 thinking 帧', () => {
    const mapper = new TurnMapper()
    expect(mapper.map({ type: 'thinking', text: '先看一下数据' })).toEqual([
      { kind: 'thinking', content: '先看一下数据' },
    ])
  })

  test('空文本不产生帧', () => {
    const mapper = new TurnMapper()
    expect(mapper.map({ type: 'content_delta', text: '' })).toEqual([])
    expect(mapper.map({ type: 'thinking', text: '' })).toEqual([])
  })

  test('纯状态帧被丢弃', () => {
    const mapper = new TurnMapper()
    for (const type of ['connected', 'status', 'pong', 'permission_mode_changed', 'api_retry']) {
      expect(mapper.map({ type })).toEqual([])
    }
    expect(mapper.hadActivity).toBe(false)
  })
})

describe('TurnMapper 工具调用', () => {
  test('content_start 先建卡片，tool_use_complete 再补完整参数', () => {
    const mapper = new TurnMapper()
    const start = mapper.map({
      type: 'content_start',
      blockType: 'tool_use',
      toolName: 'Bash',
      toolUseId: 'tu_1',
    })
    expect(start).toEqual([{ kind: 'toolDelta', index: 0, callId: 'tu_1', name: 'Bash' }])

    const complete = mapper.map({
      type: 'tool_use_complete',
      toolName: 'Bash',
      toolUseId: 'tu_1',
      input: { command: 'ls -la' },
    })
    expect(complete).toEqual([
      { kind: 'toolDelta', index: 0, argumentsDelta: '{"command":"ls -la"}' },
    ])
  })

  test('半截 JSON 的 toolInput 增量被丢弃，避免参数面板显示乱码', () => {
    const mapper = new TurnMapper()
    mapper.map({ type: 'content_start', blockType: 'tool_use', toolName: 'Bash', toolUseId: 'tu_1' })
    expect(mapper.map({ type: 'content_delta', toolInput: '{"comm' })).toEqual([])
  })

  test('没走过 content_start 的 tool_use_complete 补发完整 tool 帧', () => {
    // DataAgent 在流式入参解析失败时会从 assistant 消息重发这条事件，
    // 此刻卡片还不存在，必须一次建好。
    const mapper = new TurnMapper()
    expect(
      mapper.map({
        type: 'tool_use_complete',
        toolName: 'Read',
        toolUseId: 'tu_9',
        input: { file_path: '/tmp/a.txt' },
      }),
    ).toEqual([
      {
        kind: 'tool',
        callId: 'tu_9',
        name: 'Read',
        arguments: '{"file_path":"/tmp/a.txt"}',
      },
    ])
  })

  test('多个工具块拿到各自递增的 index', () => {
    const mapper = new TurnMapper()
    mapper.map({ type: 'content_start', blockType: 'tool_use', toolName: 'A', toolUseId: 'tu_1' })
    const second = mapper.map({
      type: 'content_start',
      blockType: 'tool_use',
      toolName: 'B',
      toolUseId: 'tu_2',
    })
    expect(second).toEqual([{ kind: 'toolDelta', index: 1, callId: 'tu_2', name: 'B' }])
  })

  test('content_start 的 text 块不发工具帧', () => {
    const mapper = new TurnMapper()
    expect(mapper.map({ type: 'content_start', blockType: 'text' })).toEqual([])
  })

  test('tool_result 带上相对 content_start 的耗时', () => {
    const mapper = mapperAt([1_000, 1_350])
    mapper.map({ type: 'content_start', blockType: 'tool_use', toolName: 'Bash', toolUseId: 'tu_1' })
    expect(
      mapper.map({ type: 'tool_result', toolUseId: 'tu_1', content: 'ok', isError: false }),
    ).toEqual([
      { kind: 'toolResult', callId: 'tu_1', ok: true, result: 'ok', latencyMs: 350 },
    ])
  })

  test('isError 的结果落到 error 字段', () => {
    const mapper = new TurnMapper()
    const frames = mapper.map({
      type: 'tool_result',
      toolUseId: 'tu_1',
      content: '找不到文件',
      isError: true,
    })
    expect(frames).toEqual([
      { kind: 'toolResult', callId: 'tu_1', ok: false, error: '找不到文件', latencyMs: 0 },
    ])
  })

  test('空的错误结果仍给出可读文案', () => {
    const mapper = new TurnMapper()
    const [frame] = mapper.map({ type: 'tool_result', toolUseId: 'tu_1', content: '', isError: true })
    expect(frame).toMatchObject({ ok: false, error: '工具执行失败' })
  })

  test('超长工具结果被截断到上限', () => {
    const mapper = new TurnMapper()
    const [frame] = mapper.map({
      type: 'tool_result',
      toolUseId: 'tu_1',
      content: 'x'.repeat(TOOL_RESULT_MAX_CHARS + 500),
      isError: false,
    }) as [Extract<OutboundFrame, { kind: 'toolResult' }>]
    expect(frame.result!.length).toBe(TOOL_RESULT_MAX_CHARS + '\n…(truncated)'.length)
  })
})

describe('TurnMapper 审批', () => {
  test('permission_request 转成待审批帧（无 status）', () => {
    const mapper = mapperAt([1_700_000_000_000])
    const [frame] = mapper.map({
      type: 'permission_request',
      requestId: 'req_1',
      toolName: 'Bash',
      input: { command: 'rm -rf /tmp/x' },
      description: '执行 shell 命令',
    }) as [Extract<OutboundFrame, { kind: 'approval' }>]

    expect(frame.kind).toBe('approval')
    expect(frame.payload).toMatchObject({
      request_id: 'req_1',
      tool_name: 'Bash',
      severity: 'MEDIUM',
      summary: '执行 shell 命令',
      created_at_ms: 1_700_000_000_000,
    })
    expect(frame.payload.status).toBeUndefined()
    expect(frame.payload.params_text).toContain('rm -rf /tmp/x')
  })

  test('缺少 description 时用工具名兜底文案', () => {
    const mapper = new TurnMapper()
    const [frame] = mapper.map({
      type: 'permission_request',
      requestId: 'req_2',
      toolName: 'Write',
      input: {},
    }) as [Extract<OutboundFrame, { kind: 'approval' }>]
    expect(frame.payload.summary).toBe('Write 需要授权后才能执行')
    // 空入参不占卡片版面
    expect(frame.payload.params_text).toBeUndefined()
  })

  // 上游 1.4.9 起 permission_request 带 risk.level：high 是删除、调网络这类要
  // 用户拍板的操作，review 是值得看一眼的其余操作。压成固定 MEDIUM 等于把真高危
  // 的和普通的混在一起，审批的人无从分辨。
  test('risk.level=high 映射成 HIGH', () => {
    const mapper = new TurnMapper()
    const [frame] = mapper.map({
      type: 'permission_request',
      requestId: 'req_h',
      toolName: 'Bash',
      input: { command: 'rm -rf /data' },
      risk: { level: 'high', code: 'destructive_command' },
    }) as [Extract<OutboundFrame, { kind: 'approval' }>]
    expect(frame.payload.severity).toBe('HIGH')
  })

  test('risk.level=review 映射成 MEDIUM', () => {
    const mapper = new TurnMapper()
    const [frame] = mapper.map({
      type: 'permission_request',
      requestId: 'req_r',
      toolName: 'Read',
      input: {},
      risk: { level: 'review', code: 'read_outside_workdir' },
    }) as [Extract<OutboundFrame, { kind: 'approval' }>]
    expect(frame.payload.severity).toBe('MEDIUM')
  })

  test('不带 risk 的请求仍报 MEDIUM', () => {
    // 老版本引擎没有这个字段，凭空报 HIGH 会让所有卡片都很吓人。
    const mapper = new TurnMapper()
    const [frame] = mapper.map({
      type: 'permission_request',
      requestId: 'req_n',
      toolName: 'Write',
      input: {},
    }) as [Extract<OutboundFrame, { kind: 'approval' }>]
    expect(frame.payload.severity).toBe('MEDIUM')
  })

  test('risk 结构异常时不炸也不误报高危', () => {
    const mapper = new TurnMapper()
    for (const risk of ['high', 42, null, { level: 'unknown' }]) {
      const [frame] = mapper.map({
        type: 'permission_request',
        requestId: 'req_x',
        toolName: 'Write',
        input: {},
        risk,
      }) as [Extract<OutboundFrame, { kind: 'approval' }>]
      expect(frame.payload.severity).toBe('MEDIUM')
    }
  })

  test('没有 requestId 的审批请求被忽略', () => {
    const mapper = new TurnMapper()
    expect(mapper.map({ type: 'permission_request', toolName: 'Bash', input: {} })).toEqual([])
  })

  // params_text 到 2000 字符就截断，截断后的 JSON 前端 parse 不出来，问答表单就渲染
  // 不了。所以提问工具额外发一份未截断的原文对象。
  test('AskUserQuestion 附带未截断的结构化入参', () => {
    const mapper = new TurnMapper()
    const input = {
      questions: [{ question: '起个名字吧？', options: [{ label: '使用默认名称' }] }],
    }
    const [frame] = mapper.map({
      type: 'permission_request',
      requestId: 'req_q',
      toolName: 'AskUserQuestion',
      input,
    }) as [Extract<OutboundFrame, { kind: 'approval' }>]
    expect(frame.payload.params).toEqual(input)
  })

  test('非提问工具不下发结构化入参', () => {
    const mapper = new TurnMapper()
    const [frame] = mapper.map({
      type: 'permission_request',
      requestId: 'req_w',
      toolName: 'Write',
      input: { file_path: '/tmp/a', content: 'x'.repeat(100) },
    }) as [Extract<OutboundFrame, { kind: 'approval' }>]
    expect(frame.payload.params).toBeUndefined()
  })

  test('结构化入参超体积上限时不下发', () => {
    const mapper = new TurnMapper()
    const [frame] = mapper.map({
      type: 'permission_request',
      requestId: 'req_big',
      toolName: 'AskUserQuestion',
      input: { questions: 'x'.repeat(STRUCTURED_PARAMS_MAX_BYTES + 1) },
    }) as [Extract<OutboundFrame, { kind: 'approval' }>]
    expect(frame.payload.params).toBeUndefined()
  })
})

describe('structuredParams', () => {
  test('只认提问工具，其余一律 null', () => {
    expect(structuredParams('Bash', { command: 'ls' })).toBeNull()
    expect(structuredParams('AskUserQuestion', { questions: [] })).toEqual({ questions: [] })
  })

  test('非普通对象的入参不下发', () => {
    for (const input of [null, undefined, 'text', 42, [1, 2]]) {
      expect(structuredParams('AskUserQuestion', input)).toBeNull()
    }
  })

  test('空入参不占卡片版面', () => {
    expect(structuredParams('AskUserQuestion', {})).toBeNull()
  })
})

describe('TurnMapper 收尾', () => {
  test('message_complete → done，空 usage 也补齐三个字段', () => {
    const mapper = new TurnMapper()
    expect(mapper.map({ type: 'message_complete', usage: {} })).toEqual([
      { kind: 'done', usage: { input_tokens: 0, output_tokens: 0, cached_tokens: 0 } },
    ])
  })

  // 会话预算的唯一入口：平台只在 done 帧取 usage 记进 AgentRun，再按 run 聚合判上限。
  test('message_complete 的 usage 跟着 done 帧回传', () => {
    const mapper = new TurnMapper()
    expect(
      mapper.map({
        type: 'message_complete',
        usage: { input_tokens: 1200, output_tokens: 340 },
      }),
    ).toEqual([
      { kind: 'done', usage: { input_tokens: 1200, output_tokens: 340, cached_tokens: 0 } },
    ])
  })

  test('cache_read_tokens 落到 cached_tokens，cache_creation_tokens 不并入', () => {
    const mapper = new TurnMapper()
    expect(
      mapper.map({
        type: 'message_complete',
        usage: {
          input_tokens: 100,
          output_tokens: 20,
          cache_read_tokens: 4096,
          cache_creation_tokens: 512,
        },
      }),
    ).toEqual([
      { kind: 'done', usage: { input_tokens: 100, output_tokens: 20, cached_tokens: 4096 } },
    ])
  })

  test('缺 usage 字段时 done 帧不带 usage', () => {
    const mapper = new TurnMapper()
    expect(mapper.map({ type: 'message_complete' })).toEqual([{ kind: 'done' }])
  })

  // 引擎的 result 分支把 error 与 message_complete 放在同一次返回里，用量在后面
  // 那一帧上。在 error 处就收尾的话用量直接丢掉，失败的轮次于是不计预算。
  test('error 不就地收尾，等 message_complete 把用量带出来', () => {
    const mapper = new TurnMapper()

    expect(
      mapper.map({ type: 'error', message: '模型调用失败', code: 'PROVIDER_ERROR' }),
    ).toEqual([])
    expect(mapper.awaitingCompletion).toBe(true)

    expect(
      mapper.map({
        type: 'message_complete',
        usage: { input_tokens: 100, output_tokens: 20 },
      }),
    ).toEqual([
      {
        kind: 'error',
        error: '模型调用失败 (PROVIDER_ERROR)',
        usage: { input_tokens: 100, output_tokens: 20, cached_tokens: 0 },
      },
    ])
    expect(mapper.awaitingCompletion).toBe(false)
  })

  test('空 error 帧仍有可读文案', () => {
    const mapper = new TurnMapper()
    mapper.map({ type: 'error' })
    expect(mapper.map({ type: 'message_complete' })).toEqual([
      { kind: 'error', error: '引擎返回未知错误' },
    ])
  })

  // CLI 起不来、消息没发出去这些路径跟的是 status: idle 而不是 message_complete。
  // 那些路径本来就没有用量，就地收尾即可——不收的话这一轮会一直挂着。
  test('报错后回到 idle 也收尾，只是没有用量', () => {
    const mapper = new TurnMapper()
    mapper.map({ type: 'error', message: 'CLI 起不来', code: 'CLI_START_FAILED' })

    expect(mapper.map({ type: 'status', state: 'idle' })).toEqual([
      { kind: 'error', error: 'CLI 起不来 (CLI_START_FAILED)' },
    ])
    expect(mapper.awaitingCompletion).toBe(false)
  })

  // idle 很可能与上一次报过的状态相同，收尾判断必须排在 status 去重之前。
  test('idle 收尾不被 status 去重挡掉', () => {
    const mapper = new TurnMapper()
    mapper.map({ type: 'status', state: 'idle' })
    mapper.map({ type: 'error', message: '出错了' })

    expect(mapper.map({ type: 'status', state: 'idle' })).toEqual([
      { kind: 'error', error: '出错了' },
    ])
  })

  test('一轮里报两次错以第一条为准', () => {
    const mapper = new TurnMapper()
    mapper.map({ type: 'error', message: '第一个故障' })
    mapper.map({ type: 'error', message: '回声' })

    expect(mapper.map({ type: 'message_complete' })).toEqual([
      { kind: 'error', error: '第一个故障' },
    ])
  })

  test('没报错时 idle 不产出收尾帧', () => {
    const mapper = new TurnMapper()
    expect(mapper.map({ type: 'status', state: 'idle' })).toEqual([])
    expect(mapper.awaitingCompletion).toBe(false)
  })

  // 用户主动停止走的是「只发 message_complete、不发 error」那条路，用量照记。
  test('主动停止仍算 done', () => {
    const mapper = new TurnMapper()
    expect(
      mapper.map({
        type: 'message_complete',
        usage: { input_tokens: 7, output_tokens: 3 },
      }),
    ).toEqual([
      { kind: 'done', usage: { input_tokens: 7, output_tokens: 3, cached_tokens: 0 } },
    ])
  })
})

describe('工具结果拍平', () => {
  test('字符串原样返回', () => {
    expect(flattenToolOutput('hello')).toBe('hello')
  })

  test('Anthropic 风格的 text 块数组被拼接', () => {
    expect(
      flattenToolOutput([{ type: 'text', text: '第一段' }, { type: 'text', text: '第二段' }]),
    ).toBe('第一段\n第二段')
  })

  test('对象上的 text 字段被取出', () => {
    expect(flattenToolOutput({ text: '结果' })).toBe('结果')
  })

  test('其它结构退化成 JSON', () => {
    expect(flattenToolOutput({ rows: 3 })).toBe('{"rows":3}')
  })

  // 上游 handler.ts 的 normalizeAskUserQuestionToolResult 会把 AskUserQuestion 的
  // 结果替换成 {questions, answers}——既不是字符串也不是 text 块数组，是这里唯一
  // 会走兜底分支的真实形状。锁住它，别退化成 "[object Object]" 或空串。
  test('AskUserQuestion 的 questions/answers 结构退化成可读 JSON', () => {
    const flattened = flattenToolOutput({
      questions: [{ question: '选哪个引擎？' }],
      answers: { 引擎: 'dataagent' },
    })
    expect(flattened).toContain('选哪个引擎？')
    expect(flattened).toContain('dataagent')
    expect(flattened).not.toBe('[object Object]')
  })

  test('空值给出空串', () => {
    expect(flattenToolOutput(null)).toBe('')
    expect(flattenToolOutput(undefined)).toBe('')
  })
})

describe('辅助函数', () => {
  test('jsonText 遇到循环引用不抛异常', () => {
    const cyclic: Record<string, unknown> = {}
    cyclic.self = cyclic
    expect(() => jsonText(cyclic)).not.toThrow()
  })

  test('truncate 不截断短文本', () => {
    expect(truncate('abc', 10)).toBe('abc')
  })
})

describe('用量规范化', () => {
  test('非对象一律给 undefined，让 done 帧保持空 payload', () => {
    for (const raw of [undefined, null, 0, '12', true]) {
      expect(normalizeUsage(raw)).toBeUndefined()
    }
  })

  // 计费字段直接进预算判定，脏值必须收敛而不是原样透传。
  test('非数、负数、小数收敛成非负整数', () => {
    expect(
      normalizeUsage({ input_tokens: -5, output_tokens: 12.7, cache_read_tokens: 'abc' }),
    ).toEqual({ input_tokens: 0, output_tokens: 12, cached_tokens: 0 })
  })

  test('数字字符串按数值解析', () => {
    expect(normalizeUsage({ input_tokens: '800', output_tokens: '90' })).toEqual({
      input_tokens: 800,
      output_tokens: 90,
      cached_tokens: 0,
    })
  })
})

describe('TurnMapper 子智能体透出', () => {
  /** 建一个父工具调用，返回其 mapper。 */
  function withParent() {
    const mapper = new TurnMapper()
    mapper.map({
      type: 'content_start',
      blockType: 'tool_use',
      toolName: 'Task',
      toolUseId: 'parent_1',
    })
    return mapper
  }

  test('子调用开始时在父卡片上补一行进度', () => {
    const mapper = withParent()
    const frames = mapper.map({
      type: 'content_start',
      blockType: 'tool_use',
      toolName: 'Bash',
      toolUseId: 'child_1',
      parentToolUseId: 'parent_1',
    })
    expect(frames).toEqual([
      { kind: 'toolDelta', index: 1, callId: 'child_1', name: 'Bash' },
      { kind: 'progress', callId: 'parent_1', message: '子智能体调用 Bash' },
    ])
  })

  test('子调用收尾时在父卡片上补一行结论', () => {
    const mapper = withParent()
    mapper.map({
      type: 'content_start',
      blockType: 'tool_use',
      toolName: 'Bash',
      toolUseId: 'child_1',
      parentToolUseId: 'parent_1',
    })
    const frames = mapper.map({
      type: 'tool_result',
      toolUseId: 'child_1',
      content: 'ok',
      isError: false,
    })
    expect(frames[1]).toEqual({
      kind: 'progress',
      callId: 'parent_1',
      message: '子智能体 Bash 完成',
    })
  })

  test('子调用失败时结论写失败', () => {
    const mapper = withParent()
    mapper.map({
      type: 'content_start',
      blockType: 'tool_use',
      toolName: 'Bash',
      toolUseId: 'child_1',
      parentToolUseId: 'parent_1',
    })
    const frames = mapper.map({
      type: 'tool_result',
      toolUseId: 'child_1',
      content: 'boom',
      isError: true,
    })
    expect(frames[1]).toEqual({
      kind: 'progress',
      callId: 'parent_1',
      message: '子智能体 Bash 执行失败',
    })
  })

  // content_start 与 tool_use_complete 都带 parentToolUseId，报两次就是刷屏。
  test('同一个子调用只在父卡片上报一次开始', () => {
    const mapper = withParent()
    mapper.map({
      type: 'content_start',
      blockType: 'tool_use',
      toolName: 'Bash',
      toolUseId: 'child_1',
      parentToolUseId: 'parent_1',
    })
    const frames = mapper.map({
      type: 'tool_use_complete',
      toolName: 'Bash',
      toolUseId: 'child_1',
      input: {},
      parentToolUseId: 'parent_1',
    })
    expect(frames.filter((f) => f.kind === 'progress')).toEqual([])
  })

  // 补发路径（没走过 content_start）同样要认父子关系。
  test('补发的 tool_use_complete 也会报到父卡片上', () => {
    const mapper = withParent()
    const frames = mapper.map({
      type: 'tool_use_complete',
      toolName: 'Bash',
      toolUseId: 'child_1',
      input: {},
      parentToolUseId: 'parent_1',
    })
    expect(frames[1]).toEqual({
      kind: 'progress',
      callId: 'parent_1',
      message: '子智能体调用 Bash',
    })
  })

  // 父调用不在本轮里时，进度会挂到一张不存在的卡片上，白产生一条事件。
  test('父调用不是本轮见过的调用时不报', () => {
    const mapper = new TurnMapper()
    const frames = mapper.map({
      type: 'content_start',
      blockType: 'tool_use',
      toolName: 'Bash',
      toolUseId: 'child_1',
      parentToolUseId: 'from_last_turn',
    })
    expect(frames).toEqual([{ kind: 'toolDelta', index: 0, callId: 'child_1', name: 'Bash' }])
  })

  test('parentToolUseId 指向自己时不报', () => {
    const mapper = new TurnMapper()
    const frames = mapper.map({
      type: 'content_start',
      blockType: 'tool_use',
      toolName: 'Bash',
      toolUseId: 'tu_1',
      parentToolUseId: 'tu_1',
    })
    expect(frames).toEqual([{ kind: 'toolDelta', index: 0, callId: 'tu_1', name: 'Bash' }])
  })

  test('没有 parentToolUseId 的普通调用不受影响', () => {
    const mapper = new TurnMapper()
    expect(
      mapper.map({ type: 'content_start', blockType: 'tool_use', toolName: 'Bash', toolUseId: 'tu_1' }),
    ).toEqual([{ kind: 'toolDelta', index: 0, callId: 'tu_1', name: 'Bash' }])
  })
})

describe('TurnMapper 轮次状态', () => {
  test('压缩上下文时在最内层在跑的卡片上报一行', () => {
    const mapper = new TurnMapper()
    mapper.map({ type: 'content_start', blockType: 'tool_use', toolName: 'Task', toolUseId: 'tu_1' })
    expect(mapper.map({ type: 'status', state: 'compacting' })).toEqual([
      { kind: 'progress', callId: 'tu_1', message: '正在压缩上下文…' },
    ])
  })

  test('同一状态连着来只报一次', () => {
    const mapper = new TurnMapper()
    mapper.map({ type: 'content_start', blockType: 'tool_use', toolName: 'Task', toolUseId: 'tu_1' })
    mapper.map({ type: 'status', state: 'compacting' })
    expect(mapper.map({ type: 'status', state: 'compacting' })).toEqual([])
  })

  test('状态换出去再换回来会重新报', () => {
    const mapper = new TurnMapper()
    mapper.map({ type: 'content_start', blockType: 'tool_use', toolName: 'Task', toolUseId: 'tu_1' })
    mapper.map({ type: 'status', state: 'compacting' })
    mapper.map({ type: 'status', state: 'streaming' })
    expect(mapper.map({ type: 'status', state: 'compacting' })).toEqual([
      { kind: 'progress', callId: 'tu_1', message: '正在压缩上下文…' },
    ])
  })

  // P1-A-2：没有工具在跑时报轮次级的（callId=null）。压缩恰恰常发生在两次工具
  // 调用之间，此前那种情况直接丢掉，正是最需要它的时候什么都看不到。
  test('没有在跑的工具调用时报轮次级的', () => {
    const mapper = new TurnMapper()
    expect(mapper.map({ type: 'status', state: 'compacting' })).toEqual([
      { kind: 'progress', callId: null, message: '正在压缩上下文…' },
    ])
  })

  test('工具调用结束后回落到轮次级', () => {
    const mapper = new TurnMapper()
    mapper.map({ type: 'content_start', blockType: 'tool_use', toolName: 'Task', toolUseId: 'tu_1' })
    mapper.map({ type: 'tool_result', toolUseId: 'tu_1', content: 'ok', isError: false })
    expect(mapper.map({ type: 'status', state: 'compacting' })).toEqual([
      { kind: 'progress', callId: null, message: '正在压缩上下文…' },
    ])
  })

  test('轮次级那行压缩结束后要清掉', () => {
    const mapper = new TurnMapper()
    mapper.map({ type: 'status', state: 'compacting' })
    expect(mapper.map({ type: 'status', state: 'streaming' })).toEqual([
      { kind: 'progress', callId: null, message: '' },
    ])
  })

  test('挂在卡片上的那行不用清', () => {
    // 卡片自己会收尾，再补一帧空消息只会把卡片上那行也擦掉。
    const mapper = new TurnMapper()
    mapper.map({ type: 'content_start', blockType: 'tool_use', toolName: 'Task', toolUseId: 'tu_1' })
    mapper.map({ type: 'status', state: 'compacting' })
    expect(mapper.map({ type: 'status', state: 'streaming' })).toEqual([])
  })

  test('清帧只发一次', () => {
    const mapper = new TurnMapper()
    mapper.map({ type: 'status', state: 'compacting' })
    mapper.map({ type: 'status', state: 'streaming' })
    expect(mapper.map({ type: 'status', state: 'thinking' })).toEqual([])
  })

  // 平台自己就有更准的表达：审批卡、工具卡、正文流、run 生命周期。
  test('其余状态不报，避免与平台已有表达重复', () => {
    const mapper = new TurnMapper()
    mapper.map({ type: 'content_start', blockType: 'tool_use', toolName: 'Task', toolUseId: 'tu_1' })
    for (const state of ['idle', 'thinking', 'tool_executing', 'streaming', 'permission_pending']) {
      expect(mapper.map({ type: 'status', state } as never)).toEqual([])
    }
  })

  // teamWatcher 是按目录轮询后广播给所有会话的，与本轮无关。
  test('团队事件仍然丢弃', () => {
    const mapper = new TurnMapper()
    expect(mapper.map({ type: 'team_created', teamName: 't' })).toEqual([])
    expect(mapper.map({ type: 'team_update', teamName: 't', members: [] })).toEqual([])
    expect(mapper.map({ type: 'team_deleted', teamName: 't' })).toEqual([])
  })
})

describe('TurnMapper.hasOpenCalls', () => {
  test('工具从发起到出结果之间为真，其余时刻为假', () => {
    const mapper = new TurnMapper()
    expect(mapper.hasOpenCalls).toBe(false)

    mapper.map({ type: 'content_start', blockType: 'tool_use', toolName: 'Bash', toolUseId: 'tu_1' })
    expect(mapper.hasOpenCalls).toBe(true)

    mapper.map({ type: 'tool_result', toolUseId: 'tu_1', content: 'ok', isError: false })
    expect(mapper.hasOpenCalls).toBe(false)
  })

  test('模型自己在输出文本时不算有未完成的工具调用', () => {
    const mapper = new TurnMapper()
    mapper.map({ type: 'content_delta', text: '正在分析' })
    mapper.map({ type: 'thinking', text: '嗯' })
    expect(mapper.hasOpenCalls).toBe(false)
  })

  test('没走 content_start 的补发路径同样计入', () => {
    const mapper = new TurnMapper()
    mapper.map({
      type: 'tool_use_complete',
      toolUseId: 'tu_2',
      toolName: 'TaskOutput',
      input: { task_id: 'b2syh59b0', block: true },
    })
    expect(mapper.hasOpenCalls).toBe(true)
    mapper.map({ type: 'tool_result', toolUseId: 'tu_2', content: 'done', isError: false })
    expect(mapper.hasOpenCalls).toBe(false)
  })

  test('多个并发调用要全部收口才算完', () => {
    const mapper = new TurnMapper()
    mapper.map({ type: 'content_start', blockType: 'tool_use', toolName: 'Bash', toolUseId: 'tu_1' })
    mapper.map({ type: 'content_start', blockType: 'tool_use', toolName: 'Read', toolUseId: 'tu_2' })
    mapper.map({ type: 'tool_result', toolUseId: 'tu_1', content: 'ok', isError: false })
    expect(mapper.hasOpenCalls).toBe(true)
    mapper.map({ type: 'tool_result', toolUseId: 'tu_2', content: 'ok', isError: false })
    expect(mapper.hasOpenCalls).toBe(false)
  })
})
