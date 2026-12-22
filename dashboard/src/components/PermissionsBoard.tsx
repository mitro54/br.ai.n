import {
  AlertTriangle,
  Ban,
  CheckCircle2,
  GripVertical,
  Lock,
  RefreshCw,
  Search,
  Shield,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
} from 'lucide-react'
import { useCallback, useEffect, useMemo, useState } from 'react'
import { cortexApi } from '../api/client'
import type { ActionPolicyBoard, ActionPolicyItem, ActionPolicyTier, PendingApprovalItem } from '../types/cortex'

interface PermissionsBoardProps {
  onToast: (msg: string) => void
  onPendingCountChange?: (count: number) => void
}

const COLUMNS: Array<{
  tier: ActionPolicyTier
  title: string
  subtitle: string
  accent: string
  badgeClass: string
  dropBorder: string
  icon: typeof ShieldCheck
}> = [
  {
    tier: 'auto_allow',
    title: 'Auto-Allow',
    subtitle: 'Runs automatically on untainted owner requests',
    accent: 'text-emerald-300',
    badgeClass: 'bg-emerald-500/15 text-emerald-300 ring-1 ring-emerald-500/30',
    dropBorder: 'border-emerald-400 bg-emerald-950/20',
    icon: CheckCircle2,
  },
  {
    tier: 'ask_once',
    title: 'Ask Once',
    subtitle: 'Confirms once per session, then runs smoothly',
    accent: 'text-cyan-300',
    badgeClass: 'bg-cyan-500/15 text-cyan-300 ring-1 ring-cyan-500/30',
    dropBorder: 'border-cyan-400 bg-cyan-950/20',
    icon: Shield,
  },
  {
    tier: 'always_approve',
    title: 'Always Approve',
    subtitle: 'Requires explicit owner confirmation every time',
    accent: 'text-amber-300',
    badgeClass: 'bg-amber-500/15 text-amber-300 ring-1 ring-amber-500/30',
    dropBorder: 'border-amber-400 bg-amber-950/20',
    icon: ShieldAlert,
  },
  {
    tier: 'blocked',
    title: 'Blocked',
    subtitle: 'Hard-disabled in Python ActionPolicyGate',
    accent: 'text-rose-300',
    badgeClass: 'bg-rose-500/15 text-rose-300 ring-1 ring-rose-500/30',
    dropBorder: 'border-rose-400 bg-rose-950/20',
    icon: Ban,
  },
]

const TIER_LABELS: Record<ActionPolicyTier, string> = {
  auto_allow: 'Auto-Allow',
  ask_once: 'Ask Once',
  always_approve: 'Always Approve',
  blocked: 'Blocked',
}

export function PermissionsBoard({ onToast, onPendingCountChange }: PermissionsBoardProps) {
  const [board, setBoard] = useState<ActionPolicyBoard | null>(null)
  const [approvals, setApprovals] = useState<PendingApprovalItem[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const [search, setSearch] = useState('')
  const [category, setCategory] = useState<string>('All')
  const [draggingCap, setDraggingCap] = useState<string | null>(null)
  const [dragOverTier, setDragOverTier] = useState<ActionPolicyTier | null>(null)

  const refresh = useCallback(async () => {
    try {
      const [pol, apr] = await Promise.all([
        cortexApi.getHumanPolicies(),
        cortexApi.listHumanApprovals('pending'),
      ])
      setBoard(pol)
      setApprovals(apr.approvals ?? [])
      onPendingCountChange?.((apr.approvals ?? []).length)
      setError(null)
    } catch (e) {
      setError(e instanceof Error ? e.message : 'hu.ma.n Body is offline or unreachable.')
    } finally {
      setLoading(false)
    }
  }, [onPendingCountChange])

  useEffect(() => {
    void refresh()
    const timer = window.setInterval(() => void refresh(), 5000)
    return () => window.clearInterval(timer)
  }, [refresh])

  const categories = useMemo(() => {
    if (!board) return ['All']
    const set = new Set<string>(board.actions.map((a) => a.category))
    return ['All', ...Array.from(set)]
  }, [board])

  const filteredActions = useMemo(() => {
    if (!board) return []
    const q = search.trim().toLowerCase()
    return board.actions.filter((item) => {
      if (category !== 'All' && item.category !== category) return false
      if (!q) return true
      return (
        item.capability.toLowerCase().includes(q) ||
        item.description.toLowerCase().includes(q) ||
        item.organ.toLowerCase().includes(q) ||
        item.category.toLowerCase().includes(q)
      )
    })
  }, [board, category, search])

  const moveCapability = async (cap: string, targetTier: ActionPolicyTier) => {
    if (!board) return
    const existing = board.actions.find((a) => a.capability === cap)
    if (!existing) return
    if (existing.sandbox_blocked && targetTier !== 'blocked') {
      onToast(`'${cap}' is locked in Blocked while Strict Sandbox-Only Mode is active.`)
      return
    }
    if (existing.configured_tier === targetTier) return

    setSaving(true)
    try {
      const updated = await cortexApi.updateHumanPolicies({
        action_policies: { [cap]: targetTier },
        persist: true,
      })
      setBoard(updated)
      onToast(`Moved ${cap} -> ${TIER_LABELS[targetTier]}${updated.persisted ? ' (saved to human.toml)' : ''}`)
    } catch (e) {
      onToast(`Policy update failed: ${e instanceof Error ? e.message : String(e)}`)
    } finally {
      setSaving(false)
    }
  }

  const updateDefaultNewPolicy = async (tier: ActionPolicyTier) => {
    setSaving(true)
    try {
      const updated = await cortexApi.updateHumanPolicies({
        default_new_action_policy: tier,
        persist: true,
      })
      setBoard(updated)
      onToast(`Default policy for new/forged actions set to ${TIER_LABELS[tier]}.`)
    } catch (e) {
      onToast(`Failed to update default policy: ${e instanceof Error ? e.message : String(e)}`)
    } finally {
      setSaving(false)
    }
  }

  const toggleSandboxMode = async (enabled: boolean) => {
    setSaving(true)
    try {
      const updated = await cortexApi.updateHumanPolicies({
        sandbox_only_mode: enabled,
        persist: true,
      })
      setBoard(updated)
      onToast(`Strict Sandbox-Only Mode ${enabled ? 'ENABLED' : 'DISABLED'}.`)
    } catch (e) {
      onToast(`Failed to toggle sandbox mode: ${e instanceof Error ? e.message : String(e)}`)
    } finally {
      setSaving(false)
    }
  }

  const handleApprovalDecision = async (item: PendingApprovalItem, decision: 'approve' | 'deny') => {
    setSaving(true)
    try {
      await cortexApi.decideHumanApproval(item.approval_id, decision, false)
      if (decision === 'approve' && item.capability === 'edge.wake_desktop') {
        onToast(`Approved ${item.approval_id}. Waking Desktop PC...`)
        try {
          const w = await cortexApi.wakeDesktop()
          onToast(`Desktop wake: ${w.message}`)
        } catch (we) {
          onToast(`Approved, but wake reported: ${we instanceof Error ? we.message : String(we)}`)
        }
      } else {
        onToast(`${decision === 'approve' ? 'Approved' : 'Denied'} ${item.capability} (${item.approval_id}).`)
      }
      await refresh()
    } catch (e) {
      onToast(`Decision failed: ${e instanceof Error ? e.message : String(e)}`)
    } finally {
      setSaving(false)
    }
  }

  if (loading && !board) {
    return (
      <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-6 text-sm text-slate-400">
        Loading hu.ma.n Action Permissions &amp; Approvals...
      </div>
    )
  }

  if (error && !board) {
    return (
      <div className="space-y-3 rounded-xl border border-amber-500/30 bg-amber-950/20 p-5 text-sm text-amber-200">
        <div className="flex items-center gap-2 font-semibold">
          <AlertTriangle className="h-4 w-4 shrink-0" />
          hu.ma.n Body Coordinator is currently unreachable
        </div>
        <p className="text-xs text-amber-200/80">{error}</p>
        <p className="text-xs text-slate-300">
          Start <code className="rounded bg-slate-900 px-1.5 py-0.5 text-cyan-300">uv run human up</code> on your
          Always-On Hub (Raspberry Pi) or local PC, and verify{' '}
          <code className="rounded bg-slate-900 px-1.5 py-0.5 text-cyan-300">HUMAN_BODY_URL</code> +{' '}
          <code className="rounded bg-slate-900 px-1.5 py-0.5 text-cyan-300">HUMAN_BUS_TOKEN</code> in{' '}
          <code className="rounded bg-slate-900 px-1.5 py-0.5 text-cyan-300">.env</code>.
        </p>
        <button
          onClick={() => void refresh()}
          className="inline-flex items-center gap-1.5 rounded-lg bg-slate-800 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-700"
        >
          <RefreshCw className="h-3.5 w-3.5" /> Retry Connection
        </button>
      </div>
    )
  }

  return (
    <div className="space-y-5">
      {/* Live Pending Approvals Queue */}
      {approvals.length > 0 && (
        <section className="rounded-xl border border-amber-500/40 bg-amber-950/25 p-4">
          <div className="mb-3 flex items-center justify-between gap-2">
            <div className="flex items-center gap-2 text-sm font-semibold text-amber-200">
              <ShieldAlert className="h-4 w-4 text-amber-400" />
              Pending Owner Approvals ({approvals.length})
            </div>
            <span className="text-[11px] text-amber-300/80">Synced live with Telegram (/approvals)</span>
          </div>
          <div className="space-y-2.5">
            {approvals.map((apr) => (
              <div
                key={apr.approval_id}
                className="flex flex-col gap-3 rounded-lg border border-amber-500/30 bg-slate-950/70 p-3 sm:flex-row sm:items-center sm:justify-between"
              >
                <div className="min-w-0 space-y-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <code className="rounded bg-slate-800 px-1.5 py-0.5 text-xs font-semibold text-cyan-300">
                      {apr.capability}
                    </code>
                    <span className="text-[11px] text-slate-400">{apr.approval_id}</span>
                    {apr.tainted && (
                      <span className="rounded-full bg-rose-500/20 px-2 py-0.5 text-[10px] font-semibold text-rose-300 ring-1 ring-rose-500/40">
                        TAINTED TURN ({apr.taint_sources.join(', ') || 'external'})
                      </span>
                    )}
                  </div>
                  <p className="text-xs text-slate-300">{apr.reason}</p>
                </div>
                <div className="flex shrink-0 items-center gap-2">
                  <button
                    disabled={saving}
                    onClick={() => void handleApprovalDecision(apr, 'approve')}
                    className="rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-emerald-500 disabled:opacity-50"
                  >
                    {apr.capability === 'edge.wake_desktop' ? 'Approve & Wake PC' : 'Approve'}
                  </button>
                  <button
                    disabled={saving}
                    onClick={() => void handleApprovalDecision(apr, 'deny')}
                    className="rounded-lg bg-slate-800 px-3 py-1.5 text-xs font-medium text-rose-300 ring-1 ring-rose-500/30 hover:bg-rose-950/60 disabled:opacity-50"
                  >
                    Deny
                  </button>
                </div>
              </div>
            ))}
          </div>
        </section>
      )}

      {/* Top Controls & Safety Invariants Bar */}
      {board && (
        <section className="space-y-4 rounded-xl border border-slate-800 bg-slate-900/60 p-4">
          <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <div>
              <div className="flex flex-wrap items-center gap-2">
                <h2 className="text-base font-semibold text-slate-100">Action Permission Matrix</h2>
                <span className="rounded-full bg-cyan-500/15 px-2.5 py-0.5 text-[11px] font-medium text-cyan-300 ring-1 ring-cyan-500/30">
                  role: {board.node_role}
                </span>
                <span className="rounded-full bg-slate-800 px-2.5 py-0.5 text-[11px] text-slate-300">
                  {board.actions.length} capabilities
                </span>
              </div>
              <p className="mt-1 text-xs text-slate-400">
                Drag and drop any action between columns (or use the tier picker on mobile). Changes apply immediately
                in Python&apos;s deterministic <code className="text-cyan-300">ActionPolicyGate</code> and persist to{' '}
                <code className="text-cyan-300">human.toml</code>.
              </p>
            </div>
            <button
              onClick={() => void refresh()}
              className="inline-flex items-center justify-center gap-1.5 self-start rounded-lg border border-slate-700 bg-slate-800/80 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-800"
            >
              <RefreshCw className="h-3.5 w-3.5" /> Refresh
            </button>
          </div>

          {/* Global Safety Toggles */}
          <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
            <div className="flex items-center justify-between gap-3 rounded-lg border border-slate-800 bg-slate-950/60 p-3">
              <div>
                <div className="text-xs font-medium text-slate-200">Strict Sandbox-Only Mode</div>
                <div className="text-[11px] text-slate-400">Locks all host-mutating actions into Blocked</div>
              </div>
              <button
                disabled={saving}
                onClick={() => void toggleSandboxMode(!board.sandbox_only_mode)}
                className={`rounded-full px-3 py-1 text-xs font-semibold transition ${
                  board.sandbox_only_mode
                    ? 'bg-cyan-500 text-slate-950'
                    : 'bg-slate-800 text-slate-300 hover:bg-slate-700'
                }`}
              >
                {board.sandbox_only_mode ? 'ON' : 'OFF'}
              </button>
            </div>

            <div className="flex items-center justify-between gap-3 rounded-lg border border-slate-800 bg-slate-950/60 p-3">
              <div>
                <div className="flex items-center gap-1 text-xs font-medium text-slate-200">
                  <Sparkles className="h-3.5 w-3.5 text-cyan-400" />
                  Default for New / Forged Actions
                </div>
                <div className="text-[11px] text-slate-400">Applies to future organs &amp; forged skills</div>
              </div>
              <select
                disabled={saving}
                value={board.default_new_action_policy}
                onChange={(e) => void updateDefaultNewPolicy(e.target.value as ActionPolicyTier)}
                className="rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1 text-xs text-slate-100"
              >
                {COLUMNS.map((c) => (
                  <option key={c.tier} value={c.tier}>
                    {c.title}
                  </option>
                ))}
              </select>
            </div>

            <div className="flex items-start gap-2 rounded-lg border border-emerald-500/20 bg-emerald-950/15 p-3">
              <Lock className="mt-0.5 h-4 w-4 shrink-0 text-emerald-400" />
              <div className="text-[11px] leading-relaxed text-emerald-200/90">
                <strong>Immutable Safety Floor:</strong> Tainted external inputs (web pages, voicemails, untrusted
                audio) ALWAYS require explicit owner approval for protected actions, even if set to Auto-Allow.
              </div>
            </div>
          </div>

          {/* Search & Category Filters */}
          <div className="flex flex-col gap-2.5 sm:flex-row sm:items-center">
            <div className="relative flex-1">
              <Search className="pointer-events-none absolute top-2.5 left-3 h-3.5 w-3.5 text-slate-500" />
              <input
                type="text"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="Filter actions (e.g. wake_desktop, browser, paid, host_shell)..."
                className="w-full rounded-lg border border-slate-700 bg-slate-950 py-1.5 pr-3 pl-8 text-xs text-slate-100 placeholder:text-slate-500 focus:border-cyan-500 focus:outline-none"
              />
            </div>
            <div className="flex flex-wrap gap-1.5">
              {categories.map((cat) => (
                <button
                  key={cat}
                  onClick={() => setCategory(cat)}
                  className={`rounded-md px-2.5 py-1 text-[11px] font-medium transition ${
                    category === cat
                      ? 'bg-cyan-500/20 text-cyan-300 ring-1 ring-cyan-500/40'
                      : 'bg-slate-800/70 text-slate-400 hover:bg-slate-800 hover:text-slate-200'
                  }`}
                >
                  {cat}
                </button>
              ))}
            </div>
          </div>
        </section>
      )}

      {/* 4-Column Drag-and-Drop Kanban Permission Board */}
      {board && (
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-4">
          {COLUMNS.map((col) => {
            const Icon = col.icon
            const colItems = filteredActions.filter((a) => a.tier === col.tier)
            const isOver = dragOverTier === col.tier

            return (
              <div
                key={col.tier}
                onDragOver={(e) => {
                  e.preventDefault()
                  if (dragOverTier !== col.tier) setDragOverTier(col.tier)
                }}
                onDragLeave={() => {
                  if (dragOverTier === col.tier) setDragOverTier(null)
                }}
                onDrop={(e) => {
                  e.preventDefault()
                  const cap = e.dataTransfer.getData('text/plain') || draggingCap
                  setDragOverTier(null)
                  setDraggingCap(null)
                  if (cap) void moveCapability(cap, col.tier)
                }}
                className={`flex min-h-[260px] flex-col rounded-xl border p-3 transition ${
                  isOver ? col.dropBorder : 'border-slate-800 bg-slate-900/40'
                }`}
              >
                <div className="mb-3 border-b border-slate-800/80 pb-2.5">
                  <div className="flex items-center justify-between gap-2">
                    <div className={`flex items-center gap-1.5 text-sm font-semibold ${col.accent}`}>
                      <Icon className="h-4 w-4 shrink-0" />
                      {col.title}
                    </div>
                    <span className={`rounded-full px-2 py-0.5 text-[11px] font-semibold ${col.badgeClass}`}>
                      {colItems.length}
                    </span>
                  </div>
                  <p className="mt-1 text-[11px] text-slate-400">{col.subtitle}</p>
                </div>

                <div className="flex-1 space-y-2.5">
                  {colItems.length === 0 ? (
                    <div className="rounded-lg border border-dashed border-slate-800 p-4 text-center text-[11px] text-slate-500">
                      Drop actions here
                    </div>
                  ) : (
                    colItems.map((item: ActionPolicyItem) => (
                      <div
                        key={item.capability}
                        draggable={!item.sandbox_blocked}
                        onDragStart={(e) => {
                          setDraggingCap(item.capability)
                          e.dataTransfer.setData('text/plain', item.capability)
                          e.dataTransfer.effectAllowed = 'move'
                        }}
                        onDragEnd={() => {
                          setDraggingCap(null)
                          setDragOverTier(null)
                        }}
                        className={`group rounded-lg border bg-slate-950/90 p-2.5 transition ${
                          item.sandbox_blocked
                            ? 'cursor-not-allowed border-rose-500/30 opacity-85'
                            : 'cursor-grab border-slate-800 hover:border-cyan-500/40 active:cursor-grabbing'
                        } ${draggingCap === item.capability ? 'opacity-50 ring-1 ring-cyan-400' : ''}`}
                      >
                        <div className="flex items-start justify-between gap-1.5">
                          <div className="flex min-w-0 items-center gap-1">
                            {!item.sandbox_blocked ? (
                              <GripVertical className="h-3.5 w-3.5 shrink-0 text-slate-600 group-hover:text-slate-400" />
                            ) : (
                              <Lock className="h-3.5 w-3.5 shrink-0 text-rose-400" />
                            )}
                            <code className="truncate text-xs font-semibold text-slate-100">{item.capability}</code>
                          </div>
                          <span
                            className={`shrink-0 rounded px-1.5 py-0.5 text-[10px] font-medium ${
                              item.attached
                                ? 'bg-emerald-500/15 text-emerald-300'
                                : 'bg-slate-800 text-slate-400'
                            }`}
                          >
                            {item.organ}
                          </span>
                        </div>

                        <p className="mt-1.5 text-[11px] leading-snug text-slate-400">{item.description}</p>

                        <div className="mt-2 flex flex-wrap items-center justify-between gap-1.5">
                          <div className="flex flex-wrap gap-1">
                            {item.taint_protected && (
                              <span
                                title="Protected by immutable taint safety floor on untrusted inputs"
                                className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-emerald-300"
                              >
                                taint-safe
                              </span>
                            )}
                            {item.forged && (
                              <span className="rounded bg-purple-500/20 px-1.5 py-0.5 text-[10px] text-purple-300">
                                forged
                              </span>
                            )}
                            {item.sandbox_blocked && (
                              <span className="rounded bg-rose-500/20 px-1.5 py-0.5 text-[10px] font-semibold text-rose-300">
                                sandbox-locked
                              </span>
                            )}
                          </div>

                          {/* Touch / mobile quick-move selector */}
                          <select
                            aria-label={`Set permission tier for ${item.capability}`}
                            disabled={saving || item.sandbox_blocked}
                            value={item.tier}
                            onChange={(e) => void moveCapability(item.capability, e.target.value as ActionPolicyTier)}
                            className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-[10px] text-slate-300 disabled:opacity-50"
                          >
                            {COLUMNS.map((c) => (
                              <option key={c.tier} value={c.tier}>
                                {c.title}
                              </option>
                            ))}
                          </select>
                        </div>
                      </div>
                    ))
                  )}
                </div>
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}
