// 旅程 2-5：新建数字员工、对话、工具审批、删除。
//
// 这几条需要共享宿主引擎（QwenPaw 镜像）在 compose 里跑起来，并经隧道连回后端。
// CI 能否拿到版本固定的引擎镜像尚未确定（docs/代码质量保障方案.md 第 9 节第 7 项），
// 页面上的具体交互也待产品确认（第 9 节第 6 项），所以先登记为 fixme：
// 报告里显示为跳过并带上原因，确定后逐条实现并去掉 fixme。
// 实现时用 E2E_WITH_ENGINE=1 让 scripts/run.mjs 启动共享宿主。

import { test } from './support/fixtures'

const pending = {
  type: 'fixme',
  description: '待确认 CI 可用的引擎镜像与页面交互，见 docs/代码质量保障方案.md 第 9 节第 6、7 项',
}

test.fixme('新建数字员工实例，状态变为运行中', { tag: '@smoke', annotation: pending }, async () => {
  // 页面上新建实例，用 api 轮询状态；cleanup 登记删除
})

test.fixme('与数字员工对话：mock 模型回复以流式出现，刷新后对话记录仍在', { tag: '@smoke', annotation: pending }, async () => {
  // 发送「你好」，断言页面出现「E2E-REPLY: 你好」，刷新后仍在
})

test.fixme('触发需要审批的工具调用，批准后看到工具结果', { tag: '@smoke', annotation: pending }, async () => {
  // 消息带 [e2e-tool:<工具名>] 让 mock 模型发起调用；在审批面板批准，断言出现 E2E-TOOL-RESULT
})

test.fixme('删除实例：列表中消失，接口确认是软删除', { annotation: pending }, async () => {
  // 页面上删除，断言列表消失；再用 api 确认 deleted_at 有值
})
