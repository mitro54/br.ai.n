import { Activity, Cpu, Monitor, MonitorOff, Power, Zap } from 'lucide-react'
import { useState } from 'react'
import { cortexApi } from '../api/client'
import type { NodeStatusResponse } from '../types/cortex'

interface Props {
  status: NodeStatusResponse | null
  onRefresh: () => void
  onToast: (msg: string) => void
}

export function StatusBar({ status, onRefresh, onToast }: Props) {
  const [busyAction, setBusyAction] = useState(false)

  const desktop = status?.node === 'router' ? status.desktop : status
  const rawState = status?.node === 'router' ? (status.desktop_status ?? 'offline') : (status?.status ?? 'offline')
  const isOffline = rawState === 'offline'
  const isBusy = Boolean(status?.busy)

  const badgeStyle = isOffline
    ? 'bg-rose-500/15 text-rose-300 border-rose-500/40'
    : isBusy
      ? 'bg-amber-500/15 text-amber-300 border-amber-500/40'
      : 'bg-emerald-500/15 text-emerald-300 border-emerald-500/40'

  const dotStyle = isOffline ? 'bg-rose-400' : isBusy ? 'bg-amber-400 animate-pulse' : 'bg-emerald-400'

  const runAction = async (fn: () => Promise<{ message?: string }>) => {
    setBusyAction(true)
    try {
      const res = await fn()
      onToast(res.message || 'Done')
      onRefresh()
    } catch (e) {
      onToast(`Error: ${(e as Error).message}`)
    } finally {
      setBusyAction(false)
    }
  }

  return (
    <header className="sticky top-0 z-20 border-b border-slate-800/80 bg-slate-950/90 backdrop-blur">
      <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-4 px-5 py-3.5">
        <div className="flex items-center gap-3">
          <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-cyan-500/15 text-cyan-400 ring-1 ring-cyan-500/30">
            <Cpu className="h-5 w-5" />
          </div>
          <div>
            <div className="flex items-center gap-2">
              <h1 className="text-base font-semibold tracking-tight text-white">br.ai.n · Cortex</h1>
              <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] font-medium uppercase tracking-wider text-slate-400">
                hu.ma.n
              </span>
            </div>
            <p className="text-xs text-slate-400">Personal AI Control Plane & Automation Center</p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2.5">
          <div className={`flex items-center gap-2 rounded-full border px-3 py-1 text-xs font-medium ${badgeStyle}`}>
            <span className={`h-2 w-2 rounded-full ${dotStyle}`} />
            <span>PC: {rawState.replaceAll('_', ' ')}</span>
          </div>

          {desktop?.gpu && (
            <div className="flex items-center gap-2 rounded-full border border-slate-800 bg-slate-900 px-3 py-1 text-xs text-slate-300">
              <Activity className="h-3.5 w-3.5 text-cyan-400" />
              <span>
                VRAM {(desktop.gpu.vram_used_mb / 1024).toFixed(1)}/{(desktop.gpu.vram_total_mb / 1024).toFixed(0)} GB (
                {desktop.gpu.temperature_c}°C)
              </span>
            </div>
          )}

          {desktop?.gui && (
            <span className="rounded-full border border-slate-800 bg-slate-900 px-2.5 py-1 text-xs text-slate-400">
              GUI: {desktop.gui.mode}
            </span>
          )}

          <div className="flex items-center gap-1.5 pl-1">
            {isOffline && (
              <button
                disabled={busyAction}
                onClick={() => runAction(() => cortexApi.wakeDesktop())}
                className="flex items-center gap-1 rounded-lg bg-cyan-600 px-2.5 py-1.5 text-xs font-medium text-white hover:bg-cyan-500 disabled:opacity-50"
              >
                <Zap className="h-3.5 w-3.5" /> Wake
              </button>
            )}
            <button
              disabled={busyAction || isOffline}
              onClick={() => runAction(() => cortexApi.startGui())}
              title="Start gdm3 (Screen On)"
              className="flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs text-slate-200 hover:bg-slate-800 disabled:opacity-40"
            >
              <Monitor className="h-3.5 w-3.5 text-emerald-400" /> Screen On
            </button>
            <button
              disabled={busyAction || isOffline}
              onClick={() => runAction(() => cortexApi.stopGui(false))}
              title="Stop gdm3 (Headless VRAM mode — guarded if user logged in)"
              className="flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs text-slate-200 hover:bg-slate-800 disabled:opacity-40"
            >
              <MonitorOff className="h-3.5 w-3.5 text-amber-400" /> Headless
            </button>
            <button
              disabled={busyAction || isOffline}
              onClick={() => {
                if (window.confirm('Shut down the Desktop PC?')) {
                  runAction(() => cortexApi.shutdownHost(false))
                }
              }}
              title="Safe Shutdown Desktop PC"
              className="flex items-center gap-1 rounded-lg border border-rose-900/60 bg-rose-950/50 px-2.5 py-1.5 text-xs text-rose-300 hover:bg-rose-900/60 disabled:opacity-40"
            >
              <Power className="h-3.5 w-3.5" /> Shutdown
            </button>
          </div>
        </div>
      </div>
    </header>
  )
}
