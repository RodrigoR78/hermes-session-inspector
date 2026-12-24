// Loads desktop/plugin.js with a stub SDK and checks its arithmetic. Run: node --test tests/plugin.test.mjs
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'

const stub = body => `data:text/javascript,${encodeURIComponent(body)}`
const sdk = stub('export const Button=0,ConfirmDialog=0,ErrorState=0,host={},queryClient={},Tip=0,useQuery=0,useValue=0')
const react = stub('export class Component{};export const useEffect=0,useState=0')
const runtime = stub('export const jsx=0,jsxs=0')
const source = readFileSync(new URL('../desktop/plugin.js', import.meta.url), 'utf8')
  .replace("'@hermes/plugin-sdk'", `'${sdk}'`)
  .replace("'react/jsx-runtime'", `'${runtime}'`)
  .replace("'react'", `'${react}'`)
const p = await import(stub(source))
const near = (a, b) => assert.ok(Math.abs(a - b) < 0.01, `${a} != ${b}`)

test('formats tokens and durations', () => {
  assert.deepEqual([999, 57_400, 999_960, 1_048_576, null].map(p.fmtTokens), ['999', '57.4k', '1.00M', '1.05M', '—'])
  assert.deepEqual([420, 1400, 59_990, 76_000, 424_000, 7_500_000].map(p.fmtMs),
    ['420ms', '1.4s', '1m0s', '1m16s', '7m4s', '2h5m'])
})

test('auto-compact point matches Hermes', () => {
  assert.equal(p.compactAt({ threshold: 0.5 }, 262_144, null), 196_608) // small windows trigger at 75%
  assert.equal(p.compactAt({}, 1_000_000, null), 500_000)
  assert.equal(p.compactAt({}, 262_144, 62_144), 150_000) // output reservation
  assert.equal(p.compactAt({}, 64_000, null), 54_400) // floor would eat the window
  assert.equal(p.compactAt({ threshold_tokens: 100_000 }, 1_000_000, null), 100_000)
  assert.equal(p.compactAt({ model_thresholds: { m: 0.8 } }, 1_000_000, null, 'm'), 800_000)
  assert.equal(p.compactAt({ enabled: false }, 262_144, null), null)
  assert.equal(p.compactAt(undefined, 262_144, null), null)
})

const categories = [
  { id: 'system_prompt', label: 'System prompt', tokens: 100 },
  { id: 'conversation', label: 'Conversation', tokens: 300 },
  { id: 'mcp', label: 'MCP', tokens: 0 }
]

test('splits the conversation and adds up to the measured total', () => {
  const rows = p.contextRows(categories, { reasoning: 600, tool_results: 300, tool_calls: 0, messages: 300 }, 800, false)
  assert.deepEqual(rows.map(r => r.id), ['reasoning', 'system_prompt', 'tool_results', 'messages'])
  near(rows.reduce((s, r) => s + r.tokens, 0), 800)
  near(rows[0].tokens, 300)
})

test('mid-turn the last request sizes the conversation', () => {
  const rows = p.contextRows(categories, { reasoning: 1200, tool_results: 0, tool_calls: 0, messages: 0 }, 400, true)
  near(rows.find(r => r.id === 'reasoning').tokens, 300)
})

test('keeps one conversation row when nothing was measured', () => {
  assert.deepEqual(p.contextRows(categories, null, 400, false).map(r => r.id), ['conversation', 'system_prompt'])
  assert.deepEqual(p.contextRows(undefined, null, 0, false), [])
})

test('uses the fuller totals and flags partial timing', () => {
  const stored = { api_calls: 10, input_tokens: 70, output_tokens: 5, cache_read_tokens: 930, cache_write_tokens: 0 }
  const tracked = { calls: 4, input_tokens: 1, output_tokens: 1, cache_read_tokens: 1, cache_write_tokens: 0 }
  const all = p.usageTotals(stored, tracked)
  assert.equal(all.partial, true)
  near(all.hit, 93)
  assert.equal(p.usageTotals(null, tracked).partial, false)
  assert.equal(p.usageTotals(null, null), null)
})
