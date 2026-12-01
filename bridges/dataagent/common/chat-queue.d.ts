/** 类型替身：DataAgent `adapters/common/chat-queue.ts`。实现见本目录 README。 */

export declare function enqueue(chatId: string, fn: () => Promise<void>): Promise<void>
