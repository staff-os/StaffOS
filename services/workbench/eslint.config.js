import js from '@eslint/js'
import comments from '@eslint-community/eslint-plugin-eslint-comments/configs'
import { defineConfig } from 'eslint/config'
import reactHooks from 'eslint-plugin-react-hooks'
import globals from 'globals'
import tseslint from 'typescript-eslint'

import noEmoji from './eslint-rules/no-emoji.js'

// 存量违规记录在 eslint-suppressions.json（eslint --suppress-all 生成）。
// 修好后用 npm run lint:prune 删掉对应条目；文件里留有已不存在的条目时 lint 会失败，基线只减不增。
export default defineConfig(
  { ignores: ['dist/**', 'node_modules/**', 'eslint-rules/**'] },
  {
    files: ['src/**/*.{ts,tsx}'],
    extends: [js.configs.recommended, tseslint.configs.recommended],
    languageOptions: {
      ecmaVersion: 2022,
      globals: globals.browser,
    },
    plugins: {
      'react-hooks': reactHooks,
      staffos: { rules: { 'no-emoji': noEmoji } },
    },
    rules: {
      // 只取 hooks 的两条基础规则；React Compiler 系列规则存量过大，暂不引入
      'react-hooks/rules-of-hooks': 'error',
      'react-hooks/exhaustive-deps': 'warn',
      'staffos/no-emoji': 'error',
      // 中文界面文案里的全角空格是排版需要
      'no-irregular-whitespace': ['error', { skipJSXText: true }],
    },
  },
  {
    // 任何 eslint-disable 都必须写明理由：// eslint-disable-next-line <rule> -- <理由>
    files: ['src/**/*.{ts,tsx}'],
    extends: [comments.recommended],
    rules: {
      '@eslint-community/eslint-comments/require-description': ['error', { ignore: [] }],
    },
  },
  {
    // 组件里不直接发请求：统一走 src/lib/api.ts 或各模块的 *Api.ts / api.ts
    files: ['src/**/*.tsx'],
    rules: {
      'no-restricted-globals': [
        'error',
        { name: 'fetch', message: '组件中不要直接调用 fetch，请通过 API client（src/lib/api.ts 或模块的 api.ts）发请求' },
      ],
      'no-restricted-properties': [
        'error',
        { object: 'window', property: 'fetch', message: '组件中不要直接调用 fetch，请通过 API client 发请求' },
      ],
    },
  },
)
