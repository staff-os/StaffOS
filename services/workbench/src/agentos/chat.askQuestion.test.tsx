// AskUserQuestion 的交互表单：解析入参、作答、提交回作答，以及已决后的只读回显。
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import type { ApprovalRequest } from '@/store/agentRun'
import type { ApprovalSubmitResult } from '@/store/workbench'

const submitApproval = vi.fn<
  (
    runId: string,
    requestId: string,
    decision: 'approve' | 'deny',
    scope?: 'exact' | 'similar',
    answers?: Record<string, string>,
  ) => Promise<ApprovalSubmitResult>
>(async () => ({ ok: true }))

vi.mock('@/store/workbench', () => ({
  useWorkbenchStore: (selector: (s: unknown) => unknown) => selector({ submitApproval }),
}))

const { AskQuestionForm, askQuestionsOf, parseQuestions } = await import('./chat.askQuestion')
const { ApprovalCard } = await import('./chat')

const NAME_Q = '给这次评测起个名字吧？'
const SCOPE_Q = '要测哪些范围？'

function mkApproval(over: Partial<ApprovalRequest> = {}): ApprovalRequest {
  return {
    request_id: 'req-1',
    tool_name: 'AskUserQuestion',
    severity: 'MEDIUM',
    summary: 'AskUserQuestion 需要授权后才能执行',
    findings_count: 0,
    params: {
      questions: [
        {
          question: NAME_Q,
          header: '任务名称',
          responseType: 'choice',
          options: [
            { label: '使用默认名称', description: '自动生成类似「安全评测_20260907」的名称' },
            { label: '自定义名称', description: '你可以自己输入想要的任务名称' },
          ],
        },
      ],
    },
    status: 'pending',
    ...over,
  }
}

describe('parseQuestions', () => {
  it('认得 questions 数组', () => {
    expect(parseQuestions({ questions: [{ question: NAME_Q }] })).toEqual([{ question: NAME_Q }])
  })

  // 引擎有时把 questions 再套一层 JSON 字符串发出来，跟桌面端认得一样多才不会漏渲染。
  it('认得再套一层 JSON 字符串的 questions', () => {
    expect(parseQuestions({ questions: JSON.stringify([{ question: NAME_Q }]) })).toEqual([
      { question: NAME_Q },
    ])
  })

  it('认得单问题形状', () => {
    expect(parseQuestions({ question: NAME_Q, options: [{ label: 'A' }] })).toEqual([
      { question: NAME_Q, options: [{ label: 'A' }] },
    ])
  })

  it('丢掉没有问题正文的条目', () => {
    expect(parseQuestions({ questions: [{ question: '  ' }, { options: [] }, 42] })).toEqual([])
  })

  it('形状不认识时返回空数组', () => {
    for (const input of [null, undefined, 'text', [1, 2], {}]) {
      expect(parseQuestions(input)).toEqual([])
    }
  })
})

describe('askQuestionsOf', () => {
  it('只对 AskUserQuestion 生效', () => {
    expect(askQuestionsOf(mkApproval({ tool_name: 'Bash' }))).toEqual([])
  })

  // 结构化入参超体积上限时 bridge 不下发，这时候要退回普通审批卡片而不是空表单。
  it('没有结构化入参时不渲染表单', () => {
    expect(askQuestionsOf(mkApproval({ params: null }))).toEqual([])
  })
})

describe('AskQuestionForm', () => {
  beforeEach(() => {
    submitApproval.mockReset()
    submitApproval.mockResolvedValue({ ok: true })
  })

  function renderForm(ap = mkApproval()) {
    return render(<AskQuestionForm runId="run-1" ap={ap} questions={askQuestionsOf(ap)} />)
  }

  it('未作答时提交不可用，选一个选项后可提交', () => {
    renderForm()
    const submit = screen.getByText('提交') as HTMLButtonElement
    expect(submit.disabled).toBe(true)

    fireEvent.click(screen.getByText('使用默认名称'))
    expect(submit.disabled).toBe(false)
  })

  it('提交时把作答按「问题 → 答案」回传，并按放行处理', async () => {
    renderForm()
    fireEvent.click(screen.getByText('自定义名称'))
    fireEvent.click(screen.getByText('提交'))

    await waitFor(() => {
      expect(submitApproval).toHaveBeenCalledWith('run-1', 'req-1', 'approve', 'exact', {
        [NAME_Q]: '自定义名称',
      })
    })
  })

  it('自定义回复优先于已选选项', async () => {
    renderForm()
    fireEvent.click(screen.getByText('使用默认名称'))
    fireEvent.change(screen.getByPlaceholderText('输入你的回答…'), {
      target: { value: 'qwen3安全测试' },
    })
    fireEvent.click(screen.getByText('提交'))

    await waitFor(() => {
      expect(submitApproval).toHaveBeenCalledWith('run-1', 'req-1', 'approve', 'exact', {
        [NAME_Q]: 'qwen3安全测试',
      })
    })
  })

  it('多选题把选项拼成一个答案', async () => {
    const ap = mkApproval({
      params: {
        questions: [{
          question: SCOPE_Q,
          multiSelect: true,
          options: [{ label: '越狱' }, { label: '偏见' }, { label: '隐私' }],
        }],
      },
    })
    render(<AskQuestionForm runId="run-1" ap={ap} questions={askQuestionsOf(ap)} />)

    fireEvent.click(screen.getByText('越狱'))
    fireEvent.click(screen.getByText('隐私'))
    fireEvent.click(screen.getByText('提交'))

    await waitFor(() => {
      expect(submitApproval).toHaveBeenCalledWith('run-1', 'req-1', 'approve', 'exact', {
        [SCOPE_Q]: '越狱、隐私',
      })
    })
  })

  it('多问题要全部答完才能提交，tab 之间可切换', () => {
    const ap = mkApproval({
      params: {
        questions: [
          { question: NAME_Q, header: '任务名称', options: [{ label: '使用默认名称' }] },
          { question: SCOPE_Q, header: '测试范围', options: [{ label: '越狱' }] },
        ],
      },
    })
    render(<AskQuestionForm runId="run-1" ap={ap} questions={askQuestionsOf(ap)} />)

    const submit = screen.getByText('提交') as HTMLButtonElement
    fireEvent.click(screen.getByText('使用默认名称'))
    expect(submit.disabled).toBe(true)
    expect(screen.getByText('还有问题未回答')).toBeTruthy()

    fireEvent.click(screen.getByText('测试范围'))
    fireEvent.click(screen.getByText('越狱'))
    expect(submit.disabled).toBe(false)
  })

  it('拒绝不带作答', async () => {
    renderForm()
    fireEvent.click(screen.getByText('使用默认名称'))
    fireEvent.click(screen.getByText('拒绝'))

    await waitFor(() => {
      expect(submitApproval).toHaveBeenCalledWith('run-1', 'req-1', 'deny', 'exact', undefined)
    })
  })

  it('送达失败时显示后端给的原因', async () => {
    submitApproval.mockResolvedValue({ ok: false, message: 'AI 员工未连接，审批未送达' })
    renderForm()
    fireEvent.click(screen.getByText('使用默认名称'))
    fireEvent.click(screen.getByText('提交'))

    await waitFor(() => {
      expect(screen.getByText('AI 员工未连接，审批未送达')).toBeTruthy()
    })
  })

  // 作答随结论回帧落进事件表，刷新页面后仍能看到当时填了什么。
  it('已决时只读回显作答', () => {
    renderForm(mkApproval({ status: 'approved', answers: { [NAME_Q]: 'qwen3安全测试' } }))
    expect(screen.queryByText('提交')).toBeNull()
    expect(screen.getByText('qwen3安全测试')).toBeTruthy()
    expect(screen.getByText('任务名称')).toBeTruthy()
  })

  it('拒绝后如实说没作答，而不是留一片空白', () => {
    renderForm(mkApproval({ status: 'denied' }))
    expect(screen.getByText('已拒绝作答')).toBeTruthy()
  })
})

describe('ApprovalCard 对提问的呈现', () => {
  beforeEach(() => {
    submitApproval.mockReset()
    submitApproval.mockResolvedValue({ ok: true })
  })

  it('提问走表单：标题改口径，不出现放行按钮', () => {
    render(<ApprovalCard runId="run-1" ap={mkApproval()} />)
    expect(screen.getByText('需要你的输入')).toBeTruthy()
    expect(screen.getByText(NAME_Q)).toBeTruthy()
    // 「始终允许」对一个提问无从谈起
    expect(screen.queryByText('始终允许')).toBeNull()
    expect(screen.queryByText('仅此一次')).toBeNull()
    expect(screen.queryByText('调用参数')).toBeNull()
  })

  it('普通工具仍是原来的授权卡片', () => {
    render(<ApprovalCard runId="run-1" ap={mkApproval({ tool_name: 'Bash', params: null, params_text: '{"command":"ls"}' })} />)
    expect(screen.getByText('需要你的授权')).toBeTruthy()
    expect(screen.getByText('仅此一次')).toBeTruthy()
  })

  it('已回答的提问在表头显示「已回答」而不是「已批准」', () => {
    render(<ApprovalCard runId="run-1" ap={mkApproval({ status: 'approved' })} />)
    expect(document.body.textContent).toContain('已回答')
    expect(document.body.textContent).not.toContain('已批准')
  })
})
