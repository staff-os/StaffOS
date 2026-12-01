// 审批卡片的展开/折叠：待办必须完整展开，有结论后自动折叠成一行；
// 以及决策送达失败时把后端给的原因原样显示出来。
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import type { ApprovalRequest } from '@/store/agentRun'
import type { ApprovalSubmitResult } from '@/store/workbench'

const submitApproval = vi.fn<() => Promise<ApprovalSubmitResult>>(async () => ({ ok: true }))

vi.mock('@/store/workbench', () => ({
  useWorkbenchStore: (selector: (s: unknown) => unknown) => selector({ submitApproval }),
}))

const { ApprovalCard } = await import('./chat')

function mkApproval(over: Partial<ApprovalRequest> = {}): ApprovalRequest {
  return {
    request_id: 'req-1',
    tool_name: 'Read',
    severity: 'INFO',
    summary: 'Approval Required — governance reason',
    findings_count: 1,
    params_text: '{"file_path": "/root/BOOTSTRAP.md"}',
    status: 'pending',
    ...over,
  }
}

describe('ApprovalCard', () => {
  beforeEach(() => {
    submitApproval.mockReset()
    submitApproval.mockResolvedValue({ ok: true })
  })

  it('待办时展开摘要与参数，并给出决策按钮', () => {
    render(<ApprovalCard runId="run-1" ap={mkApproval()} />)
    expect(screen.getByText(/governance reason/)).toBeTruthy()
    expect(screen.getByText('调用参数')).toBeTruthy()
    expect(screen.getByText('仅此一次')).toBeTruthy()
  })

  it('已批准时折叠详情，结论上移到表头，按钮行消失', () => {
    render(<ApprovalCard runId="run-1" ap={mkApproval({ status: 'approved', scope: 'similar' })} />)
    expect(screen.queryByText(/governance reason/)).toBeNull()
    expect(screen.queryByText('调用参数')).toBeNull()
    expect(screen.queryByText('仅此一次')).toBeNull()
    expect(document.body.textContent).toContain('已批准（同类已放行）')
  })

  it('决策落地后由展开自动切换为折叠', () => {
    const { rerender } = render(<ApprovalCard runId="run-1" ap={mkApproval()} />)
    expect(screen.getByText(/governance reason/)).toBeTruthy()

    rerender(<ApprovalCard runId="run-1" ap={mkApproval({ status: 'approved' })} />)
    expect(screen.queryByText(/governance reason/)).toBeNull()
  })

  it('折叠后点表头可展开回看', () => {
    render(<ApprovalCard runId="run-1" ap={mkApproval({ status: 'denied' })} />)
    expect(screen.queryByText(/governance reason/)).toBeNull()

    fireEvent.click(screen.getByText('需要你的授权'))
    expect(screen.getByText(/governance reason/)).toBeTruthy()
    expect(screen.getByText('调用参数')).toBeTruthy()
  })

  it('送达失败时显示后端给的具体原因，而不是笼统的重试提示', async () => {
    submitApproval.mockResolvedValue({ ok: false, message: 'AI 员工未连接，审批未送达' })
    render(<ApprovalCard runId="run-1" ap={mkApproval()} />)

    fireEvent.click(screen.getByText('仅此一次'))
    await waitFor(() => {
      expect(screen.getByText('AI 员工未连接，审批未送达')).toBeTruthy()
    })
  })

  it('后端没给原因时回落到通用重试提示', async () => {
    submitApproval.mockResolvedValue({ ok: false })
    render(<ApprovalCard runId="run-1" ap={mkApproval()} />)

    fireEvent.click(screen.getByText('拒绝'))
    await waitFor(() => {
      expect(screen.getByText('决策未送达，请重试')).toBeTruthy()
    })
  })
})
