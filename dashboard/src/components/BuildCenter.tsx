import {
  Activity,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Compass,
  FileText,
  FolderGit2,
  Lock,
  Pause,
  Play,
  Radio,
  RefreshCw,
  Rocket,
  Sparkles,
  Terminal,
} from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { cortexApi } from '../api/client'
import type {
  ActivityEvent,
  AgentStatusCard,
  ProjectBuildState,
  ProjectListItem,
  SwarmActivitySnapshot,
} from '../types/cortex'

interface Props {
  onToast: (msg: string) => void
}

const AGENT_STATUS_STYLES: Record<string, { dot: string; badge: string }> = {
  thinking: { dot: 'bg-cyan-400 animate-pulse', badge: 'bg-cyan-500/15 text-cyan-300' },
  tool_call: { dot: 'bg-amber-400 animate-pulse', badge: 'bg-amber-500/15 text-amber-300' },
  verifying: { dot: 'bg-violet-400 animate-pulse', badge: 'bg-violet-500/15 text-violet-300' },
  queued: { dot: 'bg-slate-400', badge: 'bg-slate-800 text-slate-300' },
  completed: { dot: 'bg-emerald-400', badge: 'bg-emerald-500/15 text-emerald-300' },
  failed: { dot: 'bg-rose-400', badge: 'bg-rose-500/15 text-rose-300' },
  paused: { dot: 'bg-amber-400', badge: 'bg-amber-500/15 text-amber-300' },
}

interface ProjectReviewSummary {
  project_name: string
  lifecycle: string
  workspace_path: string
  steps_completed: number
  steps_total: number
  files_created: string[]
  has_readme: boolean
  runnable_now: boolean
  test_command: string
  status_summary: string
  next_phase: { phase: number; title: string; description: string } | null
  markdown: string
}

export function BuildCenter({ onToast }: Props) {
  const [projects, setProjects] = useState<ProjectListItem[]>([])
  const [selected, setSelected] = useState<ProjectBuildState | null>(null)
  const [review, setReview] = useState<ProjectReviewSummary | null>(null)
  const [sandboxOnly, setSandboxOnly] = useState(false)
  const [exportModalOpen, setExportModalOpen] = useState(false)
  const [exporting, setExporting] = useState(false)
  const [newName, setNewName] = useState('')
  const [newGoal, setNewGoal] = useState('')
  const [redirectText, setRedirectText] = useState('')

  // Live Swarm & Agent Activity Feed state
  const [agents, setAgents] = useState<AgentStatusCard[]>([])
  const [events, setEvents] = useState<ActivityEvent[]>([])
  const [liveConnected, setLiveConnected] = useState(false)
  const [feedExpanded, setFeedExpanded] = useState(true)
  const [filterToSelected, setFilterToSelected] = useState(false)
  const selectedNameRef = useRef<string | null>(null)

  useEffect(() => {
    selectedNameRef.current = selected?.project_name ?? null
  }, [selected?.project_name])

  const loadProjects = async () => {
    try {
      const res = await cortexApi.listProjects()
      setProjects(res.projects)
    } catch (e) {
      onToast(`Projects load error: ${(e as Error).message}`)
    }
  }

  const openProject = async (name: string) => {
    try {
      const [st, rev] = await Promise.all([
        cortexApi.getProjectState(name),
        cortexApi.getProjectReview(name).catch(() => null),
      ])
      setSelected(st)
      setReview(rev)
    } catch (e) {
      onToast(`Error: ${(e as Error).message}`)
    }
  }

  const refreshCheckpointSnapshot = async () => {
    try {
      const snap = await cortexApi.getSwarmActivity(filterToSelected ? (selected?.project_name ?? '') : '')
      setAgents(snap.agents)
      setEvents(snap.events)
    } catch {
      // Ignore transient offline polls
    }
  }

  useEffect(() => {
    void loadProjects()
    void cortexApi
      .getHumanPolicies()
      .then((p) => setSandboxOnly(Boolean(p.sandbox_only_mode)))
      .catch(() => {})
  }, [])

  // Subscribe to live SSE agent/swarm feed (only reconnect when active project filter actually changes)
  const sseProject = filterToSelected ? (selected?.project_name ?? '') : ''
  useEffect(() => {
    const qs = sseProject ? `?project=${encodeURIComponent(sseProject)}` : ''
    const es = new EventSource(`/api/v1/control/swarm/events${qs}`)

    es.onopen = () => setLiveConnected(true)
    es.onerror = () => setLiveConnected(false)

    es.addEventListener('snapshot', (ev) => {
      try {
        const snap = JSON.parse((ev as MessageEvent).data) as SwarmActivitySnapshot
        setAgents(snap.agents ?? [])
        setEvents(snap.events ?? [])
        setLiveConnected(true)
      } catch {
        // ignore parse errors
      }
    })

    es.addEventListener('agent', (ev) => {
      try {
        const payload = JSON.parse((ev as MessageEvent).data) as { agent: AgentStatusCard }
        const card = payload.agent
        if (!card) return
        setAgents((prev) => {
          const rest = prev.filter((a) => a.agent_id !== card.agent_id)
          return [card, ...rest].slice(0, 40)
        })
      } catch {
        // ignore
      }
    })

    es.addEventListener('event', (ev) => {
      try {
        const payload = JSON.parse((ev as MessageEvent).data) as { event: ActivityEvent }
        const item = payload.event
        if (!item) return
        setEvents((prev) => [...prev, item].slice(-120))
        if (['completed', 'failed', 'checkpoint', 'swarm_batch'].includes(item.kind)) {
          void loadProjects()
          if (selectedNameRef.current && item.project_name === selectedNameRef.current) {
            void openProject(selectedNameRef.current)
          }
        }
      } catch {
        // ignore
      }
    })

    return () => {
      es.close()
      setLiveConnected(false)
    }
  }, [sseProject])

  const createPlan = async () => {
    if (!newName.trim() || !newGoal.trim()) return
    try {
      const st = await cortexApi.generatePlan(newName.trim(), newGoal.trim())
      setSelected(st)
      setNewName('')
      setNewGoal('')
      void loadProjects()
      onToast(`Action Plan generated for ${st.project_name}`)
    } catch (e) {
      onToast(`Plan error: ${(e as Error).message}`)
    }
  }

  const updateOption = async (optId: string, val: string) => {
    if (!selected) return
    try {
      const st = await cortexApi.modifyPlan(selected.project_name, { options: { [optId]: val } })
      setSelected(st)
    } catch (e) {
      onToast(`Error: ${(e as Error).message}`)
    }
  }

  const activeAgentsCount = agents.filter((a) =>
    ['queued', 'thinking', 'tool_call', 'verifying'].includes(a.status),
  ).length

  return (
    <div className="space-y-4 sm:space-y-6">
      {/* Live Swarm & Subagent Activity Feed / Quick Checkpoint Bar */}
      <section className="min-w-0 rounded-xl border border-slate-800 bg-slate-900/60 p-3.5 sm:p-4">
        <div className="flex flex-wrap items-center justify-between gap-2.5 sm:gap-3">
          <div className="flex min-w-0 flex-wrap items-center gap-2">
            <Radio className={`h-4 w-4 shrink-0 ${liveConnected ? 'text-emerald-400' : 'text-slate-500'}`} />
            <h2 className="text-sm font-semibold text-white">Live Agent &amp; Swarm Activity</h2>
            <span
              className={`rounded-full px-2 py-0.5 font-mono text-[10px] ${
                activeAgentsCount > 0
                  ? 'bg-cyan-500/20 text-cyan-300'
                  : 'bg-slate-800 text-slate-400'
              }`}
            >
              {activeAgentsCount > 0 ? `${activeAgentsCount} active` : 'idle'}
            </span>
            <span className="text-[11px] text-slate-500">
              {liveConnected ? 'SSE live stream' : 'reconnecting...'}
            </span>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {selected && (
              <label className="flex cursor-pointer items-center gap-1.5 text-[11px] text-slate-400">
                <input
                  type="checkbox"
                  checked={filterToSelected}
                  onChange={(e) => setFilterToSelected(e.target.checked)}
                  className="rounded border-slate-700 bg-slate-950"
                />
                Only {selected.project_name}
              </label>
            )}
            <button
              onClick={() => void refreshCheckpointSnapshot()}
              title="Fetch instant checkpoint snapshot"
              className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-950 px-2 py-1 text-[11px] text-slate-300 hover:bg-slate-800"
            >
              <RefreshCw className="h-3 w-3" /> Checkpoint
            </button>
            <button
              onClick={() => setFeedExpanded((v) => !v)}
              className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-950 px-2 py-1 text-[11px] text-slate-300 hover:bg-slate-800"
            >
              {feedExpanded ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
              {feedExpanded ? 'Compact' : 'Live Feed'}
            </button>
          </div>
        </div>

        {/* Agent cards (always visible as quick checkpoint even when live log is collapsed) */}
        {agents.length > 0 ? (
          <div className="mt-3 grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
            {agents.slice(0, 9).map((a) => {
              const st = AGENT_STATUS_STYLES[a.status] ?? AGENT_STATUS_STYLES.queued
              return (
                <div key={a.agent_id} className="rounded-lg border border-slate-800 bg-slate-950/70 p-2.5">
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex min-w-0 items-center gap-1.5">
                      <span className={`h-2 w-2 shrink-0 rounded-full ${st.dot}`} />
                      <span className="truncate font-mono text-[11px] font-semibold text-white">{a.role}</span>
                      <span className="truncate font-mono text-[10px] text-slate-500">({a.step_id})</span>
                    </div>
                    <span className={`shrink-0 rounded px-1.5 py-0.5 font-mono text-[10px] ${st.badge}`}>
                      {a.status}
                    </span>
                  </div>
                  <div className="mt-1 flex items-center justify-between gap-2 font-mono text-[10px] text-slate-400">
                    <span className="truncate">
                      {a.target === 'paid' ? '☁️' : '🖥️'} {a.model}
                    </span>
                    <span className="shrink-0">
                      {a.tool_calls_count} tools · {a.elapsed_s}s
                    </span>
                  </div>
                  {a.current_action && (
                    <p className="mt-1 truncate font-mono text-[10px] text-cyan-200/90">{a.current_action}</p>
                  )}
                </div>
              )
            })}
          </div>
        ) : (
          <p className="mt-2 text-xs text-slate-500">
            No active agents right now. Approve a build phase or launch a swarm to watch each agent&apos;s reasoning, tool calls, and test verification live here.
          </p>
        )}

        {/* Expandable live chronological feed */}
        {feedExpanded && events.length > 0 && (
          <div className="mt-3 max-h-44 overflow-y-auto rounded-lg border border-slate-800/80 bg-slate-950/90 p-2.5 font-mono text-[11px]">
            {[...events].reverse().slice(0, 40).map((ev) => (
              <div key={ev.id} className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5 border-b border-slate-900 py-1 last:border-0">
                <span className="shrink-0 text-[10px] text-slate-600">
                  {new Date(ev.ts * 1000).toLocaleTimeString()}
                </span>
                <span className="shrink-0 rounded bg-slate-800 px-1 py-0.5 text-[9px] text-cyan-300">
                  {ev.role}
                </span>
                <span className="min-w-0 break-words text-slate-300">{ev.message}</span>
              </div>
            ))}
          </div>
        )}
      </section>

      <div className="grid gap-4 sm:gap-6 lg:grid-cols-3">
        <div className="min-w-0 space-y-4">
          <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
            <h2 className="mb-3 flex items-center gap-2 text-sm font-semibold text-white">
              <Sparkles className="h-4 w-4 text-cyan-400" /> New or Existing Project Plan
            </h2>
            <div className="space-y-2.5">
              <input
                value={newName}
                onChange={(e) => setNewName(e.target.value)}
                placeholder="project-slug (reuses existing if present)"
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white placeholder:text-slate-500"
              />
              <textarea
                value={newGoal}
                onChange={(e) => setNewGoal(e.target.value)}
                rows={3}
                placeholder="Describe what to build or extend..."
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white placeholder:text-slate-500"
              />
              <button
                onClick={() => void createPlan()}
                className="w-full rounded-lg bg-cyan-600 py-2 text-xs font-medium text-white hover:bg-cyan-500"
              >
                Generate Editable Action Plan
              </button>
            </div>
          </section>

          <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
            <h2 className="mb-3 flex items-center gap-2 text-sm font-semibold text-white">
              <FolderGit2 className="h-4 w-4 text-emerald-400" /> Managed Projects ({projects.length})
            </h2>
            <div className="space-y-2">
              {projects.length === 0 && <p className="text-xs text-slate-500">No projects yet.</p>}
              {projects.map((p) => (
                <button
                  key={p.name}
                  onClick={() => void openProject(p.name)}
                  className={`w-full rounded-lg border p-2.5 text-left transition ${
                    selected?.project_name === p.name
                      ? 'border-cyan-500/60 bg-cyan-500/10'
                      : 'border-slate-800 bg-slate-950/60 hover:border-slate-700'
                  }`}
                >
                  <div className="flex items-center justify-between">
                    <span className="font-mono text-xs font-semibold text-white">{p.name}</span>
                    <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-slate-300">{p.lifecycle}</span>
                  </div>
                  <div className="mt-1 text-[11px] text-slate-400">
                    Steps: {p.steps_completed}/{p.steps_total}
                  </div>
                </button>
              ))}
            </div>
          </section>
        </div>

        <section className="min-w-0 rounded-xl border border-slate-800 bg-slate-900/60 p-3.5 sm:p-5 lg:col-span-2">
          {!selected ? (
            <div className="flex min-h-[12rem] flex-col items-center justify-center gap-2 px-4 text-center text-xs text-slate-500 sm:h-64 sm:text-sm">
              <Activity className="h-5 w-5 text-slate-600" />
              <span>Select a project or generate an Action Plan to inspect checkpoints, options &amp; component audits.</span>
            </div>
          ) : (
            <div className="space-y-5">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div className="min-w-0">
                  <h2 className="break-words font-mono text-base font-semibold text-white sm:text-lg">
                    {selected.project_name}
                  </h2>
                  <p className="break-words text-xs text-slate-400">{selected.goal}</p>
                </div>
                <div className="flex flex-wrap gap-2">
                  {selected.lifecycle === 'awaiting_plan_approval' && (() => {
                    const scopeOpt = selected.options.find((o) => o.id === 'execution_scope')?.selected ?? 'phase_1_checkpoint'
                    const wantsAll = scopeOpt === 'all_phases'
                    return (
                      <>
                        <button
                          onClick={async () => {
                            const updated = await cortexApi.approvePlan(selected.project_name, wantsAll)
                            setSelected(updated)
                            setReview(await cortexApi.getProjectReview(selected.project_name).catch(() => null))
                            void loadProjects()
                          }}
                          className="flex items-center gap-1 rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-emerald-500"
                        >
                          <Play className="h-3.5 w-3.5" />
                          {wantsAll ? 'Run All Phases' : 'Run Phase 1 Checkpoint'}
                        </button>
                        <button
                          onClick={async () => {
                            const updated = await cortexApi.approvePlan(selected.project_name, !wantsAll)
                            setSelected(updated)
                            setReview(await cortexApi.getProjectReview(selected.project_name).catch(() => null))
                            void loadProjects()
                          }}
                          className="rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs text-slate-200 hover:bg-slate-800"
                        >
                          {wantsAll ? 'Run Phase 1 Only' : 'Run All Phases'}
                        </button>
                      </>
                    )
                  })()}
                  {(selected.lifecycle === 'checkpoint_paused' || selected.lifecycle === 'paused') && (
                    <button
                      onClick={async () => {
                        const updated = await cortexApi.resumeBuild(selected.project_name, false)
                        setSelected(updated)
                        setReview(await cortexApi.getProjectReview(selected.project_name).catch(() => null))
                        void loadProjects()
                      }}
                      className="flex items-center gap-1 rounded-lg bg-cyan-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-cyan-500"
                    >
                      <Play className="h-3.5 w-3.5" /> Resume Next Phase
                    </button>
                  )}
                  <button
                    onClick={async () => {
                      setSelected(await cortexApi.pauseBuild(selected.project_name))
                      void loadProjects()
                    }}
                    className="flex items-center gap-1 rounded-lg border border-amber-700/60 bg-amber-950/40 px-3 py-1.5 text-xs text-amber-300 hover:bg-amber-900/40"
                  >
                    <Pause className="h-3.5 w-3.5" /> Pause
                  </button>
                  <button
                    title="Review & copy the built project out of br.ai.n staging (projects/<name>) to your standalone PC folder."
                    onClick={() => setExportModalOpen(true)}
                    className="flex items-center gap-1 rounded-lg border border-violet-700/60 bg-violet-950/40 px-3 py-1.5 text-xs text-violet-300 hover:bg-violet-900/40"
                  >
                    <Rocket className="h-3.5 w-3.5" />
                    Export to Host PC
                  </button>
                </div>
              </div>

              {sandboxOnly && (
                <div className="flex items-start gap-2 rounded-lg border border-cyan-500/30 bg-cyan-950/20 p-2.5 text-[11px] text-cyan-200/90">
                  <Lock className="mt-0.5 h-3.5 w-3.5 shrink-0 text-cyan-400" />
                  <span>
                    <strong>Strict Sandbox-Only Mode active:</strong> New build plans run strictly inside the isolated
                    Docker Sandbox. If you want to take a finished project out of staging onto your PC, click{' '}
                    <strong>Export to Host PC</strong> (asks explicit confirmation first and never executes code automatically).
                  </span>
                </div>
              )}

              {review && (review.steps_completed > 0 || review.files_created.length > 0) && (
                <div className="space-y-2.5 rounded-xl border border-emerald-500/30 bg-emerald-950/15 p-3.5">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5 text-xs font-semibold text-emerald-300">
                      <FileText className="h-4 w-4" />
                      Checkpoint Review &amp; How to Test ({review.steps_completed}/{review.steps_total} phases done)
                    </div>
                    <span
                      className={`rounded-full px-2 py-0.5 text-[10px] font-semibold ${
                        review.runnable_now
                          ? 'bg-emerald-500/20 text-emerald-300'
                          : 'bg-amber-500/20 text-amber-300'
                      }`}
                    >
                      {review.runnable_now ? 'Testable Now' : 'Scaffold Stage (Resume Next Phase)'}
                    </span>
                  </div>
                  <p className="text-xs text-slate-300">{review.status_summary}</p>
                  {review.test_command && (
                    <div className="flex items-center gap-2 rounded-lg border border-slate-800 bg-slate-950/80 px-2.5 py-2 font-mono text-[11px] text-cyan-300">
                      <Terminal className="h-3.5 w-3.5 shrink-0 text-slate-400" />
                      <code className="min-w-0 flex-1 break-all">{review.test_command}</code>
                    </div>
                  )}
                  <div className="text-[11px] text-slate-400">
                    <span className="font-medium text-slate-300">Files created ({review.files_created.length}): </span>
                    {review.files_created.length > 0
                      ? review.files_created.slice(0, 10).join(', ') +
                        (review.files_created.length > 10 ? ` (+${review.files_created.length - 10} more)` : '')
                      : 'none yet'}{' '}
                    <span className="text-slate-500">(saved to CHECKPOINT_REVIEW.md)</span>
                  </div>
                </div>
              )}

              {selected.options.length > 0 && (
                <div className="grid gap-2.5 sm:grid-cols-2">
                  {selected.options.map((opt) => (
                    <div key={opt.id} className="rounded-lg border border-slate-800 bg-slate-950/70 p-3">
                      <div className="text-xs font-medium text-slate-200">{opt.label}</div>
                      {opt.description && (
                        <p className="mt-0.5 text-[10px] leading-snug text-slate-400">{opt.description}</p>
                      )}
                      <select
                        value={opt.selected}
                        onChange={(e) => void updateOption(opt.id, e.target.value)}
                        className="mt-1.5 w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 text-xs text-cyan-300"
                      >
                        {opt.choices.map((c) => (
                          <option key={c} value={c}>
                            {c}
                          </option>
                        ))}
                      </select>
                    </div>
                  ))}
                </div>
              )}

              <div>
                <h3 className="mb-2 text-xs font-semibold uppercase tracking-wider text-slate-400">Action Plan Steps</h3>
                <div className="space-y-2">
                  {selected.steps.map((s) => {
                    const cleanTitle = s.title.replace(/^Phase\s+\d+\s*:\s*/i, '')
                    return (
                      <div key={s.id} className="rounded-lg border border-slate-800 bg-slate-950/60 p-3">
                        <div className="flex flex-wrap items-center justify-between gap-1.5 sm:gap-2">
                          <span className="min-w-0 break-words text-xs font-semibold text-white">
                            Phase {s.phase}: {cleanTitle}
                          </span>
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span className="rounded bg-slate-900 px-1.5 py-0.5 font-mono text-[9px] text-slate-400">
                              {s.worker_mode} · {s.subsystem}
                            </span>
                            <span className="rounded bg-slate-800 px-2 py-0.5 font-mono text-[10px] text-cyan-300">
                              {s.status}
                            </span>
                          </div>
                        </div>
                        <p className="mt-1 break-words text-[11px] text-slate-400">{s.description}</p>
                        {s.last_error && (
                          <p className="mt-1 break-words font-mono text-[10px] text-rose-300">Error: {s.last_error}</p>
                        )}
                      </div>
                    )
                  })}
                </div>
              </div>

              <div className="flex flex-col gap-2 sm:flex-row">
                <input
                  value={redirectText}
                  onChange={(e) => setRedirectText(e.target.value)}
                  placeholder="Steer / redirect build direction at any moment..."
                  className="min-w-0 flex-1 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white"
                />
                <button
                  onClick={async () => {
                    if (!redirectText.trim()) return
                    setSelected(await cortexApi.redirectBuild(selected.project_name, redirectText.trim()))
                    setRedirectText('')
                    onToast('Redirect instruction applied')
                  }}
                  className="flex items-center justify-center gap-1 rounded-lg bg-slate-800 px-3 py-2 text-xs font-medium text-cyan-300 hover:bg-slate-700 sm:shrink-0"
                >
                  <Compass className="h-3.5 w-3.5" /> Redirect
                </button>
              </div>

              {Object.keys(selected.components).length > 0 && (
                <div>
                  <h3 className="mb-2 flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-slate-400">
                    <CheckCircle2 className="h-3.5 w-3.5 text-emerald-400" /> Component Audit Status
                  </h3>
                  <div className="grid gap-2 sm:grid-cols-2">
                    {Object.values(selected.components).map((c) => (
                      <div key={c.path} className="min-w-0 rounded-lg border border-slate-800 bg-slate-950/60 p-2.5">
                        <div className="flex items-center justify-between gap-2">
                          <span className="min-w-0 truncate font-mono text-[11px] text-slate-200">{c.path}</span>
                          <span className="shrink-0 rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-emerald-300">
                            {c.status}
                          </span>
                        </div>
                        {c.reasons.length > 0 && (
                          <p className="mt-1 break-words text-[11px] text-slate-400">{c.reasons.join('; ')}</p>
                        )}
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </div>
          )}
        </section>
      </div>

      {/* Explicit Export Confirmation Modal */}
      {exportModalOpen && selected && (
        <div
          role="dialog"
          aria-modal="true"
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/80 p-4 backdrop-blur-sm"
        >
          <div className="max-h-[90vh] w-full max-w-lg space-y-4 overflow-y-auto rounded-xl border border-violet-500/40 bg-slate-900 p-5 shadow-2xl">
            <div className="flex items-center gap-2 text-sm font-semibold text-white">
              <Rocket className="h-4 w-4 text-violet-400" />
              Export &ldquo;{selected.project_name}&rdquo; Out of Sandbox Staging?
            </div>

            <div className="space-y-2.5 text-xs leading-relaxed text-slate-300">
              <p>
                <strong>What WILL happen:</strong>
              </p>
              <ul className="list-disc space-y-1 pl-5 text-slate-300">
                <li>
                  Copies the project files from <code className="text-cyan-300">{selected.project_dir}</code> to your
                  standalone host export directory (excluding internal <code>.brain/</code> build metadata).
                </li>
                <li>Leaves the staged copy inside <code>br.ai.n/projects/</code> intact so you can keep iterating.</li>
              </ul>

              <p className="pt-1">
                <strong>What will NOT happen:</strong>
              </p>
              <ul className="list-disc space-y-1 pl-5 text-slate-400">
                <li>No generated code is executed automatically on your host PC.</li>
                <li>No system packages are installed, and no <code>.env</code> secrets are copied or modified.</li>
                <li>Your <code>sandbox_only_mode</code> setting stays unchanged.</li>
              </ul>

              {sandboxOnly && (
                <div className="rounded-lg border border-amber-500/30 bg-amber-950/30 p-2.5 text-[11px] text-amber-200">
                  <strong>Sandbox-Only Reminder:</strong> You are exporting files generated inside isolation onto your
                  main PC. Review the exported files (and <code>CHECKPOINT_REVIEW.md</code>) before running them on the host.
                </div>
              )}
            </div>

            <div className="flex flex-wrap justify-end gap-2 pt-1">
              <button
                disabled={exporting}
                onClick={() => setExportModalOpen(false)}
                className="rounded-lg border border-slate-700 bg-slate-800 px-3.5 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-700 disabled:opacity-50"
              >
                Cancel
              </button>
              <button
                disabled={exporting}
                onClick={async () => {
                  setExporting(true)
                  try {
                    const res = await cortexApi.promoteProject(selected.project_name)
                    onToast(`Exported to ${res.exported_path}`)
                    setExportModalOpen(false)
                    void openProject(selected.project_name)
                  } catch (e) {
                    onToast(`Export failed: ${(e as Error).message}`)
                  } finally {
                    setExporting(false)
                  }
                }}
                className="flex items-center gap-1.5 rounded-lg bg-violet-600 px-3.5 py-1.5 text-xs font-semibold text-white hover:bg-violet-500 disabled:opacity-50"
              >
                <Rocket className="h-3.5 w-3.5" />
                {exporting ? 'Exporting...' : 'Confirm & Export Project'}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
