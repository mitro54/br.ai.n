import {
  Activity,
  Archive,
  Clock,
  Pause,
  Play,
  Plug,
  Plus,
  RefreshCw,
  RotateCcw,
  Sparkles,
  Trash2,
  Zap,
} from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'
import { cortexApi } from '../api/client'
import type {
  CompiledSkillItem,
  HeartJobItem,
  McpConnectorItem,
  ReflectionConfigState,
  ReflectionReport,
} from '../types/cortex'

interface Props {
  onToast: (msg: string) => void
}

type SubTab = 'heart' | 'skills' | 'connectors'

export function OrgansHub({ onToast }: Props) {
  const [subTab, setSubTab] = useState<SubTab>('heart')

  // he.ar.t state
  const [jobs, setJobs] = useState<HeartJobItem[]>([])
  const [heartOffline, setHeartOffline] = useState<string | null>(null)
  const [jobName, setJobName] = useState('')
  const [jobKind, setJobKind] = useState<'cron' | 'web_watch' | 'rss_watch' | 'json_watch' | 'health_watch'>('cron')
  const [jobCron, setJobCron] = useState('0 9 * * *')
  const [jobInterval, setJobInterval] = useState(300)
  const [jobTarget, setJobTarget] = useState('')
  const [jobNote, setJobNote] = useState('')

  // Skills & Reflection state
  const [skills, setSkills] = useState<CompiledSkillItem[]>([])
  const [showArchived, setShowArchived] = useState(false)
  const [reflectionCfg, setReflectionCfg] = useState<ReflectionConfigState | null>(null)
  const [report, setReport] = useState<ReflectionReport | null>(null)
  const [runningReflection, setRunningReflection] = useState(false)
  const [bodyOffline, setBodyOffline] = useState<string | null>(null)

  // MCP Connectors state
  const [connectors, setConnectors] = useState<McpConnectorItem[]>([])
  const [connName, setConnName] = useState('')
  const [connTransport, setConnTransport] = useState<'stdio' | 'http'>('stdio')
  const [connCommand, setConnCommand] = useState('')
  const [connUrl, setConnUrl] = useState('')
  const [connEnvVars, setConnEnvVars] = useState('')
  const [connAuthEnv, setConnAuthEnv] = useState('')
  const [connRisk, setConnRisk] = useState<'read_only' | 'low_impact' | 'privileged'>('low_impact')

  const loadHeart = useCallback(async () => {
    try {
      const res = await cortexApi.listHeartJobs()
      if (!res.ok) {
        setHeartOffline(res.error || 'he.ar.t organ not attached.')
        setJobs([])
        return
      }
      setHeartOffline(null)
      setJobs(res.output?.jobs ?? [])
    } catch (e) {
      setHeartOffline((e as Error).message)
      setJobs([])
    }
  }, [])

  const loadSkillsAndReflection = useCallback(
    async (includeArch = showArchived) => {
      try {
        const [skRes, refRes] = await Promise.all([
          cortexApi.listSkills(includeArch),
          cortexApi.getReflectionConfig(),
        ])
        setBodyOffline(null)
        setSkills(skRes.skills ?? [])
        setReflectionCfg(refRes)
        if (refRes.last_report) setReport(refRes.last_report)
      } catch (e) {
        setBodyOffline((e as Error).message)
      }
    },
    [showArchived],
  )

  const loadConnectors = useCallback(async () => {
    try {
      const res = await cortexApi.listConnectors()
      setBodyOffline(null)
      setConnectors(res.servers ?? [])
    } catch (e) {
      setBodyOffline((e as Error).message)
    }
  }, [])

  useEffect(() => {
    if (subTab === 'heart') void loadHeart()
    else if (subTab === 'skills') void loadSkillsAndReflection(showArchived)
    else void loadConnectors()
  }, [subTab, showArchived, loadHeart, loadSkillsAndReflection, loadConnectors])

  const handleAddHeartJob = async () => {
    if (!jobName.trim()) {
      onToast('Enter a job name first')
      return
    }
    const isWatch = jobKind !== 'cron'
    if (isWatch && !jobTarget.trim()) {
      onToast('Watchers require a target URL or endpoint')
      return
    }
    const capability = isWatch ? 'heart.watch' : 'heart.schedule'
    const jobSpec: Record<string, unknown> = {
      name: jobName.trim(),
      kind: jobKind,
      enabled: true,
      action: 'notify_owner',
      action_payload: jobNote.trim() ? { text: jobNote.trim() } : {},
    }
    if (isWatch) {
      jobSpec.target = jobTarget.trim()
      jobSpec.interval_seconds = Math.max(30, Number(jobInterval) || 300)
    } else {
      jobSpec.cron_expr = jobCron.trim() || '0 9 * * *'
    }
    try {
      const res = await cortexApi.invokeBodyCapability(capability, { op: 'add', job: jobSpec })
      if (!res.ok) throw new Error(res.error || 'Failed to add job')
      setJobName('')
      setJobTarget('')
      setJobNote('')
      onToast(`Saved he.ar.t job '${jobSpec.name}'`)
      void loadHeart()
    } catch (e) {
      onToast(`he.ar.t error: ${(e as Error).message}`)
    }
  }

  const handleHeartOp = async (job: HeartJobItem, op: 'toggle' | 'run_now' | 'remove') => {
    const cap = job.kind === 'cron' || job.kind === 'timer' ? 'heart.schedule' : 'heart.watch'
    try {
      const res = await cortexApi.invokeBodyCapability(cap, { op, job_id: job.job_id })
      if (!res.ok) throw new Error(res.error || `Failed ${op}`)
      onToast(
        op === 'remove'
          ? `Removed '${job.name}'`
          : op === 'run_now'
            ? `Triggered '${job.name}'`
            : `${job.enabled ? 'Paused' : 'Resumed'} '${job.name}'`,
      )
      void loadHeart()
    } catch (e) {
      onToast(`he.ar.t error: ${(e as Error).message}`)
    }
  }

  const handleSaveConnector = async () => {
    const cleanName = connName.trim().toLowerCase()
    if (!cleanName) {
      onToast('Enter a lowercase connector name (e.g. google_calendar)')
      return
    }
    const cmdParts = connCommand
      .trim()
      .split(/\s+/)
      .filter(Boolean)
    const envVars = connEnvVars
      .split(',')
      .map((s) => s.trim())
      .filter(Boolean)
    try {
      await cortexApi.saveConnector({
        name: cleanName,
        transport: connTransport,
        command: connTransport === 'stdio' ? cmdParts : [],
        url: connTransport === 'http' ? connUrl.trim() : '',
        env_vars: envVars,
        auth_header_env: connAuthEnv.trim(),
        default_risk: connRisk,
        taints_turn: true,
        enabled: true,
        timeout_s: 30,
      })
      setConnName('')
      setConnCommand('')
      setConnUrl('')
      setConnEnvVars('')
      setConnAuthEnv('')
      onToast(`Saved MCP connector '${cleanName}' to connectors.toml. Start it with: uv run human connector start`)
      void loadConnectors()
    } catch (e) {
      onToast(`Connector error: ${(e as Error).message}`)
    }
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-800 bg-slate-900/60 p-2.5">
        <div className="flex flex-wrap gap-1.5">
          {[
            { id: 'heart' as const, label: 'Schedules & Watchers (he.ar.t)', icon: Clock },
            { id: 'skills' as const, label: 'Skills & Reflection', icon: Sparkles },
            { id: 'connectors' as const, label: 'MCP Connectors', icon: Plug },
          ].map(({ id, label, icon: Icon }) => (
            <button
              key={id}
              onClick={() => setSubTab(id)}
              className={`flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium transition ${
                subTab === id
                  ? 'bg-cyan-500/20 text-cyan-300 ring-1 ring-cyan-500/40'
                  : 'text-slate-400 hover:bg-slate-800 hover:text-slate-200'
              }`}
            >
              <Icon className="h-3.5 w-3.5 shrink-0" />
              <span>{label}</span>
            </button>
          ))}
        </div>
        <button
          onClick={() => {
            if (subTab === 'heart') void loadHeart()
            else if (subTab === 'skills') void loadSkillsAndReflection(showArchived)
            else void loadConnectors()
          }}
          className="flex items-center gap-1 rounded-lg bg-slate-800 px-2.5 py-1.5 text-xs text-slate-300 hover:bg-slate-700"
        >
          <RefreshCw className="h-3.5 w-3.5" /> Refresh
        </button>
      </div>

      {/* Sub-tab 1: he.ar.t Schedules & Watchers */}
      {subTab === 'heart' && (
        <div className="grid gap-4 lg:grid-cols-3">
          <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
            <h2 className="mb-3 flex items-center gap-2 text-sm font-semibold text-white">
              <Plus className="h-4 w-4 text-cyan-400" /> Add Schedule or Watcher
            </h2>
            <div className="space-y-2.5">
              <input
                value={jobName}
                onChange={(e) => setJobName(e.target.value)}
                placeholder="Job name (e.g. Morning Digest or Price Watch)"
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-white"
              />
              <select
                value={jobKind}
                onChange={(e) => setJobKind(e.target.value as typeof jobKind)}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-white"
              >
                <option value="cron">Cron Schedule (Recurring)</option>
                <option value="web_watch">Web Page Change Watcher</option>
                <option value="rss_watch">RSS / Atom Feed Watcher</option>
                <option value="json_watch">JSON API / Threshold Watcher</option>
                <option value="health_watch">HTTP Health Check Watcher</option>
              </select>
              {jobKind === 'cron' ? (
                <input
                  value={jobCron}
                  onChange={(e) => setJobCron(e.target.value)}
                  placeholder="Cron expression (e.g. 0 9 * * *)"
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-xs text-white"
                />
              ) : (
                <>
                  <input
                    value={jobTarget}
                    onChange={(e) => setJobTarget(e.target.value)}
                    placeholder="https://example.com/feed.xml"
                    className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-xs text-white"
                  />
                  <div className="flex items-center gap-2">
                    <label className="text-xs text-slate-400">Interval (s):</label>
                    <input
                      type="number"
                      min={30}
                      value={jobInterval}
                      onChange={(e) => setJobInterval(Number(e.target.value))}
                      className="w-28 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1 text-xs text-white"
                    />
                  </div>
                </>
              )}
              <input
                value={jobNote}
                onChange={(e) => setJobNote(e.target.value)}
                placeholder="Notification text / note (optional)"
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-white"
              />
              <button
                onClick={() => void handleAddHeartJob()}
                className="w-full rounded-lg bg-cyan-600 py-1.5 text-xs font-medium text-white hover:bg-cyan-500"
              >
                Save to he.ar.t
              </button>
            </div>
          </section>

          <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-4 lg:col-span-2">
            <h2 className="mb-3 flex items-center gap-2 text-sm font-semibold text-white">
              <Activity className="h-4 w-4 text-emerald-400" /> Active he.ar.t Schedules &amp; Watchers
              <span className="text-xs font-normal text-slate-400">({jobs.length})</span>
            </h2>
            {heartOffline && (
              <div className="rounded-lg border border-amber-500/30 bg-amber-500/10 p-3 text-xs text-amber-200">
                <p className="font-medium">he.ar.t organ is not currently attached.</p>
                <p className="mt-1 text-amber-300/80">
                  Start it with <code>uv run human up --all</code> (or standalone <code>uv run heart daemon</code>).
                  Details: {heartOffline}
                </p>
              </div>
            )}
            {!heartOffline && jobs.length === 0 && (
              <p className="text-xs text-slate-500">No schedules or watchers yet. Add one on the left or ask Bob in chat.</p>
            )}
            <div className="space-y-2.5">
              {jobs.map((job) => (
                <div
                  key={job.job_id}
                  className="flex flex-col gap-2 rounded-lg border border-slate-800 bg-slate-950/60 p-3 sm:flex-row sm:items-center sm:justify-between"
                >
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-medium text-sm text-white">{job.name}</span>
                      <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-cyan-300">
                        {job.kind}
                      </span>
                      <span
                        className={`rounded px-1.5 py-0.5 text-[10px] font-medium ${
                          job.enabled ? 'bg-emerald-500/15 text-emerald-300' : 'bg-slate-800 text-slate-400'
                        }`}
                      >
                        {job.enabled ? 'active' : 'paused'}
                      </span>
                    </div>
                    <p className="mt-1 truncate font-mono text-[11px] text-slate-400">
                      {job.cron_expr ? `cron: ${job.cron_expr}` : job.target || `every ${job.interval_seconds ?? 300}s`}
                    </p>
                    {job.last_summary && (
                      <p className="mt-1 line-clamp-2 text-[11px] text-slate-500">Last: {job.last_summary}</p>
                    )}
                  </div>
                  <div className="flex shrink-0 flex-wrap gap-1.5">
                    <button
                      onClick={() => void handleHeartOp(job, 'run_now')}
                      title="Run now"
                      className="flex items-center gap-1 rounded bg-slate-800 px-2 py-1 text-[11px] text-cyan-300 hover:bg-slate-700"
                    >
                      <Zap className="h-3 w-3" /> Run
                    </button>
                    <button
                      onClick={() => void handleHeartOp(job, 'toggle')}
                      className="flex items-center gap-1 rounded bg-slate-800 px-2 py-1 text-[11px] text-slate-200 hover:bg-slate-700"
                    >
                      {job.enabled ? <Pause className="h-3 w-3" /> : <Play className="h-3 w-3" />}
                      {job.enabled ? 'Pause' : 'Resume'}
                    </button>
                    <button
                      onClick={() => void handleHeartOp(job, 'remove')}
                      className="flex items-center gap-1 rounded bg-rose-950/60 px-2 py-1 text-[11px] text-rose-300 hover:bg-rose-900/60"
                    >
                      <Trash2 className="h-3 w-3" />
                    </button>
                  </div>
                </div>
              ))}
            </div>
          </section>
        </div>
      )}

      {/* Sub-tab 2: Skills & Idle Reflection */}
      {subTab === 'skills' && (
        <div className="grid gap-4 lg:grid-cols-3">
          <section className="space-y-3 rounded-xl border border-slate-800 bg-slate-900/60 p-4">
            <h2 className="flex items-center gap-2 text-sm font-semibold text-white">
              <Sparkles className="h-4 w-4 text-purple-400" /> Idle Reflection ("Sleep Mode")
            </h2>
            {bodyOffline ? (
              <p className="text-xs text-amber-300">hu.ma.n Body offline: {bodyOffline}</p>
            ) : (
              <>
                <div className="flex items-center justify-between rounded-lg border border-slate-800 bg-slate-950/60 p-3">
                  <div>
                    <p className="text-xs font-medium text-white">Automatic Idle Reflection</p>
                    <p className="text-[11px] text-slate-400">
                      Opt-in only. Reviews notes &amp; stale skills when idle ({reflectionCfg?.idle_threshold_minutes ?? 30}m).
                    </p>
                  </div>
                  <button
                    onClick={async () => {
                      const next = !(reflectionCfg?.enabled ?? false)
                      try {
                        await cortexApi.setReflectionConfig(next)
                        onToast(`Idle Reflection ${next ? 'enabled' : 'disabled'}`)
                        void loadSkillsAndReflection(showArchived)
                      } catch (e) {
                        onToast(`Error: ${(e as Error).message}`)
                      }
                    }}
                    className={`rounded-lg px-3 py-1.5 text-xs font-medium ${
                      reflectionCfg?.enabled
                        ? 'bg-emerald-600 text-white hover:bg-emerald-500'
                        : 'bg-slate-800 text-slate-300 hover:bg-slate-700'
                    }`}
                  >
                    {reflectionCfg?.enabled ? 'ON' : 'OFF'}
                  </button>
                </div>
                <button
                  disabled={runningReflection}
                  onClick={async () => {
                    setRunningReflection(true)
                    try {
                      const rep = await cortexApi.runReflection()
                      setReport(rep)
                      onToast(`Reflection complete: ${rep.proposals.length} proposal(s)`)
                    } catch (e) {
                      onToast(`Reflection failed: ${(e as Error).message}`)
                    } finally {
                      setRunningReflection(false)
                    }
                  }}
                  className="w-full rounded-lg bg-purple-600 py-2 text-xs font-medium text-white hover:bg-purple-500 disabled:opacity-50"
                >
                  {runningReflection ? 'Running Reflection...' : 'Run Reflection Now'}
                </button>
                {report && (
                  <div className="space-y-2 pt-1">
                    <p className="text-[11px] font-medium text-slate-300">
                      Proposals ({report.proposals.length}) - reviewed {report.skills_reviewed} skills, {report.notes_reviewed} notes
                    </p>
                    {report.proposals.length === 0 && (
                      <p className="text-[11px] text-slate-500">Everything looks tidy. No cleanup proposals.</p>
                    )}
                    {report.proposals.map((p) => (
                      <div key={p.proposal_id} className="rounded-lg border border-slate-800 bg-slate-950/70 p-2.5 text-xs">
                        <div className="flex items-center justify-between gap-2">
                          <span className="font-medium text-white">{p.title}</span>
                          <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-purple-300">
                            {p.kind}
                          </span>
                        </div>
                        <p className="mt-1 text-[11px] text-slate-400">{p.rationale}</p>
                        {p.kind === 'skill_archive' && p.target_id && (
                          <button
                            onClick={async () => {
                              try {
                                await cortexApi.archiveSkill(p.target_id)
                                onToast(`Soft-archived skill ${p.target_id}`)
                                void loadSkillsAndReflection(showArchived)
                              } catch (e) {
                                onToast(`Archive error: ${(e as Error).message}`)
                              }
                            }}
                            className="mt-2 rounded bg-amber-600/20 px-2 py-1 text-[11px] text-amber-300 hover:bg-amber-600/30"
                          >
                            Approve Soft-Archive
                          </button>
                        )}
                      </div>
                    ))}
                  </div>
                )}
              </>
            )}
          </section>

          <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-4 lg:col-span-2">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
              <h2 className="text-sm font-semibold text-white">
                Compiled Muscle-Memory Skills <span className="text-xs font-normal text-slate-400">({skills.length})</span>
              </h2>
              <label className="flex items-center gap-1.5 text-xs text-slate-400">
                <input
                  type="checkbox"
                  checked={showArchived}
                  onChange={(e) => setShowArchived(e.target.checked)}
                  className="rounded border-slate-700 bg-slate-950"
                />
                Show archived
              </label>
            </div>
            {skills.length === 0 && (
              <p className="text-xs text-slate-500">
                No compiled skills yet. Record a demonstration via <code>uv run hands demo-record</code> or let Autonomous Explorer forge one.
              </p>
            )}
            <div className="space-y-2.5">
              {skills.map((sk) => (
                <div
                  key={sk.skill_id}
                  className="flex flex-col gap-2 rounded-lg border border-slate-800 bg-slate-950/60 p-3 sm:flex-row sm:items-center sm:justify-between"
                >
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-sm font-medium text-white">{sk.name}</span>
                      <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-cyan-300">
                        v{sk.version} · {sk.preferred_tier}
                      </span>
                      {sk.stale && (
                        <span className="rounded bg-amber-500/15 px-1.5 py-0.5 text-[10px] text-amber-300">stale</span>
                      )}
                      {sk.archived && (
                        <span className="rounded bg-slate-700 px-1.5 py-0.5 text-[10px] text-slate-300">archived</span>
                      )}
                    </div>
                    <p className="mt-1 text-xs text-slate-400">{sk.goal}</p>
                    <p className="mt-1 text-[11px] text-slate-500">
                      {sk.steps.length} step(s) · {sk.runs_passed}/{sk.runs_total} passed ({Math.round(sk.confidence * 100)}%)
                    </p>
                  </div>
                  <div className="shrink-0">
                    {sk.archived ? (
                      <button
                        onClick={async () => {
                          try {
                            await cortexApi.restoreSkill(sk.skill_id)
                            onToast(`Restored '${sk.name}'`)
                            void loadSkillsAndReflection(showArchived)
                          } catch (e) {
                            onToast(`Error: ${(e as Error).message}`)
                          }
                        }}
                        className="flex items-center gap-1 rounded bg-emerald-950/70 px-2.5 py-1 text-xs text-emerald-300 hover:bg-emerald-900/70"
                      >
                        <RotateCcw className="h-3 w-3" /> Restore
                      </button>
                    ) : (
                      <button
                        onClick={async () => {
                          try {
                            await cortexApi.archiveSkill(sk.skill_id)
                            onToast(`Archived '${sk.name}'`)
                            void loadSkillsAndReflection(showArchived)
                          } catch (e) {
                            onToast(`Error: ${(e as Error).message}`)
                          }
                        }}
                        className="flex items-center gap-1 rounded bg-slate-800 px-2.5 py-1 text-xs text-slate-300 hover:bg-slate-700"
                      >
                        <Archive className="h-3 w-3" /> Archive
                      </button>
                    )}
                  </div>
                </div>
              ))}
            </div>
          </section>
        </div>
      )}

      {/* Sub-tab 3: MCP Connectors */}
      {subTab === 'connectors' && (
        <div className="grid gap-4 lg:grid-cols-3">
          <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
            <h2 className="mb-2 flex items-center gap-2 text-sm font-semibold text-white">
              <Plug className="h-4 w-4 text-cyan-400" /> Add MCP Server
            </h2>
            <p className="mb-3 text-[11px] text-slate-400">
              Non-secret config only. Put API keys in <code>.env</code> and list only their env var names below.
            </p>
            <div className="space-y-2">
              <input
                value={connName}
                onChange={(e) => setConnName(e.target.value)}
                placeholder="name (e.g. google_calendar)"
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-xs text-white"
              />
              <div className="grid grid-cols-2 gap-2">
                <select
                  value={connTransport}
                  onChange={(e) => setConnTransport(e.target.value as 'stdio' | 'http')}
                  className="rounded-lg border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs text-white"
                >
                  <option value="stdio">stdio subprocess</option>
                  <option value="http">Streamable HTTP</option>
                </select>
                <select
                  value={connRisk}
                  onChange={(e) => setConnRisk(e.target.value as typeof connRisk)}
                  className="rounded-lg border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs text-white"
                >
                  <option value="read_only">read_only</option>
                  <option value="low_impact">low_impact</option>
                  <option value="privileged">privileged</option>
                </select>
              </div>
              {connTransport === 'stdio' ? (
                <input
                  value={connCommand}
                  onChange={(e) => setConnCommand(e.target.value)}
                  placeholder="Command argv (e.g. npx -y @modelcontextprotocol/server-github)"
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-xs text-white"
                />
              ) : (
                <>
                  <input
                    value={connUrl}
                    onChange={(e) => setConnUrl(e.target.value)}
                    placeholder="https://mcp.example.com/mcp"
                    className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-xs text-white"
                  />
                  <input
                    value={connAuthEnv}
                    onChange={(e) => setConnAuthEnv(e.target.value)}
                    placeholder="auth_header_env (e.g. NOTION_API_KEY)"
                    className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-xs text-white"
                  />
                </>
              )}
              <input
                value={connEnvVars}
                onChange={(e) => setConnEnvVars(e.target.value)}
                placeholder="Allowed .env var names (comma-separated, e.g. GITHUB_TOKEN)"
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-xs text-white"
              />
              <button
                onClick={() => void handleSaveConnector()}
                className="w-full rounded-lg bg-cyan-600 py-1.5 text-xs font-medium text-white hover:bg-cyan-500"
              >
                Save Connector
              </button>
            </div>
          </section>

          <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-4 lg:col-span-2">
            <h2 className="mb-3 text-sm font-semibold text-white">
              Configured MCP Connectors <span className="text-xs font-normal text-slate-400">({connectors.length})</span>
            </h2>
            {bodyOffline && <p className="text-xs text-amber-300">hu.ma.n Body offline: {bodyOffline}</p>}
            {!bodyOffline && connectors.length === 0 && (
              <p className="text-xs text-slate-500">
                No MCP servers in <code>connectors.toml</code> yet. Add one on the left, then run{' '}
                <code>uv run human connector start</code> (each discovered tool appears automatically on the Permissions Board).
              </p>
            )}
            <div className="space-y-2.5">
              {connectors.map((srv) => (
                <div
                  key={srv.name}
                  className="flex flex-col gap-2 rounded-lg border border-slate-800 bg-slate-950/60 p-3 sm:flex-row sm:items-center sm:justify-between"
                >
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-mono text-sm font-medium text-white">{srv.name}</span>
                      <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-cyan-300">
                        {srv.transport}
                      </span>
                      <span
                        className={`rounded px-1.5 py-0.5 text-[10px] ${
                          srv.attached ? 'bg-emerald-500/15 text-emerald-300' : 'bg-slate-800 text-slate-400'
                        }`}
                      >
                        {srv.attached ? `attached (${srv.tool_count ?? 0} tools)` : 'configured (not started)'}
                      </span>
                    </div>
                    <p className="mt-1 truncate font-mono text-[11px] text-slate-400">
                      {srv.transport === 'stdio' ? srv.command.join(' ') : srv.url}
                    </p>
                    {srv.env_vars.length > 0 && (
                      <p className="mt-0.5 text-[11px] text-slate-500">
                        Isolated env allowlist: {srv.env_vars.join(', ')}
                      </p>
                    )}
                  </div>
                  <button
                    onClick={async () => {
                      try {
                        await cortexApi.deleteConnector(srv.name)
                        onToast(`Removed connector '${srv.name}'`)
                        void loadConnectors()
                      } catch (e) {
                        onToast(`Error: ${(e as Error).message}`)
                      }
                    }}
                    className="flex shrink-0 items-center gap-1 self-start rounded bg-rose-950/60 px-2.5 py-1 text-xs text-rose-300 hover:bg-rose-900/60 sm:self-center"
                  >
                    <Trash2 className="h-3 w-3" /> Remove
                  </button>
                </div>
              ))}
            </div>
          </section>
        </div>
      )}
    </div>
  )
}
