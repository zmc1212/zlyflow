// One isolated Harness agent per workspace run. Only stdio is exposed.
// FastAPI owns user credentials, billing, durable history and the model transport.
import { mount, registerSkill, restore, delegate, textOf } from './native.mjs'
import { createInterface } from 'node:readline'
import { Context } from '@deepseek-ai/cordis'
import AgentLoop from '@deepseek-ai/dsh-agent-loop'
import AgentRegistry from '@deepseek-ai/dsh-agent'
import LlmRuntime, { LlmAdapter, createUserMessage } from '@deepseek-ai/dsh-llm'
import SessionStore from '@deepseek-ai/dsh-session-store'
import SessionData from '@deepseek-ai/dsh-session-data-persisted'
import Projection from '@deepseek-ai/dsh-session-projection'
import SystemPrompt from '@deepseek-ai/dsh-system-prompt'
import Tools, { defineTool } from '@deepseek-ai/dsh-tools'
import * as NativeRegistry from '@deepseek-ai/dsh-tool-registry-native'
import * as RepeatReminder from '@deepseek-ai/dsh-repeat-tool-reminder'

const lines = createInterface({ input: process.stdin, crlfDelay: Infinity })
const input = lines[Symbol.asyncIterator]()
const send = value => process.stdout.write(JSON.stringify(value) + '\n')
async function read(kind) {
  const line = await input.next()
  if (line.done) throw new Error('Workspace disconnected')
  const packet = JSON.parse(line.value)
  if (packet.kind !== kind && !(kind === 'result' && packet.kind === 'delegate')) throw new Error('Unexpected workspace packet')
  return packet
}

let allowed = new Set()
let finished = false
let step = 0
let context
class WorkspaceModel extends LlmAdapter {
  async resolveModel(provider, model) {
    return { provider, id: model, name: model }
  }
  async *stream(options) {
    if (options.purpose === 'compaction' || options.model === 'child') {
      const messages = options.messages.map(m => ({ role:m.role, content:textOf(m.content) }))
        .filter(m => m.content && ['user','assistant','system'].includes(m.role))
      send({ kind: options.model === 'child' ? 'child' : 'compact', messages })
      const { text } = await read('completion')
      yield { type:'block-start', index:0, blockType:'text' }
      yield { type:'text-delta', index:0, text }
      yield { type:'block-end', index:0, block:{type:'text',text} }
      yield { type:'finish', reason:{kind:'stop'} }
      return
    }
    // Keep the original provider's native call IDs and SSE stream on the Python side.
    if (finished || step >= 128) throw new Error('Unexpected model step')
    send({ kind: 'model', context: step === 0 ? context : undefined, step: step++, tools: (options.tools ?? []).map(t => t.name),
      reminder: options.messages.some(
      m => m.source?.kind === 'repeat-tool-reminder') })
    const { text, calls, tools } = await read('reply')
    allowed = new Set((options.tools ?? []).map(t => t.name).filter(name => tools.includes(name)))
    let index = 0
    if (text) {
      yield { type: 'block-start', index, blockType: 'text' }
      yield { type: 'text-delta', index, text }
      yield { type: 'block-end', index, block: { type: 'text', text } }
      index++
    }
    for (const [slot, call] of calls.entries()) {
      const id = step + '-' + slot
      const args = JSON.stringify(call.arguments)
      yield { type: 'block-start', index, blockType: 'tool-call' }
      yield { type: 'tool-call-delta', index, id, name: call.name, argumentsDelta: args }
      yield { type: 'block-end', index, block: { type: 'tool-call', id, name: call.name, arguments: args } }
      index++
    }
    finished = calls.length === 0
    yield { type: 'finish', reason: { kind: finished ? 'stop' : 'tool-calls' } }
  }
}

const ctx = new Context()
try {
  const { prompt, schemas, state = {} } = await read('start')
  for (const plugin of [LlmRuntime, SessionStore, SessionData, Projection, SystemPrompt,
    Tools, NativeRegistry, AgentRegistry]) await ctx.plugin(plugin)
  await ctx.plugin(AgentLoop, { maxParallelToolCalls: 1 })
  await ctx.plugin(RepeatReminder, {})
  await mount(ctx)
  const skill = await registerSkill(ctx, state.skill, state.hasText)
  ctx.llm.registerAdapter(['workspace'], new WorkspaceModel())
  ctx.tools.guard(exec => allowed.has(exec.name) ? undefined : 'Tool unavailable for this step')
  for (const { name, description, parameters } of schemas) {
    const fields = Object.fromEntries(Object.keys(parameters.properties).map(key =>
      [key, parameters.required?.includes(key) ? { type: 'string', required: true } : { type: 'string' }]))
    ctx.tools.register(defineTool({
      name, description, parameters: fields,
      output: { schema: { type: 'string' }, render: (_, text) => [{ type: 'text', text }] },
      async execute(args, exec) {
        send({ kind: 'tool', name, id: exec.callId, args })
        const response = await read('result')
        if (response.kind !== 'delegate') return response.content
        if (name !== 'delegate_task') throw new Error('Invalid delegation')
        try {
          const report = await delegate(ctx, agent, exec.signal, response.task)
          send({ kind:'report', report })
        } catch (error) {
          send({ kind:'report', error:'子任务运行失败' })
        }
        return (await read('result')).content
      },
    }))
  }
  const agent = await ctx.agentLoop.create('workspace', { provider: 'workspace', model: 'chat' })
  context = { ...await restore(ctx, agent, state), skill }
  const idle = new Promise(resolve => {
    ctx.on('agent/status', event => {
      if (event.agent === agent && event.status === 'idle') resolve()
    })
  })
  agent.followup(createUserMessage({ content: [{ type: 'text', text: prompt }], source: { kind: 'user' } }))
  await idle
  if (!finished) throw new Error('Agent loop stopped early')
} finally {
  lines.close()
  await ctx.fiber.dispose()
}
send({ kind: 'done' })
