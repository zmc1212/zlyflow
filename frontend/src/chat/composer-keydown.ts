/**
 * 对话输入卡的回车提交：三处对话共用的唯一键盘判定入口。
 *
 * 约定：Enter 提交，Shift / Alt + Enter 换行。中文输入法选字时的回车
 * 在部分浏览器里 `isComposing` 已经结束，必须再用 `keyCode 229` 兜底，
 * 否则拼音选字会直接把半句话发出去。
 */
import type { KeyboardEvent } from "react"
import { isSubmitEnter } from "../lib/enter-submit"

/**
 * @param submit 真正发送。
 * @param blocked 当前是否不可发送（忙碌、未启用、无可用模型……），缺省视为可发送。
 */
export function composerKeyDown(
  submit: () => void,
  blocked: () => boolean = () => false,
): (event: KeyboardEvent<HTMLTextAreaElement>) => void {
  return (event) => {
    if (!isSubmitEnter(event)) return
    event.preventDefault()
    if (blocked()) return
    submit()
  }
}