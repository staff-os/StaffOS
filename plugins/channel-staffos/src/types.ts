export type StaffOSAccountConfig = {
  enabled?: boolean;
  apiUrl?: string;
  workspaceId: string;
  instanceId: string;
  apiToken: string;
};

export type StaffOSChannelConfig = {
  accounts?: Record<string, StaffOSAccountConfig>;
};

export type ResolvedStaffOSAccount = {
  accountId: string;
  enabled: boolean;
  configured: boolean;
  apiUrl: string;
  workspaceId: string;
  instanceId: string;
  apiToken: string;
};

export type CollaborationPayload = {
  workspace_id: string;
  source_instance_id: string;
  target: string;
  text: string;
  depth: number;
};
