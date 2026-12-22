import { Activity, Cpu, Monitor, MonitorOff, Power, Trash2, Zap } from 'lucide-react'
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
    <header className="z-20 border-b border-slate-800/80 bg-slate-950/90 backdrop-blur sm:sticky sm:top-0">
      <div className="mx-auto flex max-w-7xl flex-col gap-3 px-3 py-3 sm:flex-row sm:flex-wrap sm:items-center sm:justify-between sm:gap-4 sm:px-5 sm:py-3.5">
        <div className="flex items-center justify-between gap-3">
          <div className="flex min-w-0 items-center gap-2.5 sm:gap-3">
            <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-cyan-500/15 text-cyan-400 ring-1 ring-cyan-500/30 sm:h-9 sm:w-9">
              <Cpu className="h-4 w-4 sm:h-5 sm:w-5" />
            </div>
            <div className="min-w-0">
              <h1 className="truncate text-sm font-semibold tracking-tight text-white sm:text-base">
                br.ai.n · Cortex
              </h1>
              <p className="truncate text-[11px] text-slate-400 sm:text-xs">
                System Dashboard &amp; Build Automation
              </p>
            </div>
          </div>

          <div
            className={`flex shrink-0 items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11px] font-medium sm:hidden ${badgeStyle}`}
          >
            <span className={`h-2 w-2 rounded-full ${dotStyle}`} />
            <span>{rawState.replaceAll('_', ' ')}</span>
          </div>
        </div>

        <div className="flex flex-col gap-2 sm:flex-row sm:flex-wrap sm:items-center sm:gap-2.5">
          <div className="flex flex-wrap items-center gap-1.5 sm:gap-2">
            <div
              className={`hidden items-center gap-2 rounded-full border px-3 py-1 text-xs font-medium sm:flex ${badgeStyle}`}
            >
              <span className={`h-2 w-2 rounded-full ${dotStyle}`} />
              <span>PC: {rawState.replaceAll('_', ' ')}</span>
            </div>

            {desktop?.gpu && (
              <div className="flex items-center gap-1.5 rounded-full border border-slate-800 bg-slate-900 px-2.5 py-1 text-[11px] text-slate-300 sm:gap-2 sm:px-3 sm:text-xs">
                <Activity className="h-3.5 w-3.5 shrink-0 text-cyan-400" />
                <span>
                  VRAM {(desktop.gpu.vram_used_mb / 1024).toFixed(1)}/{(desktop.gpu.vram_total_mb / 1024).toFixed(0)} GB (
                  {desktop.gpu.temperature_c}°C)
                </span>
              </div>
            )}

            {desktop?.gui && (
              <span className="rounded-full border border-slate-800 bg-slate-900 px-2.5 py-1 text-[11px] text-slate-400 sm:text-xs">
                GUI: {desktop.gui.mode}
              </span>
            )}
          </div>

          <div className="grid grid-cols-2 gap-1.5 sm:flex sm:flex-wrap sm:items-center sm:pl-1">
            {isOffline && (
              <button
                disabled={busyAction}
                onClick={() => runAction(() => cortexApi.wakeDesktop())}
                className="col-span-2 flex min-h-[36px] items-center justify-center gap-1 rounded-lg bg-cyan-600 px-2.5 py-1.5 text-xs font-medium text-white hover:bg-cyan-500 disabled:opacity-50 sm:col-span-1 sm:min-h-0"
              >
                <Zap className="h-3.5 w-3.5 shrink-0" /> Wake PC
              </button>
            )}
            <button
              disabled={busyAction || isOffline}
              onClick={() => runAction(() => cortexApi.freeVram())}
              title="Unload active local LLM models and release ComfyUI VRAM"
              className="flex min-h-[36px] items-center justify-center gap-1 rounded-lg border border-cyan-800/70 bg-cyan-950/40 px-2 py-1.5 text-[11px] text-cyan-200 hover:bg-cyan-900/50 disabled:opacity-40 sm:min-h-0 sm:px-2.5 sm:text-xs"
            >
              <Trash2 className="h-3.5 w-3.5 shrink-0 text-cyan-400" />
              <span className="truncate">Free VRAM</span>
            </button>
            <button
              disabled={busyAction || isOffline}
              onClick={() => runAction(() => cortexApi.startGui())}
              title="Start gdm3 (Screen On)"
              className="flex min-h-[36px] items-center justify-center gap-1 rounded-lg border border-slate-700 bg-slate-900 px-2 py-1.5 text-[11px] text-slate-200 hover:bg-slate-800 disabled:opacity-40 sm:min-h-0 sm:px-2.5 sm:text-xs"
            >
              <Monitor className="h-3.5 w-3.5 shrink-0 text-emerald-400" />
              <span className="truncate">Screen On</span>
            </button>
            <button
              disabled={busyAction || isOffline}
              onClick={() => runAction(() => cortexApi.stopGui(false))}
              title="Stop gdm3 (Headless VRAM mode - guarded if user logged in)"
              className="flex min-h-[36px] items-center justify-center gap-1 rounded-lg border border-slate-700 bg-slate-900 px-2 py-1.5 text-[11px] text-slate-200 hover:bg-slate-800 disabled:opacity-40 sm:min-h-0 sm:px-2.5 sm:text-xs"
            >
              <MonitorOff className="h-3.5 w-3.5 shrink-0 text-amber-400" />
              <span className="truncate">Headless</span>
            </button>
            <button
              disabled={busyAction || isOffline}
              onClick={() => {
                if (window.confirm('Shut down the Desktop PC?')) {
                  runAction(() => cortexApi.shutdownHost(false))
                }
              }}
              title="Safe Shutdown Desktop PC"
              className="flex min-h-[36px] items-center justify-center gap-1 rounded-lg border border-rose-900/60 bg-rose-950/50 px-2 py-1.5 text-[11px] text-rose-300 hover:bg-rose-900/60 disabled:opacity-40 sm:min-h-0 sm:px-2.5 sm:text-xs"
            >
              <Power className="h-3.5 w-3.5 shrink-0" />
              <span className="truncate">Shutdown</span>
            </button>
          </div>
        </div>
      </div>
    </header>
  )
}
