// llmProviders.ts — provider 常量，精简移植自 portal src/utils/llmProviders.ts。
// SYNC: 与 portal 的同名文件保持一致（新增 provider 时两处同步）。
export interface ModelItem {
  id: string
  name?: string
}

// MiniMax 只保留 OpenAI 兼容的那条（minimax-openai）。minimax-anthropic 指向同一家
// 供应商的另一种协议，已从新配置入口下线，但 slug 与后端协议映射都保留：存量组织
// 里配过它的记录仍要能正常显示、调用、删除。
export const PROVIDERS = [
  'minimax-openai', 'openai', 'anthropic',
  'gemini', 'openrouter', 'codex', 'aliyun-bailian', 'deepseek',
] as const

export const PROVIDER_LABELS: Record<string, string> = {
  codex: 'Codex CLI',
  openai: 'OpenAI',
  anthropic: 'Anthropic',
  gemini: 'Google Gemini',
  openrouter: 'OpenRouter',
  'minimax-openai': 'MiniMax',
  // 已下线，仅供存量配置显示
  'minimax-anthropic': 'MiniMax-Anthropic (CN)',
  'aliyun-bailian': '阿里云百炼 (CN)',
  deepseek: 'DeepSeek',
}

/** 品牌色 + 一句话说明，供 ProviderIcon 与供应商卡片使用。 */
export const PROVIDER_BRAND: Record<string, { color: string; blurb: string }> = {
  codex: { color: '#111827', blurb: '实例内本地登录' },
  openai: { color: '#111827', blurb: 'GPT 系列' },
  anthropic: { color: '#d97757', blurb: 'Claude 系列' },
  gemini: { color: '#4285f4', blurb: 'Gemini 系列' },
  openrouter: { color: '#6467f2', blurb: '聚合多家模型' },
  'minimax-openai': { color: '#e8474b', blurb: 'MiniMax 系列（OpenAI 协议）' },
  'minimax-anthropic': { color: '#e8474b', blurb: 'Anthropic 协议接入（已下线）' },
  'aliyun-bailian': { color: '#615ced', blurb: '通义千问系列' },
  deepseek: { color: '#4d6bfe', blurb: 'DeepSeek 系列' },
}

export const PROVIDER_DEFAULT_URLS: Record<string, string> = {
  codex: '',
  openai: 'https://api.openai.com/v1',
  anthropic: 'https://api.anthropic.com',
  gemini: 'https://generativelanguage.googleapis.com/v1',
  openrouter: 'https://openrouter.ai/api/v1',
  'minimax-openai': 'https://api.minimaxi.com/v1',
  'minimax-anthropic': 'https://api.minimaxi.com/anthropic',
  'aliyun-bailian': 'https://dashscope.aliyuncs.com/compatible-mode/v1',
  deepseek: 'https://api.deepseek.com/v1',
}

export const ALL_KNOWN_PROVIDERS: Set<string> = new Set([...PROVIDERS])

export const isCodexProvider = (provider: string) => provider === 'codex'

// SYNC: 与 services/backend/app/services/codex_provider.py CODEX_MODELS[0] 保持同步
export const DEFAULT_CODEX_MODEL: ModelItem = { id: 'gpt-5.4', name: 'gpt-5.4' }

export function defaultModelsForProvider(provider: string): ModelItem[] {
  return isCodexProvider(provider) ? [{ ...DEFAULT_CODEX_MODEL }] : []
}

export function stripProtocol(url: string): string {
  return url.replace(/^https?:\/\//, '')
}
