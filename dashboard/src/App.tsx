import { BookOpen, Cpu, Hammer, Sliders } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'
import { cortexApi } from './api/client'
import { BuildCenter } from './components/BuildCenter'
import { KnowledgeBase } from './components/KnowledgeBase'
import { RoutingMatrix } from './components/RoutingMatrix'
import { SettingsHardware } from './components/SettingsHardware'
import { StatusBar } from './components/StatusBar'
import type { NodeStatusResponse } from './types/cortex'

type TabId = 'routing' | 'builds' | 'kb' | 'settings'

const TABS: Array<{ id: TabId; label: string; icon: typeof Cpu }> = [
  { id: 'routing', label: 'Routing & Paid Models', icon: Cpu },
  { id: 'builds', label: 'Builds & Checkpoints', icon: Hammer },
  { id: 'kb', label: 'Knowledge Base', icon: BookOpen },
  { id: 'settings', label: 'Settings & Hardware', icon: Sliders },
]

export default function App() {
  const [tab, setTab] = useState<TabId>('routing')
  const [status, setStatus] = useState<NodeStatusResponse | null>(null)
  const [toast, setToast] = useState<string | null>(null)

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
  }, [])

  useEffect(() => {
    void refreshStatus()
    const timer = window.setInterval(() => void refreshStatus(), 5000)
    return () => window.clearInterval(timer)
  }, [refreshStatus])

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100">
      <StatusBar status={status} onRefresh={() => void refreshStatus()} onToast={showToast} />

      <main className="mx-auto max-w-7xl px-5 py-6">
        <nav className="mb-6 flex flex-wrap gap-2 border-b border-slate-800/80 pb-3">
          {TABS.map(({ id, label, icon: Icon }) => (
            <button
              key={id}
              onClick={() => setTab(id)}
              className={`flex items-center gap-2 rounded-lg px-3.5 py-2 text-xs font-medium transition ${
                tab === id
                  ? 'bg-cyan-500/15 text-cyan-300 ring-1 ring-cyan-500/40'
                  : 'text-slate-400 hover:bg-slate-900 hover:text-slate-200'
              }`}
            >
              <Icon className="h-4 w-4" />
              {label}
            </button>
          ))}
        </nav>

        {tab === 'routing' && <RoutingMatrix onToast={showToast} />}
        {tab === 'builds' && <BuildCenter onToast={showToast} />}
        {tab === 'kb' && <KnowledgeBase onToast={showToast} />}
        {tab === 'settings' && <SettingsHardware onToast={showToast} />}
      </main>

      {toast && (
        <div className="fixed right-5 bottom-5 z-50 rounded-lg border border-cyan-500/40 bg-slate-900/95 px-4 py-2.5 text-xs text-cyan-200 shadow-lg backdrop-blur">
          {toast}
        </div>
      )}
    </div>
  )
}
