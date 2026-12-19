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
  const [scan, setScan] = useState<HardwareScanReport | null>(null)
  const [scanning, setScanning] = useState(false)

  useEffect(() => {
    void cortexApi
      .getConfig()
      .then((cfg) => {
        setPaths((cfg.paths as Record<string, string>) || {})
        setHardware((cfg.hardware as Record<string, string | number>) || {})
      })
      .catch((e) => onToast(`Config load error: ${(e as Error).message}`))
  }, [])

  const saveSettings = async () => {
    try {
      await cortexApi.patchConfig({ paths, hardware })
      onToast('Saved brain.toml (Desktop source of truth)')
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
