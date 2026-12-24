/**
 * Session Inspector: one pane about the focused chat.
 * Plain ESM, loaded uncompiled by Hermes. Uses the public plugin SDK only.
 */
import { Button, ConfirmDialog, ErrorState, host, queryClient, Tip, useQuery, useValue } from '@hermes/plugin-sdk'
import { Component, useEffect, useState } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'

const ID = 'session-inspector'
const COMPRESS_TIMEOUT_MS = 600_000
const CHARS_PER_TOKEN = 4

const mix = (a, share, b) => `color-mix(in srgb, var(${a}) ${share}%, var(${b}))`

// Order is the order on screen before sorting by size; colours follow the active theme.
const KINDS = {
  reasoning: ['Reasoning', 'var(--ui-purple)'],
  tool_results: ['Tool results', 'var(--ui-cyan)'],
  tool_calls: ['Tool calls', mix('--ui-red', 60, '--ui-purple')],
  messages: ['Messages', 'var(--ui-blue)'],
  conversation: ['Conversation', 'var(--ui-blue)'],
  system_prompt: ['System prompt', 'var(--ui-yellow)'],
  tool_definitions: ['Tools', 'var(--ui-orange)'],
  skills: ['Skills', mix('--ui-orange', 50, '--ui-yellow')],
  mcp: ['MCP tools', 'var(--ui-red)'],
  rules: ['Rules', 'var(--ui-green)'],
  memory: ['Memory', mix('--ui-green', 50, '--ui-cyan')],
  subagent_definitions: ['Subagents', mix('--ui-blue', 50, '--ui-cyan')]
}
const SPLIT = ['reasoning', 'tool_results', 'tool_calls', 'messages']

// ---- pure helpers (covered by tests/plugin.test.mjs) ----

export function fmtTokens(n) {
  if (n == null || !Number.isFinite(n)) return '—'
  if (n < 1000) return String(Math.round(n))
  if (n < 999_950) return `${(n / 1000).toFixed(1)}k`
  return `${(n / 1_000_000).toFixed(2)}M`
}

export function fmtMs(ms) {
  if (ms == null || !Number.isFinite(ms)) return '—'
  if (ms < 1000) return `${Math.round(ms)}ms`
  if (ms < 59_950) return `${(ms / 1000).toFixed(1)}s`
  const s = Math.round(ms / 1000)
  const h = Math.floor(s / 3600)
  const m = Math.floor((s % 3600) / 60)
  return h ? `${h}h${m}m` : `${m}m${s % 60}s`
}

/** The token count at which Hermes compacts by itself, or null when it is off or unknown.
 *  Same arithmetic as Hermes' ContextCompressor; `cfg` is config.yaml's `compression` section. */
export function compactAt(cfg, contextMax, maxTokens, model) {
  if (!cfg || !contextMax || cfg.enabled === false) return null
  let pct = Number(cfg.model_thresholds?.[model] ?? cfg.threshold ?? 0.5)
  if (!Number.isFinite(pct) || pct <= 0) return null
  if (contextMax < 512_000) pct = Math.max(pct, 0.75)
  const room = contextMax - (maxTokens || 0) > 0 ? contextMax - (maxTokens || 0) : contextMax
  const wanted = Math.floor(room * pct)
  const ceiling = Math.floor(room * 0.85)
  let at = Math.max(wanted, 64_000)
  if (at > wanted && at > ceiling) at = Math.max(wanted, ceiling)
  if (at >= room) at = Math.max(1, Math.min(ceiling, room - 1))
  const cap = Number(cfg.threshold_tokens)
  return cap > 0 ? Math.min(at, cap) : at
}

/** Category rows that add up to the measured context.
 *  Hermes reports the conversation as one figure; `composition` (characters by kind) splits it. */
export function contextRows(categories, composition, used, live) {
  const rows = []
  const chars = SPLIT.reduce((sum, k) => sum + (composition?.[k] || 0), 0)
  for (const c of categories || []) {
    if (c.id !== 'conversation' || !chars) {
      rows.push({ id: c.id, label: KINDS[c.id]?.[0] ?? c.label, tokens: c.tokens })
      continue
    }
    // Mid-turn the last request is newer than Hermes' figure; at rest Hermes' figure is.
    const total = live ? chars / CHARS_PER_TOKEN : c.tokens
    for (const k of SPLIT) rows.push({ id: k, label: KINDS[k][0], tokens: (total * (composition[k] || 0)) / chars })
  }
  const estimated = rows.reduce((sum, r) => sum + r.tokens, 0)
  const scale = used > 0 && estimated > 0 ? used / estimated : 1
  return rows
    .map(r => ({ ...r, tokens: r.tokens * scale }))
    .filter(r => r.tokens >= 1)
    .sort((a, b) => b.tokens - a.tokens)
}

/** Hermes' stored totals cover the whole chat; ours start when the plugin did. Take the fuller one. */
export function usageTotals(stored, tracked) {
  const calls = Math.max(stored?.api_calls || 0, tracked?.calls || 0)
  if (!calls) return null
  const u = (stored?.api_calls || 0) >= (tracked?.calls || 0) ? stored : tracked
  const prompt = u.input_tokens + u.cache_read_tokens + u.cache_write_tokens
  return {
    calls,
    partial: (tracked?.calls || 0) < calls,
    input: u.input_tokens,
    cacheRead: u.cache_read_tokens,
    cacheWrite: u.cache_write_tokens,
    output: u.output_tokens,
    hit: prompt ? (u.cache_read_tokens / prompt) * 100 : null
  }
}

// ---- view ----

const dim = { color: 'var(--ui-text-tertiary)' }
const num = { fontVariantNumeric: 'tabular-nums', whiteSpace: 'nowrap' }
const clip = { overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', minWidth: 0 }

/** Keeps one broken card from taking the others down. */
class Guard extends Component {
  constructor(props) {
    super(props)
    this.state = { failed: false }
  }
  static getDerivedStateFromError() {
    return { failed: true }
  }
  render() {
    return this.state.failed ? jsx('div', { style: dim, children: 'Unavailable' }) : this.props.children
  }
}

function Card({ ctx, id, title, children }) {
  const [open, setOpen] = useState(() => ctx.storage.get(`open.${id}`, true))
  const toggle = () => {
    ctx.storage.set(`open.${id}`, !open)
    setOpen(!open)
  }
  return jsxs('section', {
    style: {
      border: '1px solid var(--ui-stroke-secondary)',
      borderRadius: 10,
      padding: '9px 11px',
      background: 'color-mix(in srgb, var(--ui-base) 4%, transparent)'
    },
    children: [
      jsxs('button', {
        type: 'button',
        'aria-expanded': open,
        onClick: toggle,
        style: { ...dim, display: 'flex', width: '100%', justifyContent: 'space-between', fontSize: 11, cursor: 'pointer' },
        children: [title, jsx('span', { 'aria-hidden': true, children: open ? '–' : '+' })]
      }),
      open && jsx('div', { style: { marginTop: 6 }, children: jsx(Guard, { children }) })
    ]
  })
}

function Row({ label, value, tip }) {
  const row = jsxs('div', {
    style: { display: 'flex', justifyContent: 'space-between', gap: 8, lineHeight: '21px' },
    children: [
      jsx('span', { style: { ...clip, color: 'var(--ui-text-secondary)' }, children: label }),
      jsx('span', { style: { ...num, fontWeight: 600 }, children: value })
    ]
  })
  return tip ? jsx(Tip, { label: tip, children: row }) : row
}

function EnvironmentCard({ machine }) {
  const cwd = useValue(host.state.cwd)
  const profile = useValue(host.state.profile)
  const model = useValue(host.state.model)
  const parts = (cwd || '').split(/[\\/]/).filter(Boolean)
  const line = (label, value, title) =>
    value &&
    jsxs('div', {
      title: title || value,
      style: { display: 'flex', gap: 8, lineHeight: '21px' },
      children: [
        jsx('span', { style: { ...dim, flex: '0 0 52px' }, children: label }),
        jsx('span', { style: clip, children: value })
      ]
    })
  return jsxs('div', {
    children: [
      line('Host', machine),
      line('Folder', parts.at(-1) || cwd, cwd),
      line('Agent', profile),
      line('Model', model)
    ]
  })
}

function ContextBar({ rows, max, at }) {
  return jsxs('div', {
    role: 'img',
    'aria-label': 'Context window by category',
    style: { position: 'relative', height: 6, margin: '7px 0 9px' },
    children: [
      jsx('div', {
        style: {
          display: 'flex',
          gap: 1,
          height: '100%',
          borderRadius: 3,
          overflow: 'hidden',
          background: 'color-mix(in srgb, var(--ui-base) 12%, transparent)'
        },
        children: rows.map(r =>
          jsx(
            'div',
            { style: { width: `${(r.tokens / max) * 100}%`, background: KINDS[r.id]?.[1] ?? 'var(--ui-accent)' } },
            r.id
          )
        )
      }),
      at > 0 &&
        at < max &&
        jsx('div', {
          title: `Auto-compact at about ${fmtTokens(at)}`,
          style: {
            position: 'absolute',
            left: `${(at / max) * 100}%`,
            top: -3,
            bottom: -3,
            width: 2,
            background: 'var(--ui-text-secondary)'
          }
        })
    ]
  })
}

function CompactButton({ runtimeId, busy }) {
  const [asking, setAsking] = useState(false)
  const run = async () => {
    // Prefer the app's own /compress path: it also refreshes the transcript.
    if (host.composer?.submit?.(runtimeId, '/compress')) return
    await host.request('session.compress', { session_id: runtimeId }, COMPRESS_TIMEOUT_MS)
  }
  return [
    jsx(
      Button,
      {
        size: 'xs',
        variant: 'secondary',
        disabled: busy || !runtimeId,
        title: busy ? 'Wait for the turn to finish' : undefined,
        onClick: () => setAsking(true),
        children: 'Compact'
      },
      'button'
    ),
    jsx(
      ConfirmDialog,
      {
        open: asking,
        onClose: () => setAsking(false),
        onConfirm: run,
        dismissOnConfirm: true,
        title: 'Compact this chat?',
        description: 'Hermes replaces the older messages in the model’s context with a summary. This cannot be undone.',
        confirmLabel: 'Compact'
      },
      'dialog'
    )
  ]
}

function ContextCard({ breakdown, usage, tracked, compression, runtimeId, busy }) {
  const max = usage?.context_max || breakdown?.context_max || 0
  const used = (busy && usage?.context_used) || breakdown?.context_used || usage?.context_used || 0
  if (!max) return jsx('div', { style: dim, children: 'Shows up after the first reply.' })
  const estimated = usage?.context_estimated ?? breakdown?.context_estimated
  const rows = contextRows(breakdown?.categories, tracked?.composition, used, busy)
  const at = compactAt(compression, max, tracked?.max_tokens, breakdown?.model)
  const share = n => `${((n / max) * 100).toFixed(1)}%`
  const line = (key, color, label, tokens, faint) =>
    jsxs(
      'div',
      {
        style: { display: 'flex', alignItems: 'center', gap: 8, lineHeight: '21px', opacity: faint ? 0.6 : 1 },
        children: [
          jsx('span', { style: { width: 8, height: 8, borderRadius: 2, background: color, flex: 'none' } }),
          jsx('span', { style: { ...clip, flex: 1, color: 'var(--ui-text-secondary)' }, children: label }),
          jsx('span', { style: { ...num, ...dim }, children: fmtTokens(tokens) }),
          jsx('span', { style: { ...num, fontWeight: 600, width: 46, textAlign: 'right' }, children: share(tokens) })
        ]
      },
      key
    )
  return jsxs('div', {
    children: [
      jsxs('div', {
        style: { display: 'flex', justifyContent: 'space-between' },
        children: [
          jsx('span', { style: { fontWeight: 600 }, children: `${estimated ? '~' : ''}${Math.round((used / max) * 100)}% used` }),
          jsx('span', { style: { ...num, ...dim }, children: `${fmtTokens(used)} / ${fmtTokens(max)}` })
        ]
      }),
      jsx(ContextBar, { rows, max, at }),
      jsx(Tip, {
        label: 'Categories are estimates, scaled to add up to the measured total.',
        children: jsx('div', { children: rows.map(r => line(r.id, KINDS[r.id]?.[1] ?? 'var(--ui-accent)', r.label, r.tokens)) })
      }),
      line('free', 'color-mix(in srgb, var(--ui-base) 20%, transparent)', 'Free space', Math.max(0, max - used), true),
      jsxs('div', {
        style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, marginTop: 7 },
        children: [
          jsx('span', {
            style: dim,
            children:
              at != null
                ? at > used
                  ? `~${fmtTokens(at - used)} until auto-compact`
                  : 'Auto-compact due'
                : compression?.enabled === false
                  ? 'Auto-compact is off'
                  : ''
          }),
          jsx(CompactButton, { runtimeId, busy })
        ]
      })
    ]
  })
}

function StatsCard({ tracked, totals, usage }) {
  if (!totals) return jsx('div', { style: dim, children: 'Shows up after the first reply.' })
  const t = tracked
  const speed = t?.gen_ms ? `${Math.round(t.gen_tokens / (t.gen_ms / 1000))} tok/s` : '—'
  return jsxs('div', {
    children: [
      jsx(Row, { label: 'Turns', value: t ? `${t.turns}${totals.partial ? '+' : ''}` : '—' }),
      jsx(Row, { label: 'Steps', value: totals.calls, tip: 'Model calls in this chat' }),
      jsx(Row, { label: 'Output speed', value: speed, tip: 'Tokens per second while generating, without the wait for the first token' }),
      jsx(Row, { label: 'First token avg', value: t?.ttft_calls ? fmtMs(t.ttft_ms / t.ttft_calls) : '—' }),
      jsx(Row, { label: 'Model time', value: t?.calls ? fmtMs(t.model_ms) : '—' }),
      jsx(Row, {
        label: 'Tool time',
        value: t ? fmtMs(t.tool_ms) : '—',
        tip: `${t?.tool_calls ?? 0} tool calls. Tools running side by side count once.`
      }),
      usage?.compressions > 0 && jsx(Row, { label: 'Compactions', value: usage.compressions }),
      totals.partial &&
        jsx('div', {
          style: { ...dim, fontSize: 11, marginTop: 4 },
          children: `Timed ${t?.calls ?? 0} of ${totals.calls} steps; earlier ones ran before this plugin.`
        })
    ]
  })
}

function UsageCard({ totals }) {
  if (!totals) return jsx('div', { style: dim, children: 'Shows up after the first reply.' })
  const tok = n => `${fmtTokens(n)} tok`
  return jsxs('div', {
    children: [
      jsx(Row, { label: 'Cache hit', value: totals.hit == null ? '—' : `${Math.round(totals.hit)}%` }),
      jsx(Row, { label: 'Uncached input', value: tok(totals.input) }),
      jsx(Row, { label: 'Cache read', value: tok(totals.cacheRead) }),
      jsx(Row, { label: 'Cache write', value: tok(totals.cacheWrite) }),
      jsx(Row, { label: 'Output', value: tok(totals.output) })
    ]
  })
}

function Pane({ ctx }) {
  const runtimeId = useValue(host.state.focusedSessionId)
  const storedId = useValue(host.state.focusedStoredSessionId)
  const profile = useValue(host.state.profile)
  const usage = useValue(host.state.focusedUsage)
  const busy = Boolean(useValue(host.state.busyBySession)?.[runtimeId])

  const stats = useQuery({
    queryKey: [ID, 'stats', profile, storedId],
    queryFn: () => ctx.rest(`/stats?session_id=${encodeURIComponent(storedId)}`),
    enabled: Boolean(storedId),
    // The live event is the fast path; this covers a dropped socket.
    refetchInterval: busy ? 10_000 : 60_000,
    retry: 1
  })
  const breakdown = useQuery({
    queryKey: [ID, 'breakdown', profile, runtimeId],
    queryFn: () => host.request('session.context_breakdown', { session_id: runtimeId }),
    enabled: Boolean(runtimeId),
    retry: 1
  })
  const config = useQuery({
    queryKey: [ID, 'config', profile],
    queryFn: async () => (await host.request('config.get', { key: 'full' }))?.config?.compression ?? {},
    staleTime: 60_000,
    retry: 1
  })

  // Hermes rebuilds the breakdown from the whole transcript, so ask at turn edges, not on every step.
  useEffect(() => {
    void queryClient.invalidateQueries({ queryKey: [ID, 'breakdown', profile, runtimeId] })
  }, [busy, profile, runtimeId])

  const tracked = stats.data?.tracked
  const totals = usageTotals(stats.data?.stored, tracked)
  return jsxs('div', {
    style: { height: '100%', overflowY: 'auto', padding: 8, display: 'flex', flexDirection: 'column', gap: 8, fontSize: 12 },
    children: [
      jsx(Card, { ctx, id: 'env', title: 'Environment', children: jsx(EnvironmentCard, { machine: stats.data?.host }) }),
      jsx(Card, {
        ctx,
        id: 'context',
        title: 'Context',
        children: jsx(ContextCard, { breakdown: breakdown.data, usage, tracked, compression: config.data, runtimeId, busy })
      }),
      stats.isError &&
        jsx(ErrorState, {
          title: 'Stats backend not reachable',
          description: `Enable it with: hermes plugins enable ${ID}`
        }),
      jsx(Card, { ctx, id: 'stats', title: 'Session stats', children: jsx(StatsCard, { tracked, totals, usage }) }),
      jsx(Card, { ctx, id: 'usage', title: 'Token usage', children: jsx(UsageCard, { totals }) })
    ]
  })
}

export default {
  id: ID,
  name: 'Session Inspector',
  register(ctx) {
    ctx.onEvent(`plugin.${ID}.stats`, () => {
      void queryClient.invalidateQueries({ queryKey: [ID, 'stats'] })
    })
    ctx.onEvent('session.info', () => {
      void queryClient.invalidateQueries({ queryKey: [ID, 'breakdown'] })
    })
    ctx.register({
      id: 'pane',
      area: 'panes',
      title: 'Session',
      data: { placement: 'right', width: '290px' },
      render: () => jsx(Pane, { ctx })
    })
  }
}
