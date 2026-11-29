/**
 * 邮箱输入的前端校验，口径与后端 backend/app/auth.py 保持一致：
 * 去首尾空白并转小写，格式 `^[^@\s]+@[^@\s]+\.[^@\s]+$`，最长 255。
 * 错误文案沿用后端的「请输入有效的邮箱地址」，避免两套话术。
 */
export const EMAIL_MAX_LENGTH = 255
export const EMAIL_PATTERN = /^[^@\s]+@[^@\s]+\.[^@\s]+$/
export const EMAIL_INVALID_MESSAGE = "请输入有效的邮箱地址"

export function normalizeEmail(value: string): string {
  return (value ?? "").trim().toLowerCase()
}

/** 格式 + 长度校验；空值视为「未填写」，由各表单自己的必填规则处理。 */
export function isValidEmail(value: string): boolean {
  const normalized = normalizeEmail(value)
  return normalized.length > 0 && normalized.length <= EMAIL_MAX_LENGTH && EMAIL_PATTERN.test(normalized)
}

/** 可选邮箱字段（如找回邮箱）：留空表示不绑定返回 null；非空但格式无效时返回错误文案。 */
export function optionalEmailError(value: string): string | null {
  const normalized = normalizeEmail(value)
  if (!normalized) return null
  return isValidEmail(normalized) ? null : EMAIL_INVALID_MESSAGE
}
