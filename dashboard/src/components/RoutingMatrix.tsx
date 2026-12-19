import { Cloud, Cpu, KeyRound, RefreshCw, ShieldAlert } from 'lucide-react'
import { useEffect, useState } from 'react'
import { cortexApi } from '../api/client'
import type { PaidProviderInfo, RoutingSnapshot, RoutingTier, SubsystemModelOverride } from '../types/cortex'

interface Props {
  onToast: (msg: string) => void
}

const TIERS: Array<{ id: RoutingTier; label: string; color: string }> = [
  { id: 'local_only', label: 'Local Only', color: 'bg-emerald-600 text-white' },
  { id: 'auto_escalate', label: 'Auto-Escalate', color: 'bg-amber-600 text-white' },
  { id: 'paid_only', label: 'Paid Only', color: 'bg-violet-600 text-white' },
]

const SUBSYSTEM_HINTS: Record<string, string> = {
  chat_general: 'Everyday conversation & Q&A',
  chat_coding: 'Code chat, debugging & repo Q&A',
  chat_vision: 'Image & screenshot analysis',
  triage: 'Fast complexity & routing classifier',
  builder_architect: 'Action Plan & architecture design',
  builder_engineer: 'Step-by-step build execution',
  builder_coder: 'Bulk code generation & edits',
  builder_test_engineer: 'Test writing & verification',
  builder_safety: 'Security & safety auditing',
  builder_unblocker: 'Hard blocker & bug escalation',
  kb_ingestion: 'Knowledge Base summarization',
}

export function RoutingMatrix({ onToast }: Props) {
  const [routing, setRouting] = useState<RoutingSnapshot | null>(null)
  const [todayUsd, setTodayUsd] = useState(0)
  const [refreshingProvider, setRefreshingProvider] = useState<string | null>(null)
  const [syncingAll, setSyncingAll] = useState(false)
  const [liveModels, setLiveModels] = useState<Record<string, string[]>>({})
  const [budgetDrafts, setBudgetDrafts] = useState<Record<string, string>>({})
  const [urlDrafts, setUrlDrafts] = useState<Record<string, string>>({})
  const [customModelDrafts, setCustomModelDrafts] = useState<Record<string, string>>({})
  const [openKeyEditor, setOpenKeyEditor] = useState<string | null>(null)
  const [keyDraft, setKeyDraft] = useState('')
  const [savingKey, setSavingKey] = useState(false)

  const load = async () => {
    try {
      const [r, s] = await Promise.all([cortexApi.getRouting(), cortexApi.getSpend()])
      setRouting(r)
      setTodayUsd(s.total_today_usd)
      const drafts: Record<string, string> = {}
      const urls: Record<string, string> = {}
      for (const p of r.paid_providers) {
        drafts[p.name] = String(p.daily_budget_usd)
        urls[p.name] = p.base_url
      }
      setBudgetDrafts(drafts)
      setUrlDrafts(urls)
    } catch (e) {
      onToast(`Routing load error: ${(e as Error).message}`)
    }
  }

  useEffect(() => {
    void load()
  }, [])

  const patchAndSync = async (payload: Record<string, unknown>, message: string) => {
    try {
      const updated = await cortexApi.patchRouting(payload)
      setRouting(updated)
      onToast(message)
    } catch (e) {
      onToast(`Error: ${(e as Error).message}`)
    }
  }

  const setPolicy = async (subsystem: string, tier: RoutingTier) => {
    await patchAndSync({ policies: { [subsystem]: tier } }, `Updated ${subsystem} -> ${tier}`)
  }

  const setSubsystemModel = async (subsystem: string, patch: Partial<SubsystemModelOverride>) => {
    await patchAndSync(
      { subsystem_models: { [subsystem]: patch } },
      `Saved model selection for ${subsystem}`,
    )
  }

  const toggleProvider = async (name: string, enabled: boolean) => {
    await patchAndSync(
      { paid_providers: { [name]: { enabled } } },
      `${name} ${enabled ? 'enabled' : 'disabled'}`,
    )
  }

  const setProviderDefaultModel = async (name: string, model: string) => {
    const trimmed = model.trim()
    if (!trimmed) return
    await patchAndSync(
      {
        paid_providers: {
          [name]: { default_model: trimmed },
        },
      },
      `${name} default model -> ${trimmed}`,
    )
  }

  const saveProviderBudget = async (name: string) => {
    const val = Number.parseFloat(budgetDrafts[name] ?? '')
    if (Number.isNaN(val) || val < 0) {
      onToast('Budget must be a non-negative number')
      return
    }
    await patchAndSync(
      { paid_providers: { [name]: { daily_budget_usd: val } } },
      `${name} daily budget -> $${val.toFixed(2)}`,
    )
  }

  const saveProviderUrl = async (name: string) => {
    const val = (urlDrafts[name] ?? '').trim()
    if (!val.startsWith('http://') && !val.startsWith('https://')) {
      onToast('Base URL must start with http:// or https://')
      return
    }
    await patchAndSync(
      { paid_providers: { [name]: { base_url: val } } },
      `${name} endpoint -> ${val}`,
    )
  }

  const refreshProviderModels = async (providerName: string) => {
    setRefreshingProvider(providerName)
    try {
      const res = await cortexApi.fetchProviderModels(providerName)
      setLiveModels((prev) => ({ ...prev, [providerName]: res.models }))
      await load()
      onToast(
        res.note
          ? `${providerName}: ${res.models.length} models via ${res.source} (${res.note})`
          : `Synced ${res.models.length} models for ${providerName} (${res.source})`,
      )
    } catch (e) {
      onToast(`Model refresh error: ${(e as Error).message}`)
    } finally {
      setRefreshingProvider(null)
    }
  }

  const syncAll = async () => {
    setSyncingAll(true)
    try {
      const res = await cortexApi.syncAllProviders()
      setRouting(res.routing)
      const total = Object.values(res.sync.providers).reduce((acc, p) => acc + p.count, 0)
      onToast(`Synced ${total} dynamic models across all providers`)
    } catch (e) {
      onToast(`Sync all error: ${(e as Error).message}`)
    } finally {
      setSyncingAll(false)
    }
  }

  const saveApiKey = async (envName: string, providerName: string) => {
    if (!keyDraft.trim()) return
    setSavingKey(true)
    try {
      const res = await cortexApi.setSecret(envName, keyDraft.trim())
      setRouting(res.routing)
      setKeyDraft('')
      setOpenKeyEditor(null)
      onToast(`Saved ${envName} strictly to Desktop .env & synced ${providerName}`)
    } catch (e) {
      onToast(`Key save error: ${(e as Error).message}`)
    } finally {
      setSavingKey(false)
    }
  }

  const clearApiKey = async (envName: string) => {
    setSavingKey(true)
    try {
      const res = await cortexApi.clearSecret(envName)
      setRouting(res.routing)
      setKeyDraft('')
      setOpenKeyEditor(null)
      onToast(`Cleared ${envName} from Desktop .env`)
    } catch (e) {
      onToast(`Key clear error: ${(e as Error).message}`)
    } finally {
      setSavingKey(false)
    }
  }

  const getProvider = (name: string): PaidProviderInfo | undefined =>
    routing?.paid_providers.find((p) => p.name === name)

  const getProviderModels = (name: string): string[] => {
    const p = getProvider(name)
    const merged = new Set<string>([
      ...(liveModels[name] ?? []),
      ...(p?.available_models ?? []),
      ...(p?.default_model ? [p.default_model] : []),
    ])
    return Array.from(merged).filter(Boolean)
  }

  if (!routing) return <div className="text-sm text-slate-400">Loading routing policy matrix...</div>

  return (
    <div className="grid gap-4 sm:gap-6 xl:grid-cols-12">
      <section className="min-w-0 rounded-xl border border-slate-800 bg-slate-900/60 p-3.5 sm:p-5 xl:col-span-7">
        <div className="mb-4 flex flex-col gap-3 sm:flex-row sm:flex-wrap sm:items-start sm:justify-between">
          <div className="min-w-0">
            <h2 className="flex items-center gap-2 text-sm font-semibold text-white sm:text-base">
              <Cpu className="h-4 w-4 shrink-0 text-cyan-400" /> Subsystem Routing Policy &amp; Models
            </h2>
            <p className="mt-0.5 text-xs text-slate-400">
              Assign a policy tier plus specific local &amp; paid models per subsystem. Leave blank to inherit defaults.
            </p>
          </div>
          <div className="grid w-full grid-cols-2 gap-2 sm:flex sm:w-auto sm:items-center">
            <label className="flex min-w-0 flex-col rounded-lg border border-slate-800 bg-slate-950 px-2.5 py-1 text-[10px] text-slate-400">
              <span className="uppercase tracking-wider">Default Paid</span>
              <select
                value={routing.default_paid_provider}
                onChange={(e) =>
                  void patchAndSync(
                    { default_paid_provider: e.target.value },
                    `Default paid provider -> ${e.target.value}`,
                  )
                }
                className="w-full min-w-0 bg-transparent font-mono text-xs text-violet-300 focus:outline-none"
              >
                {routing.paid_providers.map((p) => (
                  <option key={p.name} value={p.name} className="bg-slate-900 text-slate-100">
                    {p.name}
                  </option>
                ))}
              </select>
            </label>
            <div className="rounded-lg border border-slate-800 bg-slate-950 px-3 py-1.5 text-right">
              <div className="text-[10px] uppercase tracking-wider text-slate-400">Today Spend</div>
              <div className="font-mono text-sm font-semibold text-cyan-300">${todayUsd.toFixed(4)}</div>
            </div>
          </div>
        </div>

        <div className="divide-y divide-slate-800/80">
          {Object.entries(routing.policies).map(([sub, currentTier]) => {
            const override: SubsystemModelOverride = routing.subsystem_models?.[sub] ?? {
              local_model: '',
              paid_provider: '',
              paid_model: '',
            }
            const effectiveProviderName = override.paid_provider || routing.default_paid_provider
            const providerInfo = getProvider(effectiveProviderName)
            const providerModelList = getProviderModels(effectiveProviderName)
            const localChoices = Array.from(
              new Set([
                ...routing.local_models,
                ...(override.local_model ? [override.local_model] : []),
              ]),
            )
            const paidChoices = Array.from(
              new Set([
                ...providerModelList,
                ...(override.paid_model ? [override.paid_model] : []),
              ]),
            )

            return (
              <div key={sub} className="space-y-2.5 py-3">
                <div className="flex flex-col gap-2 sm:flex-row sm:flex-wrap sm:items-center sm:justify-between">
                  <div className="min-w-0">
                    <span className="font-mono text-xs font-semibold text-slate-100">{sub}</span>
                    {SUBSYSTEM_HINTS[sub] && (
                      <span className="block text-[11px] text-slate-500 sm:ml-2 sm:inline">{SUBSYSTEM_HINTS[sub]}</span>
                    )}
                  </div>
                  <div className="grid w-full grid-cols-3 rounded-lg bg-slate-950 p-0.5 ring-1 ring-slate-800 sm:inline-flex sm:w-auto">
                    {TIERS.map((t) => (
                      <button
                        key={t.id}
                        onClick={() => void setPolicy(sub, t.id)}
                        className={`rounded-md px-1.5 py-1.5 text-center text-[11px] font-medium transition sm:px-2.5 sm:py-1 sm:text-xs ${
                          currentTier === t.id ? t.color : 'text-slate-400 hover:text-slate-200'
                        }`}
                      >
                        {t.label}
                      </button>
                    ))}
                  </div>
                </div>

                <div className="grid gap-2 sm:grid-cols-3">
                  {/* Local model selector */}
                  <label
                    className={`flex min-w-0 flex-col gap-0.5 text-[10px] ${
                      currentTier === 'paid_only' ? 'opacity-40' : 'text-slate-400'
                    }`}
                  >
                    <span className="uppercase tracking-wider">Local Model</span>
                    <select
                      value={override.local_model}
                      onChange={(e) => void setSubsystemModel(sub, { local_model: e.target.value })}
                      className="w-full min-w-0 rounded-md border border-slate-800 bg-slate-950 px-2 py-1.5 font-mono text-[11px] text-emerald-200 focus:border-cyan-500 focus:outline-none sm:py-1"
                    >
                      <option value="">
                        Default ({sub === 'triage' ? routing.router_model : routing.default_local_expert})
                      </option>
                      {localChoices.map((m) => (
                        <option key={m} value={m}>
                          {m}
                        </option>
                      ))}
                    </select>
                  </label>

                  {/* Paid provider selector */}
                  <label
                    className={`flex min-w-0 flex-col gap-0.5 text-[10px] ${
                      currentTier === 'local_only' ? 'opacity-40' : 'text-slate-400'
                    }`}
                  >
                    <span className="uppercase tracking-wider">Paid Provider</span>
                    <select
                      value={override.paid_provider}
                      onChange={(e) =>
                        void setSubsystemModel(sub, {
                          paid_provider: e.target.value,
                          paid_model: '',
                        })
                      }
                      className="w-full min-w-0 rounded-md border border-slate-800 bg-slate-950 px-2 py-1.5 font-mono text-[11px] text-violet-200 focus:border-cyan-500 focus:outline-none sm:py-1"
                    >
                      <option value="">Default ({routing.default_paid_provider})</option>
                      {routing.paid_providers.map((p) => (
                        <option key={p.name} value={p.name}>
                          {p.name} {p.ready ? '●' : p.secret_configured ? '(off)' : '(no key)'}
                        </option>
                      ))}
                    </select>
                  </label>

                  {/* Paid model selector */}
                  <label
                    className={`flex min-w-0 flex-col gap-0.5 text-[10px] ${
                      currentTier === 'local_only' ? 'opacity-40' : 'text-slate-400'
                    }`}
                  >
                    <span className="uppercase tracking-wider">Paid Model</span>
                    <select
                      value={override.paid_model}
                      onChange={(e) => void setSubsystemModel(sub, { paid_model: e.target.value })}
                      className="w-full min-w-0 rounded-md border border-slate-800 bg-slate-950 px-2 py-1.5 font-mono text-[11px] text-cyan-200 focus:border-cyan-500 focus:outline-none sm:py-1"
                    >
                      <option value="">
                        Default ({providerInfo?.default_model ?? 'provider default'})
                      </option>
                      {paidChoices.map((m) => (
                        <option key={m} value={m}>
                          {m}
                        </option>
                      ))}
                    </select>
                  </label>
                </div>
              </div>
            )
          })}
        </div>
      </section>

      <section className="min-w-0 rounded-xl border border-slate-800 bg-slate-900/60 p-3.5 sm:p-5 xl:col-span-5">
        <div className="mb-1 flex flex-wrap items-center justify-between gap-2">
          <h2 className="flex items-center gap-2 text-sm font-semibold text-white sm:text-base">
            <Cloud className="h-4 w-4 shrink-0 text-violet-400" /> Paid Providers &amp; Dynamic Catalogs
          </h2>
          <button
            onClick={() => void syncAll()}
            disabled={syncingAll}
            title="Refresh all provider catalogs from live APIs and models.dev"
            className="inline-flex shrink-0 items-center gap-1.5 rounded-md border border-cyan-500/40 bg-cyan-500/10 px-2.5 py-1 text-xs font-medium text-cyan-300 hover:bg-cyan-500/20 disabled:opacity-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${syncingAll ? 'animate-spin' : ''}`} />
            Sync All
          </button>
        </div>
        <p className="mb-4 flex items-start gap-1.5 text-xs text-slate-400">
          <ShieldAlert className="mt-0.5 h-3.5 w-3.5 shrink-0 text-emerald-400" />
          <span>
            Keys stay in <code className="text-slate-300">.env</code>. Models &amp; pricing sync dynamically (provider API -&gt; models.dev).
          </span>
        </p>

        <div className="space-y-3">
          {routing.paid_providers.map((p) => {
            const models = getProviderModels(p.name)
            const customDraft = customModelDrafts[p.name] ?? ''
            return (
              <div
                key={p.name}
                className="min-w-0 space-y-2 rounded-lg border border-slate-800 bg-slate-950/70 p-3"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex min-w-0 flex-wrap items-center gap-1.5">
                    <span className="text-sm font-semibold capitalize text-white">{p.name}</span>
                    <button
                      onClick={() => {
                        setKeyDraft('')
                        setOpenKeyEditor(openKeyEditor === p.name ? null : p.name)
                      }}
                      title={`Write-only: saves ${p.api_key_env} strictly to Desktop .env`}
                      className={`inline-flex max-w-full items-center gap-1 truncate rounded px-1.5 py-0.5 text-[10px] transition ${
                        p.secret_configured
                          ? 'bg-emerald-500/15 text-emerald-300 hover:bg-emerald-500/25'
                          : 'bg-amber-500/15 text-amber-300 hover:bg-amber-500/25'
                      }`}
                    >
                      <KeyRound className="h-2.5 w-2.5 shrink-0" />
                      <span className="truncate">
                        {p.secret_configured ? `${p.api_key_env} ✓` : `Set ${p.api_key_env}`}
                      </span>
                    </button>
                    {p.catalog_source && p.catalog_source !== 'none' && (
                      <span className="rounded bg-slate-800/80 px-1.5 py-0.5 font-mono text-[9px] text-slate-400">
                        {p.catalog_source} · {models.length}
                      </span>
                    )}
                  </div>
                  <div className="flex shrink-0 items-center gap-1.5">
                    <button
                      onClick={() => void refreshProviderModels(p.name)}
                      disabled={refreshingProvider === p.name}
                      title="Fetch live models from provider API"
                      className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-900 px-2 py-1 text-[11px] text-slate-300 hover:bg-slate-800 disabled:opacity-50"
                    >
                      <RefreshCw
                        className={`h-3 w-3 ${refreshingProvider === p.name ? 'animate-spin' : ''}`}
                      />
                      Sync
                    </button>
                    <button
                      onClick={() => void toggleProvider(p.name, !p.enabled)}
                      className={`rounded-md px-2.5 py-1 text-xs font-medium ${
                        p.enabled
                          ? 'bg-cyan-600 text-white'
                          : 'border border-slate-700 bg-slate-900 text-slate-400'
                      }`}
                    >
                      {p.enabled ? 'Enabled' : 'Off'}
                    </button>
                  </div>
                </div>

                {/* Write-only API key editor (saves strictly to Desktop .env, never returned) */}
                {openKeyEditor === p.name && (
                  <div className="space-y-1.5 rounded-md border border-cyan-500/30 bg-slate-900/90 p-2">
                    <div className="text-[10px] text-slate-400">
                      Write-only: saves <code className="break-all text-cyan-300">{p.api_key_env}</code> strictly to Desktop{' '}
                      <code className="text-slate-300">.env</code> (chmod 600)
                    </div>
                    <div className="flex flex-col gap-1.5 sm:flex-row">
                      <input
                        type="password"
                        autoComplete="off"
                        value={keyDraft}
                        onChange={(e) => setKeyDraft(e.target.value)}
                        onKeyDown={(e) => {
                          if (e.key === 'Enter' && keyDraft.trim()) {
                            void saveApiKey(p.api_key_env, p.name)
                          }
                        }}
                        placeholder={p.secret_configured ? 'Enter new key to replace...' : `Paste ${p.api_key_env}...`}
                        className="min-w-0 flex-1 rounded border border-slate-700 bg-slate-950 px-2 py-1.5 font-mono text-[11px] text-white focus:border-cyan-500 focus:outline-none sm:py-1"
                      />
                      <div className="flex gap-1.5">
                        <button
                          disabled={savingKey || !keyDraft.trim()}
                          onClick={() => void saveApiKey(p.api_key_env, p.name)}
                          className="flex-1 rounded bg-cyan-600 px-2.5 py-1.5 text-[11px] font-medium text-white hover:bg-cyan-500 disabled:opacity-50 sm:flex-initial sm:py-1"
                        >
                          Save
                        </button>
                        {p.secret_configured && (
                          <button
                            disabled={savingKey}
                            onClick={() => void clearApiKey(p.api_key_env)}
                            className="rounded border border-rose-800/60 bg-rose-950/50 px-2 py-1.5 text-[11px] text-rose-300 hover:bg-rose-900/60 disabled:opacity-50 sm:py-1"
                          >
                            Clear
                          </button>
                        )}
                      </div>
                    </div>
                  </div>
                )}

                {/* Default model selector */}
                <div className="grid gap-2 sm:grid-cols-12">
                  <label className="flex min-w-0 flex-col gap-0.5 text-[10px] text-slate-400 sm:col-span-8">
                    <span className="uppercase tracking-wider">Default Model</span>
                    <select
                      value={p.default_model}
                      onChange={(e) => void setProviderDefaultModel(p.name, e.target.value)}
                      className="w-full min-w-0 rounded-md border border-slate-800 bg-slate-900 px-2 py-1.5 font-mono text-[11px] text-slate-100 focus:border-cyan-500 focus:outline-none sm:py-1"
                    >
                      {models.map((m) => (
                        <option key={m} value={m}>
                          {m}
                        </option>
                      ))}
                    </select>
                  </label>

                  <label className="flex min-w-0 flex-col gap-0.5 text-[10px] text-slate-400 sm:col-span-4">
                    <span className="uppercase tracking-wider">Daily Cap ($)</span>
                    <div className="flex gap-1">
                      <input
                        type="number"
                        min={0}
                        step={0.5}
                        value={budgetDrafts[p.name] ?? String(p.daily_budget_usd)}
                        onChange={(e) =>
                          setBudgetDrafts((prev) => ({ ...prev, [p.name]: e.target.value }))
                        }
                        onBlur={() => {
                          if (Number.parseFloat(budgetDrafts[p.name] ?? '') !== p.daily_budget_usd) {
                            void saveProviderBudget(p.name)
                          }
                        }}
                        className="w-full min-w-0 rounded-md border border-slate-800 bg-slate-900 px-2 py-1.5 font-mono text-[11px] text-slate-100 focus:border-cyan-500 focus:outline-none sm:py-1"
                      />
                    </div>
                  </label>
                </div>

                {/* Editable Base URL */}
                <label className="flex min-w-0 flex-col gap-0.5 text-[10px] text-slate-500">
                  <span className="uppercase tracking-wider">API Base URL</span>
                  <input
                    value={urlDrafts[p.name] ?? p.base_url}
                    onChange={(e) =>
                      setUrlDrafts((prev) => ({ ...prev, [p.name]: e.target.value }))
                    }
                    onBlur={() => {
                      const draft = (urlDrafts[p.name] ?? '').trim()
                      if (draft && draft !== p.base_url) {
                        void saveProviderUrl(p.name)
                      }
                    }}
                    className="w-full min-w-0 rounded border border-slate-800/80 bg-slate-900/60 px-2 py-1 font-mono text-[10px] text-slate-300 focus:border-cyan-500 focus:outline-none sm:py-0.5"
                  />
                </label>

                {/* Custom model ID input + spend footer */}
                <div className="flex flex-wrap items-center justify-between gap-2 pt-0.5">
                  <div className="flex min-w-0 flex-1 items-center gap-1">
                    <input
                      value={customDraft}
                      onChange={(e) =>
                        setCustomModelDrafts((prev) => ({ ...prev, [p.name]: e.target.value }))
                      }
                      onKeyDown={(e) => {
                        if (e.key === 'Enter' && customDraft.trim()) {
                          void setProviderDefaultModel(p.name, customDraft)
                          setCustomModelDrafts((prev) => ({ ...prev, [p.name]: '' }))
                        }
                      }}
                      placeholder="Custom model ID..."
                      className="w-full min-w-0 rounded border border-slate-800/80 bg-slate-900/80 px-2 py-1 font-mono text-[11px] text-slate-300 placeholder:text-slate-600 focus:border-cyan-500 focus:outline-none sm:max-w-[220px] sm:py-0.5"
                    />
                    {customDraft.trim() && (
                      <button
                        onClick={() => {
                          void setProviderDefaultModel(p.name, customDraft)
                          setCustomModelDrafts((prev) => ({ ...prev, [p.name]: '' }))
                        }}
                        className="shrink-0 rounded bg-slate-800 px-2 py-1 text-[10px] font-medium text-cyan-300 hover:bg-slate-700 sm:py-0.5"
                      >
                        Use
                      </button>
                    )}
                  </div>
                  <span className="shrink-0 font-mono text-[10px] text-slate-500">
                    ${p.today_usd.toFixed(3)} / ${p.daily_budget_usd.toFixed(2)} today
                  </span>
                </div>
              </div>
            )
          })}
        </div>
      </section>
    </div>
  )
}
