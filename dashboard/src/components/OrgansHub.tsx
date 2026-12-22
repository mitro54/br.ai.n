import { Clock, Plug, RefreshCw, Sparkles } from 'lucide-react'
import { useState } from 'react'
import { ConnectorsPanel } from './ConnectorsPanel'
import { HeartPanel } from './HeartPanel'
import { SkillsReflectionPanel } from './SkillsReflectionPanel'

interface Props {
  onToast: (msg: string) => void
}

type SubTab = 'heart' | 'skills' | 'connectors'

export function OrgansHub({ onToast }: Props) {
  const [subTab, setSubTab] = useState<SubTab>('heart')
  const [refreshSignal, setRefreshSignal] = useState(0)

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-800 bg-slate-900/60 p-2.5">
        <div className="flex flex-wrap gap-1.5">
          {[
            { id: 'heart' as const, label: 'Schedules & Watchers (he.ar.t)', icon: Clock },
            { id: 'skills' as const, label: 'Skills & Reflection', icon: Sparkles },
            { id: 'connectors' as const, label: 'MCP Connectors', icon: Plug },
          ].map(({ id, label, icon: Icon }) => (
            <button
              key={id}
              onClick={() => setSubTab(id)}
              className={`flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium transition ${
                subTab === id
                  ? 'bg-cyan-500/20 text-cyan-300 ring-1 ring-cyan-500/40'
                  : 'text-slate-400 hover:bg-slate-800 hover:text-slate-200'
              }`}
            >
              <Icon className="h-3.5 w-3.5 shrink-0" />
              <span>{label}</span>
            </button>
          ))}
        </div>
        <button
          onClick={() => setRefreshSignal((n) => n + 1)}
          className="flex items-center gap-1 rounded-lg bg-slate-800 px-2.5 py-1.5 text-xs text-slate-300 hover:bg-slate-700"
        >
          <RefreshCw className="h-3.5 w-3.5" /> Refresh
        </button>
      </div>

      {subTab === 'heart' && <HeartPanel onToast={onToast} refreshSignal={refreshSignal} />}
      {subTab === 'skills' && <SkillsReflectionPanel onToast={onToast} refreshSignal={refreshSignal} />}
      {subTab === 'connectors' && <ConnectorsPanel onToast={onToast} refreshSignal={refreshSignal} />}
    </div>
  )
}
