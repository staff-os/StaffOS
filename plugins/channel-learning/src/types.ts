export interface LearningAccountConfig {
  enabled?: boolean;
  callbackBaseUrl?: string;
  instanceId?: string;
}

export interface ResolvedLearningAccount {
  accountId: string;
  enabled: boolean;
  configured: boolean;
  callbackBaseUrl: string;
  instanceId: string;
}

export interface LearningTask {
  mode: "learn" | "create" | "forget";
  task_id: string;
  skill_slug?: string;
  skill_content?: string;
  /** @deprecated 后端过渡期仍双写的旧键，插件铺开后随后端一起删。 */
  gene_content?: string;
  learning?: {
    objectives?: string[];
    scenarios?: Array<{
      prompt: string;
      context?: string;
      expected_focus?: string[];
    }>;
  };
  creation_prompt?: string;
  /** When true, Agent must deep-learn and produce a complete SKILL.md with YAML frontmatter. */
  force_deep_learn?: boolean;
  /** Reference metadata for the Agent to generate proper frontmatter. */
  skill_meta?: {
    name?: string;
    description?: string;
    category?: string;
  };
  /** @deprecated 后端过渡期仍双写的旧键，插件铺开后随后端一起删。 */
  gene_meta?: {
    name?: string;
    description?: string;
    category?: string;
  };
  /** Agent's personalized learning output (forget mode only). */
  learning_output?: string;
  /** How many times the skill has been used (forget mode only). */
  usage_count?: number;
  callback_url: string;
}

export interface LearningResult {
  task_id: string;
  instance_id: string;
  mode: "learn" | "create" | "forget";
  decision:
    | "direct_install" | "learned" | "failed" | "created"
    | "forgotten" | "simplified" | "forget_failed";
  content?: string;
  self_eval?: number;
  meta?: {
    skill_name?: string;
    skill_slug?: string;
    skill_description?: string;
    suggested_tags?: string[];
    suggested_category?: string;
    icon?: string;
  };
  reason?: string;
}
