import { Activity, Pause, Play, Plus, Trash2, Zap } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'
import { cortexApi } from '../api/client'
import type { HeartJobItem } from '../types/cortex'

interface Props {
  onToast: (msg: string) => void
  refreshSignal: number
}

export function HeartPanel({ onToast, refreshSignal }: Props) {
  const [jobs, setJobs] = useState<HeartJobItem[]>([])
  const [heartOffline, setHeartOffline] = useState<string | null>(null)
  const [jobName, setJobName] = useState('')
  const [jobKind, setJobKind] = useState<'cron' | 'web_watch' | 'rss_watch' | 'json_watch' | 'health_watch'>('cron')
  const [jobCron, setJobCron] = useState('0 9 * * *')
  const [jobInterval, setJobInterval] = useState(300)
  const [jobTarget, setJobTarget] = useState('')
  const [jobNote, setJobNote] = useState('')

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

  useEffect(() => {
    void loadHeart()
  }, [loadHeart, refreshSignal])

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
      jobSpec.interval_s = Math.max(30, Number(jobInterval) || 300)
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

  return (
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
              Start it with <code>uv run human up --all</code> (or standalone <code>uv run heart daemon</code>). Details:{' '}
              {heartOffline}
            </p>
          </div>
        )}
        {!heartOffline && jobs.length === 0 && (
          <p className="text-xs text-slate-500">No schedules or watchers yet. Add one on the left or ask in chat.</p>
        )}
        <div className="space-y-2.5">
          {jobs.map((job) => (
            <div
              key={job.job_id}
              className="flex flex-col gap-2 rounded-lg border border-slate-800 bg-slate-950/60 p-3 sm:flex-row sm:items-center sm:justify-between"
            >
              <div className="min-w-0">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-sm font-medium text-white">{job.name}</span>
                  <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-cyan-300">{job.kind}</span>
                  <span
                    className={`rounded px-1.5 py-0.5 text-[10px] font-medium ${
                      job.enabled ? 'bg-emerald-500/15 text-emerald-300' : 'bg-slate-800 text-slate-400'
                    }`}
                  >
                    {job.enabled ? 'active' : 'paused'}
                  </span>
                </div>
                <p className="mt-1 truncate font-mono text-[11px] text-slate-400">
                  {job.cron_expr ? `cron: ${job.cron_expr}` : job.target || `every ${job.interval_s ?? 300}s`}
                </p>
                {job.last_summary && <p className="mt-1 line-clamp-2 text-[11px] text-slate-500">Last: {job.last_summary}</p>}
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
  )
}
