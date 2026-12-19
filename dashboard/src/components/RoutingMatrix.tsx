import { Cloud, Cpu, KeyRound, ShieldAlert } from 'lucide-react'
import { useEffect, useState } from 'react'
import { cortexApi } from '../api/client'
import type { RoutingSnapshot, RoutingTier } from '../types/cortex'

interface Props {
  onToast: (msg: string) => void
}

const TIERS: Array<{ id: RoutingTier; label: string; color: string }> = [
  { id: 'local_only', label: 'Local Only', color: 'bg-emerald-600 text-white' },
  { id: 'auto_escalate', label: 'Auto-Escalate', color: 'bg-amber-600 text-white' },
  { id: 'paid_only', label: 'Paid Only', color: 'bg-violet-600 text-white' },
]

export function RoutingMatrix({ onToast }: Props) {
  const [routing, setRouting] = useState<RoutingSnapshot | null>(null)
  const [todayUsd, setTodayUsd] = useState(0)

  const load = async () => {
    try {
      const [r, s] = await Promise.all([cortexApi.getRouting(), cortexApi.getSpend()])
      setRouting(r)
      setTodayUsd(s.total_today_usd)
    } catch (e) {
      onToast(`Routing load error: ${(e as Error).message}`)
    }
  }

  useEffect(() => {
    void load()
  }, [])

  const setPolicy = async (subsystem: string, tier: RoutingTier) => {
    try {
      const updated = await cortexApi.patchRouting({ policies: { [subsystem]: tier } })
      setRouting(updated)
      onToast(`Updated ${subsystem} -> ${tier}`)
    } catch (e) {
      onToast(`Error: ${(e as Error).message}`)
    }
  }

  const toggleProvider = async (name: string, enabled: boolean) => {
    try {
      const updated = await cortexApi.patchRouting({ paid_providers: { [name]: { enabled } } })
      setRouting(updated)
      onToast(`${name} ${enabled ? 'enabled' : 'disabled'}`)
    } catch (e) {
      onToast(`Error: ${(e as Error).message}`)
    }
  }

  if (!routing) return <div className="text-sm text-slate-400">Loading routing policy matrix...</div>

  return (
    <div className="grid gap-6 lg:grid-cols-5">
      <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-5 lg:col-span-3">
        <div className="mb-4 flex items-center justify-between">
          <div>
            <h2 className="flex items-center gap-2 text-base font-semibold text-white">
              <Cpu className="h-4 w-4 text-cyan-400" /> Subsystem Routing Policy
            </h2>
            <p className="text-xs text-slate-400">
              Choose which parts of br.ai.n stay strictly local, auto-escalate on blockers, or run on paid frontier models.
            </p>
          </div>
          <div className="rounded-lg border border-slate-800 bg-slate-950 px-3 py-1.5 text-right">
            <div className="text-[10px] uppercase tracking-wider text-slate-400">Today Spend</div>
            <div className="font-mono text-sm font-semibold text-cyan-300">${todayUsd.toFixed(4)}</div>
          </div>
        </div>

        <div className="divide-y divide-slate-800/80">
          {Object.entries(routing.policies).map(([sub, currentTier]) => (
            <div key={sub} className="flex flex-wrap items-center justify-between gap-2 py-2.5">
              <span className="font-mono text-xs text-slate-200">{sub}</span>
              <div className="flex rounded-lg bg-slate-950 p-0.5 ring-1 ring-slate-800">
                {TIERS.map((t) => (
                  <button
                    key={t.id}
                    onClick={() => void setPolicy(sub, t.id)}
                    className={`rounded-md px-2.5 py-1 text-xs font-medium transition ${
                      currentTier === t.id ? t.color : 'text-slate-400 hover:text-slate-200'
                    }`}
                  >
                    {t.label}
                  </button>
                ))}
              </div>
            </div>
          ))}
        </div>
      </section>

      <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-5 lg:col-span-2">
        <h2 className="mb-1 flex items-center gap-2 text-base font-semibold text-white">
          <Cloud className="h-4 w-4 text-violet-400" /> Paid Providers
        </h2>
        <p className="mb-4 flex items-center gap-1.5 text-xs text-slate-400">
          <ShieldAlert className="h-3.5 w-3.5 text-emerald-400" />
          All API keys stay exclusively in <code className="text-slate-300">.env</code>.
        </p>

        <div className="space-y-2.5">
          {routing.paid_providers.map((p) => (
            <div
              key={p.name}
              className="flex items-center justify-between rounded-lg border border-slate-800 bg-slate-950/70 px-3 py-2.5"
            >
              <div className="min-w-0">
                <div className="flex items-center gap-2">
                  <span className="text-sm font-medium capitalize text-white">{p.name}</span>
                  <span
                    className={`inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] ${
                      p.secret_configured
                        ? 'bg-emerald-500/15 text-emerald-300'
                        : 'bg-slate-800 text-slate-400'
                    }`}
                  >
                    <KeyRound className="h-2.5 w-2.5" />
                    {p.secret_configured ? p.api_key_env : `Set ${p.api_key_env}`}
                  </span>
                </div>
                <div className="truncate font-mono text-[11px] text-slate-400">
                  {p.default_model} · ${p.today_usd.toFixed(3)} / ${p.daily_budget_usd.toFixed(2)}
                </div>
              </div>
              <button
                onClick={() => void toggleProvider(p.name, !p.enabled)}
                className={`ml-2 shrink-0 rounded-md px-2.5 py-1 text-xs font-medium ${
                  p.enabled ? 'bg-cyan-600 text-white' : 'border border-slate-700 bg-slate-900 text-slate-400'
                }`}
              >
                {p.enabled ? 'Enabled' : 'Off'}
              </button>
            </div>
          ))}
        </div>
      </section>
    </div>
  )
}
