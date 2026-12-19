import { CheckCircle2, Compass, FolderGit2, Pause, Play, Rocket, Sparkles } from 'lucide-react'
import { useEffect, useState } from 'react'
import { cortexApi } from '../api/client'
import type { ProjectBuildState, ProjectListItem } from '../types/cortex'

interface Props {
  onToast: (msg: string) => void
}

export function BuildCenter({ onToast }: Props) {
  const [projects, setProjects] = useState<ProjectListItem[]>([])
  const [selected, setSelected] = useState<ProjectBuildState | null>(null)
  const [newName, setNewName] = useState('')
  const [newGoal, setNewGoal] = useState('')
  const [redirectText, setRedirectText] = useState('')

  const loadProjects = async () => {
    try {
      const res = await cortexApi.listProjects()
      setProjects(res.projects)
    } catch (e) {
      onToast(`Projects load error: ${(e as Error).message}`)
    }
  }

  const openProject = async (name: string) => {
    try {
      const st = await cortexApi.getProjectState(name)
      setSelected(st)
    } catch (e) {
      onToast(`Error: ${(e as Error).message}`)
    }
  }

  useEffect(() => {
    void loadProjects()
  }, [])

  const createPlan = async () => {
    if (!newName.trim() || !newGoal.trim()) return
    try {
      const st = await cortexApi.generatePlan(newName.trim(), newGoal.trim())
      setSelected(st)
      setNewName('')
      setNewGoal('')
      void loadProjects()
      onToast(`Action Plan generated for ${st.project_name}`)
    } catch (e) {
      onToast(`Plan error: ${(e as Error).message}`)
    }
  }

  const updateOption = async (optId: string, val: string) => {
    if (!selected) return
    try {
      const st = await cortexApi.modifyPlan(selected.project_name, { options: { [optId]: val } })
      setSelected(st)
    } catch (e) {
      onToast(`Error: ${(e as Error).message}`)
    }
  }

  return (
    <div className="grid gap-6 lg:grid-cols-3">
      <div className="space-y-4">
        <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
          <h2 className="mb-3 flex items-center gap-2 text-sm font-semibold text-white">
            <Sparkles className="h-4 w-4 text-cyan-400" /> New or Existing Project Plan
          </h2>
          <div className="space-y-2.5">
            <input
              value={newName}
              onChange={(e) => setNewName(e.target.value)}
              placeholder="project-slug (reuses existing if present)"
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white placeholder:text-slate-500"
            />
            <textarea
              value={newGoal}
              onChange={(e) => setNewGoal(e.target.value)}
              rows={3}
              placeholder="Describe what to build or extend..."
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white placeholder:text-slate-500"
            />
            <button
              onClick={() => void createPlan()}
              className="w-full rounded-lg bg-cyan-600 py-2 text-xs font-medium text-white hover:bg-cyan-500"
            >
              Generate Editable Action Plan
            </button>
          </div>
        </section>

        <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
          <h2 className="mb-3 flex items-center gap-2 text-sm font-semibold text-white">
            <FolderGit2 className="h-4 w-4 text-emerald-400" /> Managed Projects ({projects.length})
          </h2>
          <div className="space-y-2">
            {projects.length === 0 && <p className="text-xs text-slate-500">No projects yet.</p>}
            {projects.map((p) => (
              <button
                key={p.name}
                onClick={() => void openProject(p.name)}
                className={`w-full rounded-lg border p-2.5 text-left transition ${
                  selected?.project_name === p.name
                    ? 'border-cyan-500/60 bg-cyan-500/10'
                    : 'border-slate-800 bg-slate-950/60 hover:border-slate-700'
                }`}
              >
                <div className="flex items-center justify-between">
                  <span className="font-mono text-xs font-semibold text-white">{p.name}</span>
                  <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-slate-300">{p.lifecycle}</span>
                </div>
                <div className="mt-1 text-[11px] text-slate-400">
                  Steps: {p.steps_completed}/{p.steps_total}
                </div>
              </button>
            ))}
          </div>
        </section>
      </div>

      <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-5 lg:col-span-2">
        {!selected ? (
          <div className="flex h-64 items-center justify-center text-sm text-slate-500">
            Select a project or generate an Action Plan to inspect checkpoints, options & component audits.
          </div>
        ) : (
          <div className="space-y-5">
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div>
                <h2 className="font-mono text-lg font-semibold text-white">{selected.project_name}</h2>
                <p className="text-xs text-slate-400">{selected.goal}</p>
              </div>
              <div className="flex flex-wrap gap-2">
                {selected.lifecycle === 'awaiting_plan_approval' && (
                  <>
                    <button
                      onClick={async () => {
                        setSelected(await cortexApi.approvePlan(selected.project_name, false))
                        void loadProjects()
                      }}
                      className="flex items-center gap-1 rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-emerald-500"
                    >
                      <Play className="h-3.5 w-3.5" /> Run Phase 1 Checkpoint
                    </button>
                    <button
                      onClick={async () => {
                        setSelected(await cortexApi.approvePlan(selected.project_name, true))
                        void loadProjects()
                      }}
                      className="rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs text-slate-200 hover:bg-slate-800"
                    >
                      Run All Phases
                    </button>
                  </>
                )}
                {(selected.lifecycle === 'checkpoint_paused' || selected.lifecycle === 'paused') && (
                  <button
                    onClick={async () => {
                      setSelected(await cortexApi.resumeBuild(selected.project_name, false))
                      void loadProjects()
                    }}
                    className="flex items-center gap-1 rounded-lg bg-cyan-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-cyan-500"
                  >
                    <Play className="h-3.5 w-3.5" /> Resume Next Phase
                  </button>
                )}
                <button
                  onClick={async () => {
                    setSelected(await cortexApi.pauseBuild(selected.project_name))
                    void loadProjects()
                  }}
                  className="flex items-center gap-1 rounded-lg border border-amber-700/60 bg-amber-950/40 px-3 py-1.5 text-xs text-amber-300 hover:bg-amber-900/40"
                >
                  <Pause className="h-3.5 w-3.5" /> Pause
                </button>
                <button
                  onClick={async () => {
                    const res = await cortexApi.promoteProject(selected.project_name)
                    onToast(`Promoted to ${res.exported_path}`)
                    void openProject(selected.project_name)
                  }}
                  className="flex items-center gap-1 rounded-lg border border-violet-700/60 bg-violet-950/40 px-3 py-1.5 text-xs text-violet-300 hover:bg-violet-900/40"
                >
                  <Rocket className="h-3.5 w-3.5" /> Promote to PC
                </button>
              </div>
            </div>

            {selected.options.length > 0 && (
              <div className="grid gap-2.5 sm:grid-cols-2">
                {selected.options.map((opt) => (
                  <div key={opt.id} className="rounded-lg border border-slate-800 bg-slate-950/70 p-3">
                    <div className="text-xs font-medium text-slate-200">{opt.label}</div>
                    <select
                      value={opt.selected}
                      onChange={(e) => void updateOption(opt.id, e.target.value)}
                      className="mt-1.5 w-full rounded border border-slate-700 bg-slate-900 px-2 py-1 text-xs text-cyan-300"
                    >
                      {opt.choices.map((c) => (
                        <option key={c} value={c}>
                          {c}
                        </option>
                      ))}
                    </select>
                  </div>
                ))}
              </div>
            )}

            <div>
              <h3 className="mb-2 text-xs font-semibold uppercase tracking-wider text-slate-400">Action Plan Steps</h3>
              <div className="space-y-2">
                {selected.steps.map((s) => (
                  <div key={s.id} className="rounded-lg border border-slate-800 bg-slate-950/60 p-3">
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-xs font-semibold text-white">
                        Phase {s.phase}: {s.title}
                      </span>
                      <span className="rounded bg-slate-800 px-2 py-0.5 font-mono text-[10px] text-cyan-300">
                        {s.status}
                      </span>
                    </div>
                    <p className="mt-1 text-[11px] text-slate-400">{s.description}</p>
                  </div>
                ))}
              </div>
            </div>

            <div className="flex gap-2">
              <input
                value={redirectText}
                onChange={(e) => setRedirectText(e.target.value)}
                placeholder="Steer / redirect build direction at any moment..."
                className="flex-1 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white"
              />
              <button
                onClick={async () => {
                  if (!redirectText.trim()) return
                  setSelected(await cortexApi.redirectBuild(selected.project_name, redirectText.trim()))
                  setRedirectText('')
                  onToast('Redirect instruction applied')
                }}
                className="flex items-center gap-1 rounded-lg bg-slate-800 px-3 py-2 text-xs font-medium text-cyan-300 hover:bg-slate-700"
              >
                <Compass className="h-3.5 w-3.5" /> Redirect
              </button>
            </div>

            {Object.keys(selected.components).length > 0 && (
              <div>
                <h3 className="mb-2 flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-slate-400">
                  <CheckCircle2 className="h-3.5 w-3.5 text-emerald-400" /> Component Audit Status
                </h3>
                <div className="grid gap-2 sm:grid-cols-2">
                  {Object.values(selected.components).map((c) => (
                    <div key={c.path} className="rounded-lg border border-slate-800 bg-slate-950/60 p-2.5">
                      <div className="flex items-center justify-between gap-2">
                        <span className="truncate font-mono text-[11px] text-slate-200">{c.path}</span>
                        <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-emerald-300">
                          {c.status}
                        </span>
                      </div>
                      {c.reasons.length > 0 && (
                        <p className="mt-1 text-[11px] text-slate-400">{c.reasons.join('; ')}</p>
                      )}
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>
        )}
      </section>
    </div>
  )
}
