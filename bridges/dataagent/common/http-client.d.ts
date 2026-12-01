/** 类型替身：DataAgent `adapters/common/http-client.ts`。实现见本目录 README。 */

/**
 * `GET /api/sessions/:id` 的响应。实机核对过的字段（1.4.9 镜像）：
 * `id / title / createdAt / modifiedAt / messageCount / turnCount / projectPath /
 * projectRoot / workDir / workDirExists / permissionMode / messages`。
 *
 * ⚠️ 这里**没有** `active`，也**没有** `status`。带 `{active, status:{permissionMode,
 * model, tools, mcpServers, ...}}` 的是另一条路由 `GET /api/sessions/:id/inspection`
 * （引擎 `src/server/api/sessions.ts` 的 `getSessionInspection`），它要读 transcript、
 * 技能与斜杠命令，比这条重得多。两条搞混过一次：按 `detail.status.permissionMode`
 * 读会恒为 undefined，而这种失效不报错、只是让「值没变就不下发」的判断永远失灵。
 *
 * `permissionMode` 取自持久化的 launch info，不是 CLI 进程里的实时值；会话还没有
 * 任何消息文件时它就是引擎默认的 `default`。
 */
export type SessionDetail = {
  id?: string
  title?: string
  workDir?: string
  messageCount?: number
  /** 持久化的会话审批档位。 */
  permissionMode?: string
  [key: string]: unknown
}

export declare class AdapterHttpClient {
  readonly httpBaseUrl: string
  constructor(
    wsUrl: string,
    options?: {
      allowedProjectRoots?: string[]
      platform?: string
      diagnostics?: unknown
    },
  )
  createSession(workDir: string): Promise<string>
  sessionExists(sessionId: string): Promise<boolean>
  getSession(sessionId: string): Promise<SessionDetail | null>
  updateSessionPermissionMode(sessionId: string, permissionMode: string): Promise<void>
}
