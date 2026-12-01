/** 类型替身：DataAgent `adapters/common/ws-bridge.ts`。实现见本目录 README。 */

/** 镜像 src/server/ws/events.ts 的 AttachmentRef。 */
export type AttachmentRef = {
  type: 'file' | 'image'
  name?: string
  path?: string
  data?: string
  mimeType?: string
}

/** 镜像 src/server/ws/events.ts 的 ServerMessage（判别联合在 bridge 侧收窄）。 */
export type ServerMessage = {
  type: string
  [key: string]: any
}

export type MessageHandler = (msg: ServerMessage) => void

export type WsBridgeOptions = {
  diagnostics?: unknown
}

export declare class WsBridge {
  constructor(serverUrl: string, platform: string, options?: WsBridgeOptions)
  connectSession(chatId: string, sessionId: string): boolean
  sendUserMessage(chatId: string, content: string, attachments?: AttachmentRef[]): boolean
  sendPermissionResponse(
    chatId: string,
    requestId: string,
    allowed: boolean,
    rule?: string,
  ): boolean
  sendStopGeneration(chatId: string): boolean
  onServerMessage(chatId: string, handler: MessageHandler): void
  getSessionId(chatId: string): string | null
  isSessionOpen(chatId: string, sessionId?: string): boolean
  resetSession(chatId: string): void
  hasSession(chatId: string): boolean
  waitForOpen(chatId: string, timeoutMs?: number): Promise<boolean>
  destroy(): void
}
