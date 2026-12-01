// orgTreeUtils.ts — 机构树的共享处理，机构页与用户页都用
// 单独成文件是为了不让两个懒加载页面互相 import 而合并成一个 chunk。
import type { OrganizationNode } from './api'

export interface OrgOption {
  value: string
  label: string
  depth: number
}

/**
 * 树拍平成下拉/勾选列表，`depth` 由调用方决定怎么体现缩进。
 * `exclude` 会连同整棵子树一起摘掉 —— 移动机构时用来防止挂到自己子孙下。
 */
export function flattenOrgOptions(
  nodes: OrganizationNode[], depth = 0, exclude?: string,
): OrgOption[] {
  return nodes.flatMap((n) => {
    if (n.id === exclude) return []
    return [
      { value: n.id, label: n.name, depth },
      ...flattenOrgOptions(n.children, depth + 1, exclude),
    ]
  })
}

/** Select 只认 `{value,label}`，用全角空格把层级压进 label 里。 */
export function toSelectOptions(options: OrgOption[]): { value: string; label: string }[] {
  return options.map((o) => ({ value: o.value, label: `${'　'.repeat(o.depth)}${o.label}` }))
}

export function findOrgNode(nodes: OrganizationNode[], id: string): OrganizationNode | null {
  for (const n of nodes) {
    if (n.id === id) return n
    const hit = findOrgNode(n.children, id)
    if (hit) return hit
  }
  return null
}

export function collectOrgIds(nodes: OrganizationNode[]): string[] {
  return nodes.flatMap((n) => [n.id, ...collectOrgIds(n.children)])
}
