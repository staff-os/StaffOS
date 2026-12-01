import type { PluginRuntime } from "openclaw/plugin-sdk";

let runtime: PluginRuntime | null = null;

export function setStaffOSRuntime(next: PluginRuntime) {
  runtime = next;
}

export function getStaffOSRuntime(): PluginRuntime {
  if (!runtime) {
    throw new Error("StaffOS runtime not initialized");
  }
  return runtime;
}
