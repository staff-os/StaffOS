var __defProp = Object.defineProperty;
var __getOwnPropDesc = Object.getOwnPropertyDescriptor;
var __getOwnPropNames = Object.getOwnPropertyNames;
var __hasOwnProp = Object.prototype.hasOwnProperty;
var __export = (target, all) => {
  for (var name in all)
    __defProp(target, name, { get: all[name], enumerable: true });
};
var __copyProps = (to, from, except, desc) => {
  if (from && typeof from === "object" || typeof from === "function") {
    for (let key of __getOwnPropNames(from))
      if (!__hasOwnProp.call(to, key) && key !== except)
        __defProp(to, key, { get: () => from[key], enumerable: !(desc = __getOwnPropDesc(from, key)) || desc.enumerable });
  }
  return to;
};
var __toCommonJS = (mod) => __copyProps(__defProp({}, "__esModule", { value: true }), mod);

// index.ts
var index_exports = {};
__export(index_exports, {
  default: () => index_default
});
module.exports = __toCommonJS(index_exports);
var import_plugin_sdk = require("openclaw/plugin-sdk");

// src/runtime.ts
var _runtime = null;
function setLearningRuntime(runtime) {
  _runtime = runtime;
}
function getLearningRuntime() {
  if (!_runtime) {
    throw new Error("Learning runtime not initialized");
  }
  return _runtime;
}

// src/channel.ts
var CHANNEL_KEY = "learning";
var DEFAULT_ACCOUNT_ID = "default";
var pendingTasks = /* @__PURE__ */ new Map();
function getChannelSection(cfg) {
  return cfg.channels?.[CHANNEL_KEY];
}
function resolveAccount(cfg, accountId) {
  const section = getChannelSection(cfg);
  const accounts = section?.accounts ?? {};
  const id = accountId ?? DEFAULT_ACCOUNT_ID;
  const raw = accounts[id];
  if (!raw) {
    return {
      accountId: id,
      enabled: false,
      configured: false,
      callbackBaseUrl: "",
      instanceId: ""
    };
  }
  return {
    accountId: id,
    enabled: raw.enabled !== false,
    configured: Boolean(raw.callbackBaseUrl),
    callbackBaseUrl: raw.callbackBaseUrl ?? "",
    instanceId: raw.instanceId ?? ""
  };
}
function injectLearningTask(task) {
  pendingTasks.set(task.task_id, task);
}
async function sendCallback(callbackUrl, result) {
  try {
    const resp = await fetch(callbackUrl, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(result)
    });
    if (!resp.ok) {
      console.error(`Learning callback failed: ${resp.status} ${resp.statusText}`);
    }
  } catch (err) {
    console.error("Learning callback error:", err);
  }
}
var learningPlugin = {
  id: CHANNEL_KEY,
  meta: {
    id: CHANNEL_KEY,
    label: "Learning",
    selectionLabel: "Learning",
    docsPath: "/channels/learning",
    blurb: "StaffOS channel for skill learning and creation.",
    aliases: ["learn"]
  },
  capabilities: {
    chatTypes: ["direct"]
  },
  config: {
    listAccountIds: (cfg) => {
      const section = getChannelSection(cfg);
      return Object.keys(section?.accounts ?? {});
    },
    resolveAccount: (cfg, accountId) => resolveAccount(cfg, accountId),
    isConfigured: (account) => account.configured,
    isEnabled: (account) => account.enabled,
    describeAccount: (account) => ({
      accountId: account.accountId,
      enabled: account.enabled,
      configured: account.configured
    })
  },
  outbound: {
    deliveryMode: "direct",
    sendText: async ({ cfg, to, text, accountId }) => {
      const account = resolveAccount(cfg, accountId);
      const taskIdMatch = text.match(/\[task:([^\]]+)\]/);
      const taskId = taskIdMatch?.[1] || to;
      const task = pendingTasks.get(taskId);
      if (!task) {
        console.warn(`No pending task found for: ${taskId}`);
        const messageId2 = `learn-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
        return { channel: CHANNEL_KEY, messageId: messageId2 };
      }
      let result;
      try {
        result = JSON.parse(text);
      } catch {
        const fallbackDecision = task.mode === "learn" ? "learned" : task.mode === "create" ? "created" : "forgotten";
        result = {
          task_id: task.task_id,
          instance_id: account.instanceId,
          mode: task.mode,
          decision: fallbackDecision,
          content: text,
          reason: "Agent provided raw text response"
        };
      }
      result.task_id = task.task_id;
      result.instance_id = account.instanceId;
      await sendCallback(task.callback_url, result);
      pendingTasks.delete(taskId);
      getLearningRuntime().channel.activity.record({
        channel: CHANNEL_KEY,
        accountId: account.accountId,
        direction: "outbound"
      });
      const messageId = `learn-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
      return { channel: CHANNEL_KEY, messageId };
    }
  },
  agentPrompt: {
    messageToolHints: () => [
      `Use "send -t learning -to \\"task:{task_id}\\" -m \\"JSON result\\"" to submit learning/creation results.`
    ]
  },
  status: {
    buildAccountSnapshot: ({ account }) => ({
      accountId: account.accountId,
      enabled: account.enabled,
      configured: account.configured
    })
  }
};
function handleWebhook(body) {
  injectLearningTask(body);
  const runtime = getLearningRuntime();
  const taskPrompt = body.mode === "learn" ? buildLearnPrompt(body) : body.mode === "forget" ? buildForgetPrompt(body) : buildCreatePrompt(body);
  runtime.channel.messages.inject({
    channel: CHANNEL_KEY,
    accountId: DEFAULT_ACCOUNT_ID,
    messages: [
      {
        id: `task-${body.task_id}`,
        direction: "inbound",
        from: "system",
        text: taskPrompt,
        timestamp: /* @__PURE__ */ new Date()
      }
    ]
  });
  return { ok: true };
}
function skillContent(task) {
  return task.skill_content ?? task.gene_content ?? "";
}
function buildLearnPrompt(task) {
  if (task.force_deep_learn) {
    return buildForceDeepLearnPrompt(task);
  }
  let prompt = `[Skill Learning Task] task_id: ${task.task_id}

`;
  prompt += `You are asked to learn the skill "${task.skill_slug}".

`;
  prompt += `Skill content:
\`\`\`
${skillContent(task)}
\`\`\`

`;
  if (task.learning) {
    if (task.learning.objectives?.length) {
      prompt += `Learning objectives:
${task.learning.objectives.map((o) => `- ${o}`).join("\n")}

`;
    }
    if (task.learning.scenarios?.length) {
      prompt += `Practice scenarios:
`;
      for (const s of task.learning.scenarios) {
        prompt += `- Scenario: ${s.prompt}
  Context: ${s.context || "N/A"}
  Focus: ${(s.expected_focus || []).join(", ")}
`;
      }
      prompt += "\n";
    }
  }
  prompt += `Decide:
`;
  prompt += `1. "direct_install" - if the content is simple and you already understand it well
`;
  prompt += `2. "learned" - if you processed and personalized the content (include your personalized SKILL.md)
`;
  prompt += `3. "failed" - if you cannot learn this content

`;
  prompt += `Respond with JSON: { "decision": "...", "content": "personalized SKILL.md if learned", "self_eval": 0.0-1.0, "reason": "..." }
`;
  prompt += `Send your response via: send -t learning -to "task:${task.task_id}" -m "your JSON"`;
  return prompt;
}
function buildForceDeepLearnPrompt(task) {
  const meta = task.skill_meta ?? task.gene_meta;
  let prompt = `[Skill Deep Learning Task - Frontmatter Required] task_id: ${task.task_id}

`;
  prompt += `You MUST deep-learn the skill "${task.skill_slug}" and produce a complete SKILL.md.

`;
  prompt += `This skill is missing YAML frontmatter. You must study the content, internalize it, `;
  prompt += `and output a complete SKILL.md that includes proper YAML frontmatter.

`;
  prompt += `Original skill content:
\`\`\`
${skillContent(task)}
\`\`\`

`;
  if (meta) {
    prompt += `Reference metadata (use to generate frontmatter):
`;
    if (meta.name) prompt += `- Name: ${meta.name}
`;
    if (meta.description) prompt += `- Description: ${meta.description}
`;
    if (meta.category) prompt += `- Category: ${meta.category}
`;
    prompt += `
`;
  }
  if (task.learning) {
    if (task.learning.objectives?.length) {
      prompt += `Learning objectives:
${task.learning.objectives.map((o) => `- ${o}`).join("\n")}

`;
    }
    if (task.learning.scenarios?.length) {
      prompt += `Practice scenarios:
`;
      for (const s of task.learning.scenarios) {
        prompt += `- Scenario: ${s.prompt}
  Context: ${s.context || "N/A"}
  Focus: ${(s.expected_focus || []).join(", ")}
`;
      }
      prompt += "\n";
    }
  }
  prompt += `IMPORTANT: You CANNOT choose "direct_install". You must deep-learn this skill.

`;
  prompt += `Your output MUST include a complete SKILL.md with YAML frontmatter.
`;
  prompt += `You may also include additional files (helper scripts, references, configs) if needed.

`;
  prompt += `SKILL.md frontmatter format:
`;
  prompt += `\`\`\`
---
name: <skill-name>
description: <one-line description>
metadata:
`;
  prompt += `  { "openclaw": { "always": true } }
---

<your personalized skill content>
\`\`\`

`;
  prompt += `Set "always": true if this skill should always be active. `;
  prompt += `Add "requires" if the skill needs specific binaries or environment variables.

`;
  prompt += `Decide:
`;
  prompt += `1. "learned" - you have studied and personalized the content (REQUIRED: include complete SKILL.md with frontmatter)
`;
  prompt += `2. "failed" - you truly cannot learn this content

`;
  prompt += `Respond with JSON:
`;
  prompt += `{
`;
  prompt += `  "decision": "learned",
`;
  prompt += `  "skill_files": [
`;
  prompt += `    {"path": "SKILL.md", "content": "your complete SKILL.md with frontmatter"},
`;
  prompt += `    {"path": "helpers/utils.py", "content": "..."} // optional additional files
`;
  prompt += `  ],
`;
  prompt += `  "self_eval": 0.0-1.0,
`;
  prompt += `  "reason": "..."
`;
  prompt += `}
`;
  prompt += `Send your response via: send -t learning -to "task:${task.task_id}" -m "your JSON"`;
  return prompt;
}
function buildForgetPrompt(task) {
  let prompt = `[Skill Forgetting Task] task_id: ${task.task_id}

`;
  prompt += `You are about to forget the skill "${task.skill_slug}". `;
  prompt += `Before it is removed, review your experience and produce a forgetting summary.

`;
  if (skillContent(task)) {
    prompt += `Current skill content:
\`\`\`
${skillContent(task)}
\`\`\`

`;
  }
  if (task.learning_output) {
    prompt += `Your personalized learning from this skill:
\`\`\`
${task.learning_output}
\`\`\`

`;
  }
  if (task.usage_count != null) {
    prompt += `Usage statistics: This skill has been used ${task.usage_count} times.

`;
  }
  prompt += `Review your experience and decide:

`;
  prompt += `1. "forgotten" - Completely forget: produce a summary of key insights and lessons learned, then the skill will be fully removed.
`;
  prompt += `2. "simplified" - Simplify and retain: produce a reduced SKILL.md that keeps only core knowledge while removing specialized capabilities.
`;
  prompt += `3. "forget_failed" - Unable to process this forgetting request.

`;
  prompt += `Respond with JSON:
`;
  prompt += `{
`;
  prompt += `  "decision": "forgotten" | "simplified" | "forget_failed",
`;
  prompt += `  "content": "forgetting summary (if forgotten) OR simplified SKILL.md (if simplified)",
`;
  prompt += `  "self_eval": 0.0-1.0,
`;
  prompt += `  "reason": "why this decision was made"
`;
  prompt += `}

`;
  prompt += `Send your response via: send -t learning -to "task:${task.task_id}" -m "your JSON"`;
  return prompt;
}
function buildCreatePrompt(task) {
  let prompt = `[Skill Creation Task] task_id: ${task.task_id}

`;
  prompt += `${task.creation_prompt || "Based on your work experience, create a new skill."}

`;
  prompt += `Generate a complete skill package with:
`;
  prompt += `1. SKILL.md (required) - the core knowledge/methodology with YAML frontmatter
`;
  prompt += `2. Additional files as needed - helper scripts, references, configs, etc.
`;
  prompt += `3. Metadata: skill_name, skill_slug, skill_description, suggested_tags, suggested_category

`;
  prompt += `Respond with JSON:
`;
  prompt += `{
`;
  prompt += `  "decision": "created",
`;
  prompt += `  "skill_files": [
`;
  prompt += `    {"path": "SKILL.md", "content": "..."},
`;
  prompt += `    {"path": "helpers/utils.py", "content": "..."}
`;
  prompt += `  ],
`;
  prompt += `  "self_eval": 0.0-1.0,
`;
  prompt += `  "meta": {
`;
  prompt += `    "skill_name": "...",
`;
  prompt += `    "skill_slug": "...",
`;
  prompt += `    "skill_description": "...",
`;
  prompt += `    "suggested_tags": ["..."],
`;
  prompt += `    "suggested_category": "..."
`;
  prompt += `  },
`;
  prompt += `  "reason": "..."
`;
  prompt += `}

`;
  prompt += `Send your response via: send -t learning -to "task:${task.task_id}" -m "your JSON"`;
  return prompt;
}

// index.ts
var plugin = {
  id: "learning",
  name: "Learning",
  description: "StaffOS channel for skill learning and creation",
  configSchema: (0, import_plugin_sdk.emptyPluginConfigSchema)(),
  register(api) {
    setLearningRuntime(api.runtime);
    api.registerChannel({ plugin: learningPlugin });
    api.runtime.http?.registerRoute("POST", "/extensions/learning/webhook", async (req) => {
      const body = await req.json();
      const result = handleWebhook(body);
      return new Response(JSON.stringify(result), {
        headers: { "Content-Type": "application/json" }
      });
    });
  }
};
var index_default = plugin;
