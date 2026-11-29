import { describe, expect, it } from "vitest"
import { EMAIL_INVALID_MESSAGE, EMAIL_PATTERN, isValidEmail, normalizeEmail, optionalEmailError } from "./email-validation"

describe("normalizeEmail", () => {
  it("去首尾空白并转小写，与后端 normalize_email 一致", () => {
    expect(normalizeEmail("  Zhang.San@Example.COM ")).toBe("zhang.san@example.com")
    expect(normalizeEmail("")).toBe("")
  })
})

describe("isValidEmail", () => {
  it("接受常规合法邮箱", () => {
    expect(isValidEmail("zhangsan@example.com")).toBe(true)
    expect(isValidEmail("user.name+tag@sub.domain.cn")).toBe(true)
    expect(isValidEmail("a@b.co")).toBe(true)
  })

  it("拒绝缺少 @、@ 前后缺段或缺少域名的输入", () => {
    expect(isValidEmail("zhangsan")).toBe(false)
    expect(isValidEmail("@example.com")).toBe(false)
    expect(isValidEmail("zhangsan@")).toBe(false)
    expect(isValidEmail("zhangsan@example")).toBe(false)
  })

  it("拒绝含空格的输入", () => {
    expect(isValidEmail("zhang san@example.com")).toBe(false)
    expect(isValidEmail("  ")).toBe(false)
  })

  it("空值不算有效邮箱（必填由表单规则处理）", () => {
    expect(isValidEmail("")).toBe(false)
  })

  it("255 位恰好有效，超过 255 位（与后端 EMAIL_MAX_LENGTH 一致）判为无效", () => {
    expect(isValidEmail(`${"a".repeat(243)}@example.com`)).toBe(true) // 243+1+11 = 255
    expect(isValidEmail(`${"a".repeat(244)}@example.com`)).toBe(false) // 244+1+11 = 256
  })
})

describe("optionalEmailError", () => {
  it("留空表示不绑定，返回 null", () => {
    expect(optionalEmailError("")).toBeNull()
    expect(optionalEmailError("   ")).toBeNull()
  })

  it("合法邮箱返回 null", () => {
    expect(optionalEmailError("Zhang.San@Example.com ")).toBeNull()
  })

  it("格式无效时返回与后端一致的错误文案", () => {
    expect(optionalEmailError("zhangsan")).toBe(EMAIL_INVALID_MESSAGE)
    expect(optionalEmailError("a@b")).toBe(EMAIL_INVALID_MESSAGE)
  })
})

describe("EMAIL_PATTERN", () => {
  it("与 antd rule.pattern 直接配合可用（无 g 标志避免 lastIndex 问题）", () => {
    expect(EMAIL_PATTERN.test("user@example.com")).toBe(true)
    expect(EMAIL_PATTERN.test("user@example.com")).toBe(true)
    expect(EMAIL_PATTERN.flags).not.toContain("g")
  })
})
