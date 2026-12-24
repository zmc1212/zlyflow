import { Service } from '@deepseek-ai/cordis'
import { createMessage, createUserMessage } from '@deepseek-ai/dsh-llm'
import SkillRegistry, { isSkillName } from '@deepseek-ai/dsh-skill'
import TokenMeter from '@deepseek-ai/dsh-token-meter'
import BasicCompaction from '@deepseek-ai/dsh-compaction-basic'
import Subagents from '@deepseek-ai/dsh-subagent'
import * as Spawn from '@deepseek-ai/dsh-subagent-spawn-in-process'

// No filesystem provider or shell is registered. Children have a fixed logical cwd.
class WorkspaceDirectory extends Service {
  constructor(ctx) { super(ctx, 'workingDirectory') }
  get() { return process.cwd() }
  async ensure() { return this.get() }
  async set(_agent, path) {
    if (path !== this.get()) throw new Error('Workspace directory is immutable')
    return path
  }
}

export const textOf = blocks => blocks.filter(b => b.type === 'text').map(b => b.text).join('\n')
export async function mount(ctx) {
  for (const plugin of [SkillRegistry, TokenMeter, WorkspaceDirectory, Subagents, Spawn]) {
    await ctx.plugin(plugin, {})
  }
  await ctx.plugin(BasicCompaction, { auto: false, compactionRetries: 0 })
}

export async function registerSkill(ctx, skill, hasText) {
  if (!skill) return null
  const name = skill.name && isSkillName(skill.name) ? skill.name : 'workspace-skill'
  ctx.skills.register({ name, source: 'runtime', description: skill.description || skill.name || name,
    content: skill.instructions, metadata: { references: skill.references } })
  const active = await ctx.skills.get(name)
  if (!active) throw new Error('Selected Skill unavailable')
  const body = active.content.replaceAll('\\', '/')
  const rank = p => /\.(md|txt|rst)$/i.test(p) ? 0 : 1
  const paths = active.metadata.references
  const prefetch = hasText ? paths.filter(p => body.includes(p))
    .sort((a,b) => rank(a)-rank(b) || body.indexOf(a)-body.indexOf(b)).slice(0,4) : []
  return { name, instructions: active.content, paths, prefetch }
}

// The workspace database remains the sole durable store. Rebuild the native
// session surface only from the authenticated branch after its last checkpoint.
export async function restore(ctx, agent, state) {
  const { history = [], summary, keep = 8, threshold = 26000 } = state
  const session = agent.session
  const rows = summary ? [{role: 'user', content: '较早对话摘要：' + summary}, ...history] : history
  const seqs = []
  let turn = 0
  for (const row of rows) {
    const content = [{ type: 'text', text: row.content }]
    if (row.role === 'user') {
      session.append('turn/start', { turn: ++turn })
      seqs.push(session.append('user/message', createUserMessage({ content, source: {kind:'user'} }),
        {surfaceOp:'append'}).seq)
      session.append('step/start', {turn, step:1})
    } else {
      if (!turn) throw new Error('Missing user history')
      seqs.push(session.append('assistant/message', {turn, step:1, stream:[], message:createMessage({
        role:'assistant', content, source:{kind:'model', provider:'workspace', model:'chat'} })},
        {surfaceOp:'append'}).seq)
    }
    if (rows[seqs.length]?.role !== 'assistant') {
      session.append('step/end', {turn, step:1})
      session.append('turn/end', {turn, reason:{kind:'completed'}})
    }
  }
  // TokenMeter prices four characters per token. Use the workspace's more
  // conservative estimate for Chinese prose when deciding whether to compact.
  const measure = () => {
    const cjk = session.deriveMessages().reduce((n, m) =>
      n + (textOf(m.content).match(/[\u3400-\u9fff]/gu)?.length ?? 0), 0)
    return ctx.tokenMeter.measure(session).totalTokens + Math.ceil(cjk * 0.75)
  }
  const before = measure()
  let cutoff = Math.max(0, history.length - keep)
  while (cutoff && history[cutoff]?.role === 'assistant') cutoff--
  let checkpoint = null
  if (cutoff && (before >= threshold || cutoff >= 12)) {
    session.append('turn/start', {turn: ++turn})
    const result = await ctx.compaction.compactRegion(seqs[0], seqs[cutoff - 1 + Number(!!summary)], agent)
    session.append('turn/end', {turn, reason:{kind:'completed'}})
    checkpoint = { summary: textOf(result.summary), covered_sequence: history[cutoff-1].sequence,
      covered_message_ids: history.slice(0,cutoff).map(m => m.id), tokens_before: before,
      tokens_after: measure(), method:'dsh-basic' }
  }
  const messages = session.deriveMessages().filter(m => ['user','assistant'].includes(m.role))
  const retained = history.slice(checkpoint ? cutoff : 0)
  if (messages.length !== retained.length + Number(!!(summary || checkpoint))) throw new Error('Invalid session projection')
  return { checkpoint, history: retained.map((row,i) => ({
    ...row, content: textOf(messages[messages.length-retained.length+i].content)
  })) }
}

export async function delegate(ctx, parent, signal, task) {
  const child = await ctx.subagents.startActivation({
    provider:'spawn', parent, signal, delivery:'caller', label:'workspace-research', maxDepth:1,
    prompt:[{type:'text', text:task}], agentOptions:{provider:'workspace',model:'child'},
  })
  try {
    const result = await child.result
    if (result.stopReason !== 'completed') throw new Error('Child interrupted')
    return textOf(result.output)
  } finally { await child.dispose() }
}
