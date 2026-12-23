import { FolderCog, Gauge, Save } from 'lucide-react'
import { useEffect, useState } from 'react'
import { cortexApi } from '../api/client'
import type { HardwareScanReport } from '../types/cortex'

interface Props {
  onToast: (msg: string) => void
}

export function SettingsHardware({ onToast }: Props) {
  const [paths, setPaths] = useState<Record<string, string>>({})
  const [hardware, setHardware] = useState<Record<string, string | number>>({})
  const [modelsCfg, setModelsCfg] = useState<{
    default_expert: string
    router_model: string
    auto_discover_ollama: boolean
    auto_discover_gguf_dir: string
    auto_discover_gguf_dirs: string[]
  }>({
    default_expert: '',
    router_model: '',
    auto_discover_ollama: true,
    auto_discover_gguf_dir: '~/models',
    auto_discover_gguf_dirs: [],
  })
  const [extraDirDraft, setExtraDirDraft] = useState('')
  const [scan, setScan] = useState<HardwareScanReport | null>(null)
  const [scanning, setScanning] = useState(false)
  const [benchTarget, setBenchTarget] = useState('')
  const [benchmarking, setBenchmarking] = useState(false)
  const [benchRes, setBenchRes] = useState<{
    ok: boolean
    model?: string
    score?: number
    max_score?: number
    verdict?: string
    summary?: string
    total_elapsed_s?: number
    avg_tok_per_s?: number
    checks?: Array<{ id: string; name: string; passed: boolean; elapsed_s: number; detail: string }>
    reference_baselines?: Array<{ model: string; size: string; speed: string; suite_score: string; role: string }>
    error?: string
  } | null>(null)

  useEffect(() => {
    void cortexApi
      .getConfig()
      .then((cfg) => {
        setPaths((cfg.paths as Record<string, string>) || {})
        setHardware((cfg.hardware as Record<string, string | number>) || {})
        const m = (cfg.models as Record<string, unknown>) || {}
        setModelsCfg({
          default_expert: String(m.default_expert || ''),
          router_model: String(m.router_model || ''),
          auto_discover_ollama: m.auto_discover_ollama !== false,
          auto_discover_gguf_dir: String(m.auto_discover_gguf_dir || '~/models'),
          auto_discover_gguf_dirs: Array.isArray(m.auto_discover_gguf_dirs)
            ? m.auto_discover_gguf_dirs.map((x) => String(x))
            : [],
        })
      })
      .catch((e) => onToast(`Config load error: ${(e as Error).message}`))
  }, [])

  const saveSettings = async () => {
    try {
      await cortexApi.patchConfig({ paths, hardware, models: modelsCfg })
      onToast('Saved brain.toml (GGUF directories, router, & hardware)')
    } catch (e) {
      onToast(`Save error: ${(e as Error).message}`)
    }
  }

  const runScan = async () => {
    setScanning(true)
    try {
      setScan(await cortexApi.scanHardware())
      onToast('Hardware & GGUF context scan complete')
    } catch (e) {
      onToast(`Scan error: ${(e as Error).message}`)
    } finally {
      setScanning(false)
    }
  }

  const runModelBench = async (targetModel: string) => {
    const clean = targetModel.trim()
    if (!clean) {
      onToast('Enter or select a model name to benchmark first')
      return
    }
    setBenchmarking(true)
    setBenchRes(null)
    try {
      const res = await cortexApi.benchmarkModel(clean)
      setBenchRes(res)
      onToast(res.summary || `Benchmark finished for ${clean}`)
    } catch (e) {
      const msg = (e as Error).message
      setBenchRes({ ok: false, model: clean, error: msg })
      onToast(`Benchmark error: ${msg}`)
    } finally {
      setBenchmarking(false)
    }
  }

  return (
    <div className="grid gap-4 sm:gap-6 lg:grid-cols-2">
      <section className="min-w-0 rounded-xl border border-slate-800 bg-slate-900/60 p-3.5 sm:p-5">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
          <h2 className="flex items-center gap-2 text-sm font-semibold text-white sm:text-base">
            <FolderCog className="h-4 w-4 shrink-0 text-cyan-400" />
            <span>
              Directories &amp; Hardware (<code className="font-mono text-xs text-cyan-300">brain.toml</code>)
            </span>
          </h2>
          <button
            onClick={() => void saveSettings()}
            className="flex shrink-0 items-center gap-1 rounded-lg bg-cyan-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-cyan-500"
          >
            <Save className="h-3.5 w-3.5" /> Save
          </button>
        </div>

        <div className="space-y-3">
          {Object.entries(paths).map(([k, v]) => (
            <label key={k} className="block min-w-0">
              <span className="block truncate font-mono text-[11px] text-slate-400">paths.{k}</span>
              <input
                value={v}
                onChange={(e) => setPaths((prev) => ({ ...prev, [k]: e.target.value }))}
                className="mt-1 w-full min-w-0 rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-xs text-white"
              />
            </label>
          ))}
          <div className="grid grid-cols-1 gap-3 pt-2 sm:grid-cols-2">
            {(['expert_ctx', 'distill_ctx', 'cline_ctx', 'gui_vram_overhead_mb'] as const).map((k) => (
              <label key={k} className="block min-w-0">
                <span className="block truncate font-mono text-[11px] text-slate-400">hardware.{k}</span>
                <input
                  type="number"
                  value={hardware[k] ?? 0}
                  onChange={(e) => setHardware((prev) => ({ ...prev, [k]: Number(e.target.value) }))}
                  className="mt-1 w-full min-w-0 rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-xs text-white"
                />
              </label>
            ))}
          </div>

          <div className="mt-3 space-y-2.5 border-t border-slate-800 pt-3">
            <h3 className="text-xs font-semibold text-cyan-300">Local Model Providers &amp; llama.cpp GGUF Directories</h3>
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
              <label className="block min-w-0">
                <span className="block font-mono text-[11px] text-slate-400">models.default_expert</span>
                <input
                  value={modelsCfg.default_expert}
                  onChange={(e) => setModelsCfg((p) => ({ ...p, default_expert: e.target.value }))}
                  className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-white"
                />
              </label>
              <label className="block min-w-0">
                <span className="block font-mono text-[11px] text-slate-400">models.router_model (Triage)</span>
                <input
                  value={modelsCfg.router_model}
                  onChange={(e) => setModelsCfg((p) => ({ ...p, router_model: e.target.value }))}
                  placeholder="qwen2.5:1.5b or any local/paid model"
                  className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-white"
                />
              </label>
            </div>
            <label className="block min-w-0">
              <span className="block font-mono text-[11px] text-slate-400">models.auto_discover_gguf_dir (Primary GGUF folder)</span>
              <input
                value={modelsCfg.auto_discover_gguf_dir}
                onChange={(e) => setModelsCfg((p) => ({ ...p, auto_discover_gguf_dir: e.target.value }))}
                placeholder="~/models"
                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-white"
              />
            </label>
            <div className="space-y-1.5">
              <span className="block font-mono text-[11px] text-slate-400">Extra GGUF Directories (llama.cpp auto-discovery)</span>
              <div className="flex gap-1.5">
                <input
                  value={extraDirDraft}
                  onChange={(e) => setExtraDirDraft(e.target.value)}
                  placeholder="/mnt/ssd/gguf-models"
                  className="min-w-0 flex-1 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-white"
                />
                <button
                  type="button"
                  onClick={() => {
                    const clean = extraDirDraft.trim()
                    if (!clean || modelsCfg.auto_discover_gguf_dirs.includes(clean)) return
                    setModelsCfg((p) => ({ ...p, auto_discover_gguf_dirs: [...p.auto_discover_gguf_dirs, clean] }))
                    setExtraDirDraft('')
                  }}
                  className="rounded-lg bg-slate-800 px-3 py-1.5 text-xs text-cyan-300 hover:bg-slate-700"
                >
                  Add Folder
                </button>
              </div>
              {modelsCfg.auto_discover_gguf_dirs.length > 0 && (
                <div className="flex flex-wrap gap-1.5 pt-1">
                  {modelsCfg.auto_discover_gguf_dirs.map((d) => (
                    <span
                      key={d}
                      className="inline-flex items-center gap-1.5 rounded bg-slate-800 px-2 py-0.5 font-mono text-[11px] text-slate-200"
                    >
                      {d}
                      <button
                        type="button"
                        onClick={() =>
                          setModelsCfg((p) => ({
                            ...p,
                            auto_discover_gguf_dirs: p.auto_discover_gguf_dirs.filter((x) => x !== d),
                          }))
                        }
                        className="text-rose-400 hover:text-rose-300"
                      >
                        ×
                      </button>
                    </span>
                  ))}
                </div>
              )}
            </div>
            <label className="flex items-center gap-2 text-xs text-slate-300">
              <input
                type="checkbox"
                checked={modelsCfg.auto_discover_ollama}
                onChange={(e) => setModelsCfg((p) => ({ ...p, auto_discover_ollama: e.target.checked }))}
                className="rounded border-slate-700 bg-slate-950"
              />
              Auto-discover installed Ollama models
            </label>

            <div className="mt-2 space-y-2 rounded-lg border border-slate-800 bg-slate-950/60 p-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="text-xs font-semibold text-emerald-300">Model Readiness Benchmark (5 Isolated Checks)</span>
                <div className="flex flex-wrap gap-1.5">
                  <button
                    type="button"
                    disabled={benchmarking}
                    onClick={() => void runModelBench(benchTarget || modelsCfg.default_expert)}
                    className="rounded bg-emerald-700 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-emerald-600 disabled:opacity-50"
                  >
                    {benchmarking ? 'Testing...' : 'Test Primary Model'}
                  </button>
                  <button
                    type="button"
                    disabled={benchmarking || !modelsCfg.router_model}
                    onClick={() => void runModelBench(modelsCfg.router_model)}
                    className="rounded bg-slate-800 px-2.5 py-1 text-[11px] font-medium text-slate-200 hover:bg-slate-700 disabled:opacity-50"
                  >
                    Test Router Model
                  </button>
                </div>
              </div>
              <input
                value={benchTarget}
                onChange={(e) => setBenchTarget(e.target.value)}
                placeholder={`Optional override (blank = ${modelsCfg.default_expert || 'default_expert'})`}
                className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1 font-mono text-[11px] text-white"
              />
              {benchRes && (
                <div className="space-y-1 rounded border border-slate-800 bg-slate-900/70 p-2 text-[11px]">
                  {!benchRes.ok ? (
                    <p className="text-rose-300">{benchRes.error || 'Benchmark failed'}</p>
                  ) : (
                    <>
                      <p
                        className={
                          benchRes.verdict === 'recommended'
                            ? 'font-semibold text-emerald-300'
                            : benchRes.verdict === 'caution'
                              ? 'font-semibold text-amber-300'
                              : 'font-semibold text-rose-300'
                        }
                      >
                        {benchRes.summary} ({benchRes.total_elapsed_s}s, {benchRes.avg_tok_per_s} tok/s)
                      </p>
                      {(benchRes.checks || []).map((c) => (
                        <div key={c.id} className="text-slate-300">
                          <span className={c.passed ? 'text-emerald-400' : 'text-rose-400'}>
                            {c.passed ? '[PASS]' : '[FAIL]'}
                          </span>{' '}
                          {c.name} ({c.elapsed_s}s)
                        </div>
                      ))}
                      {(benchRes.reference_baselines || []).length > 0 && (
                        <div className="mt-2 border-t border-slate-800 pt-2">
                          <p className="mb-1 text-[10px] font-semibold uppercase tracking-wide text-cyan-300">
                            Measured Local Reference Baselines (RTX 4090)
                          </p>
                          <div className="space-y-1 text-[10px] text-slate-400">
                            {(benchRes.reference_baselines || []).map((b) => (
                              <div key={b.model} className="flex flex-wrap justify-between gap-1">
                                <span className="font-mono text-slate-200">
                                  {b.model} ({b.size}, {b.speed})
                                </span>
                                <span>
                                  {b.suite_score} - {b.role}
                                </span>
                              </div>
                            ))}
                          </div>
                        </div>
                      )}
                    </>
                  )}
                </div>
              )}
            </div>
          </div>
        </div>
      </section>

      <section className="min-w-0 rounded-xl border border-slate-800 bg-slate-900/60 p-3.5 sm:p-5">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
          <h2 className="flex items-center gap-2 text-sm font-semibold text-white sm:text-base">
            <Gauge className="h-4 w-4 shrink-0 text-emerald-400" /> VRAM &amp; Context Auto-Scanner
          </h2>
          <button
            disabled={scanning}
            onClick={() => void runScan()}
            className="shrink-0 rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-emerald-500 disabled:opacity-50"
          >
            {scanning ? 'Scanning...' : 'Scan Hardware & GGUFs'}
          </button>
        </div>

        {!scan ? (
          <p className="text-xs text-slate-400">
            Click Scan to inspect live GPU VRAM, GGUF headers, CPU-offloaded tensors, and calculate exact safe context
            limits for Desktop GUI vs Headless modes.
          </p>
        ) : (
          <div className="space-y-3">
            {scan.gpu && (
              <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-3 text-xs">
                <div className="font-semibold text-white">{scan.gpu.name}</div>
                <div className="text-slate-400">
                  VRAM: {scan.gpu.vram_used_mb} / {scan.gpu.vram_total_mb} MiB · GUI mode: {scan.gui.mode}
                </div>
              </div>
            )}
            {scan.models.map((m) => (
              <div key={m.name} className="min-w-0 rounded-lg border border-slate-800 bg-slate-950/70 p-3 text-xs">
                <div className="flex flex-wrap items-center justify-between gap-1.5">
                  <span className="min-w-0 break-words font-semibold text-white">{m.name}</span>
                  <span className="shrink-0 font-mono text-slate-400">current: {m.current_ctx_size}</span>
                </div>
                {m.recommendations && (
                  <div className="mt-2 grid grid-cols-1 gap-2 font-mono text-[11px] sm:grid-cols-2">
                    <div className="rounded bg-slate-900 p-2">
                      <div className="text-slate-400">Desktop GUI</div>
                      <div className="text-cyan-300">
                        q8_0: {m.recommendations.desktop_gui.recommended_ctx.q8_0}
                      </div>
                      <div className="text-emerald-300">
                        q4_0: {m.recommendations.desktop_gui.recommended_ctx.q4_0}
                      </div>
                    </div>
                    <div className="rounded bg-slate-900 p-2">
                      <div className="text-slate-400">Headless</div>
                      <div className="text-cyan-300">
                        q8_0: {m.recommendations.headless.recommended_ctx.q8_0}
                      </div>
                      <div className="text-emerald-300">
                        q4_0: {m.recommendations.headless.recommended_ctx.q4_0}
                      </div>
                    </div>
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </section>
    </div>
  )
}
