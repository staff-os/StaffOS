import type { OpenClawPluginApi } from "openclaw/plugin-sdk";
import { emptyPluginConfigSchema } from "openclaw/plugin-sdk";
import { staffosPlugin } from "./src/channel.js";
import { setStaffOSRuntime } from "./src/runtime.js";
import { createStaffOSTools, STAFFOS_TOOL_NAMES } from "./src/tools.js";

const WORKSPACE_SESSION_PREFIX = "workspace:";

const plugin = {
  id: "staffos",
  name: "StaffOS",
  description: "StaffOS workspace messaging channel",
  configSchema: emptyPluginConfigSchema(),
  register(api: OpenClawPluginApi) {
    setStaffOSRuntime(api.runtime);
    api.registerChannel({ plugin: staffosPlugin });

    api.registerTool((ctx: { sessionKey?: string }) => {
      const wsId = ctx.sessionKey?.startsWith(WORKSPACE_SESSION_PREFIX)
        ? ctx.sessionKey.slice(WORKSPACE_SESSION_PREFIX.length)
        : undefined;
      return createStaffOSTools(api.config, wsId);
    }, {
      optional: true,
      names: [...STAFFOS_TOOL_NAMES],
    });
  },
};

export default plugin;
