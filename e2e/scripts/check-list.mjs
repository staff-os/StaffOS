// 不起环境的静态检查（npm run check 的一部分，CI 的 e2e static job 也跑它）：
// 1. 用例能被 Playwright 收集到：总数为 0 说明 testDir、grep 或语法出了问题
// 2. 至少有一条可执行（非 fixme/skip）的 @smoke 用例，冒烟集不能被整体跳空
// 3. 隔离中的用例（@quarantine）必须带 quarantine 注解，写明负责人和到期日，
//    格式：{ type: 'quarantine', description: 'owner=@someone until=YYYY-MM-DD 原因' }，过期即失败

import { spawnSync } from 'node:child_process'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const e2eDir = resolve(dirname(fileURLToPath(import.meta.url)), '..')

const res = spawnSync('npx', ['playwright', 'test', '--list', '--reporter=json'], {
  cwd: e2eDir,
  // 列出全部用例，包括默认被排除的标签
  env: { ...process.env, E2E_INCLUDE_TAGS: '@external-model,@k8s,@sso,@quarantine' },
  encoding: 'utf8',
  shell: process.platform === 'win32',
  maxBuffer: 64 * 1024 * 1024,
})
if (res.status !== 0) {
  console.error(res.stdout, res.stderr)
  console.error('playwright test --list 失败')
  process.exit(1)
}

const report = JSON.parse(res.stdout)
const tests = []
function walk(suite) {
  for (const spec of suite.specs ?? []) {
    for (const t of spec.tests) {
      tests.push({
        title: spec.title,
        file: spec.file,
        // JSON 报告里的标签不带 @，这里补回来与源码写法一致
        tags: (spec.tags ?? []).map((tag) => (tag.startsWith('@') ? tag : `@${tag}`)),
        annotations: t.annotations ?? [],
        expectedStatus: t.expectedStatus,
      })
    }
  }
  for (const child of suite.suites ?? []) walk(child)
}
for (const suite of report.suites ?? []) walk(suite)

const errors = [...(report.errors ?? []).map((e) => e.message ?? String(e))]

if (tests.length === 0) errors.push('一条用例都没有收集到')

const runnableSmoke = tests.filter((t) => t.tags.includes('@smoke') && t.expectedStatus !== 'skipped')
if (runnableSmoke.length === 0) errors.push('没有可执行的 @smoke 用例')

const today = new Date().toISOString().slice(0, 10)
for (const t of tests.filter((x) => x.tags.includes('@quarantine'))) {
  const note = t.annotations.find((a) => a.type === 'quarantine')
  const owner = note?.description?.match(/owner=(\S+)/)?.[1]
  const until = note?.description?.match(/until=(\d{4}-\d{2}-\d{2})/)?.[1]
  const where = `${t.file} › ${t.title}`
  if (!owner || !until) {
    errors.push(`${where}：@quarantine 缺少 quarantine 注解的 owner= 或 until=`)
  } else if (until < today) {
    errors.push(`${where}：隔离已于 ${until} 到期（负责人 ${owner}），修复或删除该用例`)
  }
}

const skipped = tests.filter((t) => t.expectedStatus === 'skipped').length
console.log(`用例 ${tests.length} 条，可执行的 @smoke ${runnableSmoke.length} 条，fixme/skip ${skipped} 条`)
if (errors.length > 0) {
  for (const e of errors) console.error(`- ${e}`)
  process.exit(1)
}
