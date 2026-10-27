import { jsonMutation, requestJson } from "../api"

export type StandaloneProject = {
  id: string
  name: string
  created_at: string
  updated_at: string
  document_name: string
  duration: number
  clip_count: number
  asset_count: number
  cover?: string | null
  issue?: string | null
}

export type EnvironmentInfo = {
  app: string
  version: string
  data_dir: string
  export_dir: string
  default_export_dir: string
  ffmpeg: boolean
  ffprobe: boolean
  asr_model: string
  asr_model_default: string
}

export type LlmSettings = {
  enabled: boolean
  base_url: string
  model: string
  api_key_masked?: string | null
  has_api_key: boolean
  credential_ready: boolean
  available: boolean
  unavailable_reason?: string | null
  asr_model: string
  asr_model_default: string
  asr_available: boolean
  asr_unavailable_reason?: string | null
  last_test_status?: string | null
  last_test_message?: string | null
  last_test_at?: string | null
}

export type LlmTestResult = {
  ok: boolean
  count: number
  models: string[]
  message?: string | null
}

export type LlmPayload = {
  enabled: boolean
  base_url: string
  model: string
  api_key?: string | null
  asr_model: string
}

const base = "/api/standalone"

export const health = () =>
  requestJson<{ status: string; app: string; version: string }>("/api/health")
export const listProjects = () =>
  requestJson<StandaloneProject[]>(`${base}/projects`)
export const readProject = (projectId: string) =>
  requestJson<StandaloneProject>(
    `${base}/projects/${encodeURIComponent(projectId)}`
  )
export const createProject = (name: string) =>
  requestJson<StandaloneProject>(
    `${base}/projects`,
    jsonMutation("", { name })
  )
export const renameProject = (projectId: string, name: string) =>
  requestJson<StandaloneProject>(
    `${base}/projects/${encodeURIComponent(projectId)}`,
    jsonMutation("", { name }, "PATCH")
  )
export const copyProject = (projectId: string) =>
  requestJson<StandaloneProject>(
    `${base}/projects/${encodeURIComponent(projectId)}/copy`,
    jsonMutation("")
  )
export const deleteProject = (projectId: string) =>
  requestJson<{ id: string; deleted: boolean }>(
    `${base}/projects/${encodeURIComponent(projectId)}`,
    { method: "DELETE" }
  )
export const readEnvironment = () =>
  requestJson<EnvironmentInfo>(`${base}/settings`)
export const saveEnvironment = (exportDir: string, asrModel: string) =>
  requestJson<EnvironmentInfo>(
    `${base}/settings`,
    jsonMutation("", { export_dir: exportDir, asr_model: asrModel }, "PUT")
  )
export const readLlmSettings = () =>
  requestJson<LlmSettings>(`${base}/settings/llm`)
export const saveLlmSettings = (payload: LlmPayload) =>
  requestJson<LlmSettings>(
    `${base}/settings/llm`,
    jsonMutation("", payload, "PUT")
  )
export const testLlmSettings = (baseUrl: string, apiKey: string) =>
  requestJson<LlmTestResult>(
    `${base}/settings/llm/test`,
    jsonMutation("", { base_url: baseUrl, api_key: apiKey || null })
  )
