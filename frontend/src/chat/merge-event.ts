/**
 * 对话事件归并：三处对话（创作空间 / 导演台助手 / 画布助手）共用的唯一实现。
 *
 * 服务端流式事件有三种形态：
 * - `parts`：整段替换（快照、重连后的权威状态）；
 * - `index + text`：只更新某一段（增量文本）；
 * - 两者都没有：忽略。
 *
 * 归并必须能容忍「跳号」：断线重连或快照回退时，服务端可能从第 3 段直接开始发，
 * 直接 `parts[index] = …` 会在数组里留下空洞，渲染侧读到 `undefined` 就会抛错。
 * 这里统一补齐空段落，并且过滤服务端快照里的空项。
 */

export type ChatMergeEvent<TPart> = {
  message_id?: string
  parts?: readonly (TPart | null | undefined)[]
  index?: number
  text?: string
}

export type ChatMergeMessage<TPart> = { id: string; parts: TPart[] }
export type ChatMergeDetail<TPart, TMessage extends ChatMergeMessage<TPart>> = { messages: TMessage[] }

/**
 * @param emptyPart 生成 markdown 段。跳号补齐与文本更新都用它，
 *   保证补出来的段落和真正到达的段落形状一致。
 */
export function mergeChatEvent<TPart, TMessage extends ChatMergeMessage<TPart>, TDetail extends ChatMergeDetail<TPart, TMessage>>(
  detail: TDetail,
  event: ChatMergeEvent<TPart>,
  messageId: string,
  emptyPart: (text: string) => TPart,
): TDetail {
  return {
    ...detail,
    messages: detail.messages.map((message) => {
      if (message.id !== (event.message_id || messageId)) return message
      if (event.parts) return { ...message, parts: event.parts.filter((part): part is TPart => Boolean(part)) }
      if (event.index === undefined) return message
      const parts = [...message.parts]
      while (parts.length < event.index) parts.push(emptyPart(""))
      parts[event.index] = emptyPart(event.text || "")
      return { ...message, parts }
    }),
  }
}