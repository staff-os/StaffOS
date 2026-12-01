// 固化 AGENTS.md「禁止使用 emoji，图标统一使用 lucide-react」：
// 字符串、模板字符串与 JSX 文本中出现 emoji 或被当作图标的符号字符即报错。
// 字符区段与 scripts/check_repo_rules.py 保持一致。
const EMOJI_RE = /[\u{1F000}-\u{1FAFF}\u{2600}-\u{27BF}\u{2B00}-\u{2BFF}\u{FE0F}]/u

/** @type {import('eslint').Rule.RuleModule} */
export default {
  meta: {
    type: 'problem',
    docs: { description: '禁止在字符串与 JSX 文本中使用 emoji 和符号图标' },
    schema: [],
    messages: {
      emoji: '禁止使用 emoji / 符号图标（{{chars}}），请改用 lucide-react 图标组件或纯文本',
    },
  },
  create(context) {
    function check(node, text) {
      if (typeof text !== 'string') return
      const found = text.match(new RegExp(EMOJI_RE.source, 'gu'))
      if (found) context.report({ node, messageId: 'emoji', data: { chars: found.join('') } })
    }
    return {
      Literal: (node) => check(node, node.value),
      TemplateElement: (node) => check(node, node.value.cooked),
      JSXText: (node) => check(node, node.value),
    }
  },
}
