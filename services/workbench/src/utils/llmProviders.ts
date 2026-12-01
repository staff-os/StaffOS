// SYNC: 与 @/agentos/newAgent/llmProviders 保持一致。
// MiniMax 只保留 OpenAI 兼容的那条；minimax-anthropic 已从新配置入口下线，
// slug 与标签保留，供存量配置显示。
export const PROVIDERS = ['minimax-openai', 'openai', 'anthropic', 'gemini', 'openrouter', 'codex', 'aliyun-bailian', 'deepseek'] as const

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
