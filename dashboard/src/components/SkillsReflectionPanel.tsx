import { Archive, RotateCcw, Sparkles } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'
import { cortexApi } from '../api/client'
import type { CompiledSkillItem, ReflectionConfigState, ReflectionReport } from '../types/cortex'

interface Props {
  onToast: (msg: string) => void
  refreshSignal: number
}

export function SkillsReflectionPanel({ onToast, refreshSignal }: Props) {
  const [skills, setSkills] = useState<CompiledSkillItem[]>([])
  const [showArchived, setShowArchived] = useState(false)
  const [reflectionCfg, setReflectionCfg] = useState<ReflectionConfigState | null>(null)
  const [resilienceCfg, setResilienceCfg] = useState<{
    allow_self_update: boolean
    auto_workaround_enabled: boolean
    loop_guard_tripped: boolean
    loop_guard_reason: string
    resume_briefing: string
  } | null>(null)
  const [report, setReport] = useState<ReflectionReport | null>(null)
  const [runningReflection, setRunningReflection] = useState(false)
  const [bodyOffline, setBodyOffline] = useState<string | null>(null)
  const [blackboard, setBlackboard] = useState<
    Array<{
      entry_id: string
      author_organ: string
      kind: string
      topic: string
      content: string
      tainted: boolean
      created_at: number
    }>
  >([])
  const [bbDraft, setBbDraft] = useState('')
  const [bbTopic, setBbTopic] = useState('general')
  const [enabledOrgans, setEnabledOrgans] = useState<
    Array<{ key: string; repo: string; description: string; enabled: boolean; attached: boolean }>
  >([])

  const load = useCallback(
    async (includeArch = showArchived) => {
      try {
        const [skRes, refRes, resCfg, bbRes, orgRes] = await Promise.all([
          cortexApi.listSkills(includeArch),
          cortexApi.getReflectionConfig(),
          cortexApi.getResilienceConfig().catch(() => null),
          cortexApi.listBlackboard(20).catch(() => null),
          cortexApi.getEnabledOrgans().catch(() => null),
        ])
        setBodyOffline(null)
        setSkills(skRes.skills ?? [])
        setReflectionCfg(refRes)
        if (resCfg) setResilienceCfg(resCfg)
        if (bbRes) setBlackboard(bbRes.entries ?? [])
        if (orgRes) setEnabledOrgans(orgRes.organs ?? [])
        if (refRes.last_report) setReport(refRes.last_report)
      } catch (e) {
        setBodyOffline((e as Error).message)
      }
    },
    [showArchived],
  )

  useEffect(() => {
    void load(showArchived)
  }, [load, showArchived, refreshSignal])

  return (
    <div className="grid gap-4 lg:grid-cols-3">
      {enabledOrgans.length > 0 && (
        <section className="space-y-2.5 rounded-xl border border-slate-800 bg-slate-900/60 p-4 lg:col-span-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h2 className="text-sm font-semibold text-white">Enabled Body Parts (Startup Stack)</h2>
              <p className="text-[11px] text-slate-400">
                Toggle which organs launch automatically with <code>./start.sh</code> / <code>uv run human start</code> (persisted to <code>human.toml</code>).
              </p>
            </div>
          </div>
          <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-5">
            {enabledOrgans.map((org) => (
              <div
                key={org.key}
                className="flex items-center justify-between gap-2 rounded-lg border border-slate-800 bg-slate-950/70 px-3 py-2"
              >
                <div className="min-w-0">
                  <div className="flex items-center gap-1.5">
                    <span
                      className={`h-2 w-2 rounded-full ${org.attached ? 'bg-emerald-400' : 'bg-slate-600'}`}
                      title={org.attached ? 'Currently attached' : 'Not currently running'}
                    />
                    <span className="truncate font-mono text-xs font-semibold text-white">{org.repo}</span>
                  </div>
                  <p className="truncate text-[10px] text-slate-400">{org.attached ? 'online' : 'offline'}</p>
                </div>
                <button
                  type="button"
                  onClick={async () => {
                    const nextParts = enabledOrgans
                      .map((item) => (item.key === org.key ? { ...item, enabled: !item.enabled } : item))
                      .filter((item) => item.enabled)
                      .map((item) => item.key)
                    try {
                      await cortexApi.setEnabledOrgans(nextParts)
                      onToast(`${org.repo} ${org.enabled ? 'disabled' : 'enabled'} for startup`)
                      void load(showArchived)
                    } catch (e) {
                      onToast(`Toggle failed: ${(e as Error).message}`)
                    }
                  }}
                  className={`shrink-0 rounded px-2 py-1 text-[11px] font-medium ${
                    org.enabled
                      ? 'bg-emerald-600 text-white hover:bg-emerald-500'
                      : 'bg-slate-800 text-slate-400 hover:bg-slate-700'
                  }`}
                >
                  {org.enabled ? 'ON' : 'OFF'}
                </button>
              </div>
            ))}
          </div>
        </section>
      )}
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
                    void load(showArchived)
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
            {resilienceCfg && (
              <div className="space-y-2 rounded-lg border border-slate-800 bg-slate-950/60 p-3">
                <p className="text-xs font-semibold text-cyan-300">Resilience &amp; Self-Update Controls</p>
                <div className="flex items-center justify-between gap-2">
                  <div>
                    <p className="text-xs text-white">Auto-Workaround on Organ Failure</p>
                    <p className="text-[11px] text-slate-400">Gracefully degrade to live fallback organs when one is offline.</p>
                  </div>
                  <button
                    onClick={async () => {
                      const next = !resilienceCfg.auto_workaround_enabled
                      try {
                        await cortexApi.setResilienceConfig({ auto_workaround_enabled: next })
                        onToast(`Auto-Workaround ${next ? 'enabled' : 'disabled'}`)
                        void load(showArchived)
                      } catch (e) {
                        onToast(`Error: ${(e as Error).message}`)
                      }
                    }}
                    className={`rounded-lg px-3 py-1 text-xs font-medium ${
                      resilienceCfg.auto_workaround_enabled
                        ? 'bg-emerald-600 text-white hover:bg-emerald-500'
                        : 'bg-slate-800 text-slate-300 hover:bg-slate-700'
                    }`}
                  >
                    {resilienceCfg.auto_workaround_enabled ? 'ON' : 'OFF'}
                  </button>
                </div>
                <div className="flex items-center justify-between gap-2">
                  <div>
                    <p className="text-xs text-white">Transactional Self-Update (Opt-In)</p>
                    <p className="text-[11px] text-slate-400">Worktree-verified patches with dead-man&apos;s-switch rollback.</p>
                  </div>
                  <button
                    onClick={async () => {
                      const next = !resilienceCfg.allow_self_update
                      try {
                        await cortexApi.setResilienceConfig({ allow_self_update: next })
                        onToast(`Transactional Self-Update ${next ? 'enabled' : 'disabled'}`)
                        void load(showArchived)
                      } catch (e) {
                        onToast(`Error: ${(e as Error).message}`)
                      }
                    }}
                    className={`rounded-lg px-3 py-1 text-xs font-medium ${
                      resilienceCfg.allow_self_update
                        ? 'bg-emerald-600 text-white hover:bg-emerald-500'
                        : 'bg-slate-800 text-slate-300 hover:bg-slate-700'
                    }`}
                  >
                    {resilienceCfg.allow_self_update ? 'ON' : 'OFF'}
                  </button>
                </div>
                {resilienceCfg.resume_briefing && (
                  <p className="rounded bg-slate-900 p-2 text-[11px] text-slate-300">{resilienceCfg.resume_briefing}</p>
                )}
                {resilienceCfg.loop_guard_tripped && (
                  <div className="rounded border border-amber-500/40 bg-amber-500/10 p-2 text-[11px] text-amber-200">
                    <p>{resilienceCfg.loop_guard_reason}</p>
                    <button
                      onClick={async () => {
                        try {
                          await cortexApi.resetLoopGuard()
                          onToast('Boot-loop guard reset')
                          void load(showArchived)
                        } catch (e) {
                          onToast(`Reset error: ${(e as Error).message}`)
                        }
                      }}
                      className="mt-1.5 rounded bg-amber-600/30 px-2.5 py-1 text-[11px] font-medium text-amber-100 hover:bg-amber-600/40"
                    >
                      Acknowledge &amp; Reset Loop Guard
                    </button>
                  </div>
                )}
              </div>
            )}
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
                      <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-purple-300">{p.kind}</span>
                    </div>
                    <p className="mt-1 text-[11px] text-slate-400">{p.rationale}</p>
                    {p.kind === 'skill_archive' && p.target_id && (
                      <button
                        onClick={async () => {
                          try {
                            await cortexApi.archiveSkill(p.target_id)
                            onToast(`Soft-archived skill ${p.target_id}`)
                            void load(showArchived)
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
                  {sk.stale && <span className="rounded bg-amber-500/15 px-1.5 py-0.5 text-[10px] text-amber-300">stale</span>}
                  {sk.archived && <span className="rounded bg-slate-700 px-1.5 py-0.5 text-[10px] text-slate-300">archived</span>}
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
                        void load(showArchived)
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
                        void load(showArchived)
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

      <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-4 lg:col-span-3">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-sm font-semibold text-white">
              Shared Cross-Organ Blackboard <span className="text-xs font-normal text-slate-400">({blackboard.length})</span>
            </h2>
            <p className="text-[11px] text-slate-400">
              Scrubbed, TTL-bounded thought &amp; observation board shared across br.ai.n, vi.si.on, h.an.ds, vo.ic.e, and he.ar.t.
            </p>
          </div>
          <div className="flex flex-wrap gap-1.5">
            <input
              value={bbTopic}
              onChange={(e) => setBbTopic(e.target.value)}
              placeholder="topic"
              className="w-24 rounded border border-slate-700 bg-slate-950 px-2 py-1 font-mono text-xs text-white"
            />
            <input
              value={bbDraft}
              onChange={(e) => setBbDraft(e.target.value)}
              placeholder="Post a situational note..."
              className="w-56 rounded border border-slate-700 bg-slate-950 px-2.5 py-1 text-xs text-white"
            />
            <button
              type="button"
              onClick={async () => {
                if (!bbDraft.trim()) return
                try {
                  await cortexApi.postBlackboard({
                    author_organ: 'owner-dashboard',
                    kind: 'observation',
                    topic: bbTopic.trim() || 'general',
                    content: bbDraft.trim(),
                  })
                  setBbDraft('')
                  onToast('Posted to Shared Blackboard')
                  void load(showArchived)
                } catch (e) {
                  onToast(`Blackboard error: ${(e as Error).message}`)
                }
              }}
              className="rounded bg-cyan-600 px-3 py-1 text-xs font-medium text-white hover:bg-cyan-500"
            >
              Post
            </button>
          </div>
        </div>
        {blackboard.length === 0 ? (
          <p className="text-xs text-slate-500">No active cross-organ blackboard notes right now.</p>
        ) : (
          <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
            {blackboard.map((b) => (
              <div key={b.entry_id} className="rounded-lg border border-slate-800 bg-slate-950/60 p-2.5 text-xs">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="font-mono text-[10px] text-cyan-300">{b.author_organ}</span>
                    <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-slate-300">{b.kind}</span>
                    <span className="font-mono text-[10px] text-slate-500">#{b.topic}</span>
                    {b.tainted && (
                      <span className="rounded bg-amber-500/15 px-1.5 py-0.5 text-[10px] text-amber-300">tainted</span>
                    )}
                  </div>
                  <button
                    type="button"
                    onClick={async () => {
                      try {
                        await cortexApi.deleteBlackboardEntry(b.entry_id)
                        void load(showArchived)
                      } catch (e) {
                        onToast(`Delete error: ${(e as Error).message}`)
                      }
                    }}
                    className="text-slate-500 hover:text-rose-400"
                  >
                    ×
                  </button>
                </div>
                <p className="mt-1.5 break-words text-slate-200">{b.content}</p>
              </div>
            ))}
          </div>
        )}
      </section>
    </div>
  )
}
