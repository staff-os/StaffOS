/** 类型替身：DataAgent `adapters/common/session-store.ts`。实现见本目录 README。 */

export type SessionEntry = {
  sessionId: string
  workDir: string
  updatedAt: number
}

export declare class SessionStore {
  constructor(filePath?: string)
  get(chatId: string): SessionEntry | null
  set(chatId: string, sessionId: string, workDir: string): void
  delete(chatId: string): void
  deleteBySessionId(sessionId: string): string[]
  listAll(): Array<{ chatId: string } & SessionEntry>
}
