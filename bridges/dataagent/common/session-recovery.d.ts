/** 类型替身：DataAgent `adapters/common/session-recovery.ts`。实现见本目录 README。 */

import type { AdapterHttpClient } from './http-client.js'
import type { SessionEntry, SessionStore } from './session-store.js'
import type { ServerMessage, WsBridge } from './ws-bridge.js'

type BridgeSessionOps = Pick<
  WsBridge,
  | 'connectSession'
  | 'getSessionId'
  | 'hasSession'
  | 'isSessionOpen'
  | 'onServerMessage'
  | 'resetSession'
  | 'waitForOpen'
>

export declare function restoreStoredSessionBinding(options: {
  chatId: string
  bridge: BridgeSessionOps
  sessionStore: Pick<SessionStore, 'delete' | 'get'>
  httpClient: Pick<AdapterHttpClient, 'sessionExists'>
  onServerMessage: (msg: ServerMessage) => void | Promise<void>
  logPrefix: string
  clearTransientState?: () => void
}): Promise<SessionEntry | null>
