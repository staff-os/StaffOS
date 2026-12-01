import { describe, expect, it } from 'vitest'

import enUS from './locales/en-US'
import zhCN from './locales/zh-CN'

type Tree = { [key: string]: string | Tree }

function flattenKeys(tree: Tree, prefix = ''): string[] {
  return Object.entries(tree).flatMap(([key, value]) => {
    const path = prefix ? `${prefix}.${key}` : key
    return typeof value === 'string' ? [path] : flattenKeys(value, path)
  })
}

describe('i18n locales', () => {
  it('中英文词条的键集合一致', () => {
    const zh = new Set(flattenKeys(zhCN as Tree))
    const en = new Set(flattenKeys(enUS as Tree))
    expect(zh.size).toBeGreaterThan(100)
    const missingInEn = [...zh].filter((k) => !en.has(k)).sort()
    const missingInZh = [...en].filter((k) => !zh.has(k)).sort()
    expect({ missingInEn, missingInZh }).toEqual({ missingInEn: [], missingInZh: [] })
  })

  it('词条值不为空', () => {
    for (const [name, tree] of [['zh-CN', zhCN], ['en-US', enUS]] as const) {
      const empty = flattenKeys(tree as Tree).filter((path) => {
        const value = path.split('.').reduce<unknown>((node, key) => (node as Tree)[key], tree)
        return typeof value === 'string' && value.trim() === ''
      })
      expect({ locale: name, empty }).toEqual({ locale: name, empty: [] })
    }
  })
})
