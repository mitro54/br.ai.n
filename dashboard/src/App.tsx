import { BookOpen, Cpu, Hammer, HelpCircle, ShieldCheck, Sliders, Sparkles } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'
import { cortexApi } from './api/client'
import { BuildCenter } from './components/BuildCenter'
import { DashboardGuideModal } from './components/DashboardGuideModal'
import { KnowledgeBase } from './components/KnowledgeBase'
import { OrgansHub } from './components/OrgansHub'
import { PermissionsBoard } from './components/PermissionsBoard'
import { RoutingMatrix } from './components/RoutingMatrix'
import { SettingsHardware } from './components/SettingsHardware'
import { StatusBar } from './components/StatusBar'
import type { NodeStatusResponse } from './types/cortex'

type TabId = 'routing' | 'permissions' | 'organs' | 'builds' | 'kb' | 'settings'

const TABS: Array<{ id: TabId; label: string; shortLabel: string; icon: typeof Cpu }> = [
  { id: 'routing', label: 'Routing & Paid Models', shortLabel: 'Routing', icon: Cpu },
  { id: 'permissions', label: 'Permissions & Body', shortLabel: 'Permissions', icon: ShieldCheck },
  { id: 'organs', label: 'Automation & Mind', shortLabel: 'Organs', icon: Sparkles },
  { id: 'builds', label: 'Builds & Checkpoints', shortLabel: 'Builds', icon: Hammer },
  { id: 'kb', label: 'KB & Memory', shortLabel: 'KB / Mem', icon: BookOpen },
  { id: 'settings', label: 'Settings & Hardware', shortLabel: 'Settings', icon: Sliders },
]

export default function App() {
  const [tab, setTab] = useState<TabId>('routing')
  const [status, setStatus] = useState<NodeStatusResponse | null>(null)
  const [pendingApprovals, setPendingApprovals] = useState<number>(0)
  const [toast, setToast] = useState<string | null>(null)
  const [showGuide, setShowGuide] = useState(false)

  const showToast = useCallback((msg: string) => {
    setToast(msg)
    window.setTimeout(() => setToast((cur) => (cur === msg ? null : cur)), 4000)
  }, [])

  const refreshStatus = useCallback(async () => {
    try {
      setStatus(await cortexApi.getStatus())
    } catch {
      setStatus({ node: 'router', desktop_status: 'offline', desktop_online: false, busy: false })
    }
    try {
      const apr = await cortexApi.listHumanApprovals('pending')
      setPendingApprovals((apr.approvals ?? []).length)
    } catch {
      // hu.ma.n may not be running in standalone br.ai.n mode
    }
  }, [])

  useEffect(() => {
    void refreshStatus()
    const timer = window.setInterval(() => void refreshStatus(), 5000)
    return () => window.clearInterval(timer)
  }, [refreshStatus])

  return (
    <div className="min-h-screen overflow-x-clip bg-slate-950 text-slate-100">
      <StatusBar status={status} onRefresh={() => void refreshStatus()} onToast={showToast} />

      <main className="mx-auto max-w-7xl px-3 py-4 sm:px-5 sm:py-6">
        <nav className="mb-5 grid grid-cols-2 gap-1.5 border-b border-slate-800/80 pb-3 sm:mb-6 sm:flex sm:flex-wrap sm:gap-2">
          {TABS.map(({ id, label, shortLabel, icon: Icon }, idx) => (
            <button
              key={id}
              onClick={() => setTab(id)}
              className={`flex min-h-[38px] items-center justify-center gap-1.5 rounded-lg px-2.5 py-2 text-xs font-medium transition sm:min-h-0 sm:justify-start sm:gap-2 sm:px-3.5 ${
                idx === TABS.length - 1 && TABS.length % 2 === 1 ? 'col-span-2 sm:col-span-1' : ''
              } ${
                tab === id
                  ? 'bg-cyan-500/15 text-cyan-300 ring-1 ring-cyan-500/40'
                  : 'bg-slate-900/40 text-slate-400 hover:bg-slate-900 hover:text-slate-200 sm:bg-transparent'
              }`}
            >
              <Icon className="h-4 w-4 shrink-0" />
              <span className="truncate sm:hidden">{shortLabel}</span>
              <span className="hidden sm:inline">{label}</span>
              {id === 'permissions' && pendingApprovals > 0 && (
                <span className="rounded-full bg-amber-500 px-1.5 py-0.5 text-[10px] font-bold text-slate-950">
                  {pendingApprovals}
                </span>
              )}
            </button>
          ))}
          <button
            type="button"
            onClick={() => setShowGuide(true)}
            className="col-span-2 flex min-h-[38px] items-center justify-center gap-1.5 rounded-lg border border-cyan-500/30 bg-cyan-500/10 px-3 py-2 text-xs font-medium text-cyan-300 transition hover:bg-cyan-500/20 sm:col-span-1 sm:ml-auto sm:min-h-0"
          >
            <HelpCircle className="h-4 w-4 shrink-0" />
            <span>Guide &amp; Docs</span>
          </button>
        </nav>

        {tab === 'routing' && <RoutingMatrix onToast={showToast} />}
        {tab === 'permissions' && (
          <PermissionsBoard onToast={showToast} onPendingCountChange={setPendingApprovals} />
        )}
        {tab === 'organs' && <OrgansHub onToast={showToast} />}
        {tab === 'builds' && <BuildCenter onToast={showToast} />}
        {tab === 'kb' && <KnowledgeBase onToast={showToast} />}
        {tab === 'settings' && <SettingsHardware onToast={showToast} />}
      </main>

      {showGuide && <DashboardGuideModal onClose={() => setShowGuide(false)} />}

      {toast && (
        <div className="fixed inset-x-3 bottom-3 z-50 break-words rounded-lg border border-cyan-500/40 bg-slate-900/95 px-4 py-2.5 text-xs text-cyan-200 shadow-lg backdrop-blur sm:inset-x-auto sm:right-5 sm:bottom-5 sm:max-w-md">
          {toast}
        </div>
      )}
    </div>
  )
}
