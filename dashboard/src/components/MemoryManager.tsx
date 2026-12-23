import { Brain, Copy, Plus, Search, Send, Trash2, X } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'
import { cortexApi } from '../api/client'
import type { MemoryCategory, MemoryItem } from '../types/cortex'

interface Props {
  onToast: (msg: string) => void
}

const CATEGORIES: MemoryCategory[] = ['fact', 'preference', 'decision', 'project_note', 'episode']

export function MemoryManager({ onToast }: Props) {
  const [memories, setMemories] = useState<MemoryItem[]>([])
  const [query, setQuery] = useState('')
  const [filterCat, setFilterCat] = useState('')
  const [includeUntrusted, setIncludeUntrusted] = useState(false)
  const [selectedMemory, setSelectedMemory] = useState<MemoryItem | null>(null)

  // Add new memory form
  const [newContent, setNewContent] = useState('')
  const [newCategory, setNewCategory] = useState<MemoryCategory>('fact')
  const [newTags, setNewTags] = useState('')

  const load = useCallback(
    async (q = query, cat = filterCat, untrusted = includeUntrusted) => {
      try {
        const res = await cortexApi.listMemory(q, cat, untrusted)
        setMemories(res.memories ?? [])
      } catch (e) {
        onToast(`Memory error: ${(e as Error).message}`)
      }
    },
    [query, filterCat, includeUntrusted, onToast],
  )

  useEffect(() => {
    void load('', '', false)
  }, [])

  const handleRemember = async () => {
    if (!newContent.trim()) return
    const tags = newTags
      .split(',')
      .map((t) => t.trim())
      .filter(Boolean)
    try {
      await cortexApi.rememberMemory({ content: newContent.trim(), category: newCategory, tags })
      setNewContent('')
      setNewTags('')
      onToast('Saved personal memory (secrets auto-redacted)')
      void load()
    } catch (e) {
      onToast(`Remember failed: ${(e as Error).message}`)
    }
  }

  return (
    <div className="grid gap-4 sm:gap-6 lg:grid-cols-3">
      <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-3.5 sm:p-4">
        <h2 className="mb-2 flex items-center gap-2 text-sm font-semibold text-white">
          <Plus className="h-4 w-4 shrink-0 text-purple-400" /> Save Personal / Episodic Memory
        </h2>
        <p className="mb-3 text-[11px] text-slate-400">
          Facts &amp; preferences stay permanently; episodes expire automatically after 30 days. Secrets are scrubbed automatically.
        </p>
        <div className="space-y-2">
          <select
            value={newCategory}
            onChange={(e) => setNewCategory(e.target.value as MemoryCategory)}
            className="w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-white"
          >
            {CATEGORIES.map((c) => (
              <option key={c} value={c}>
                {c}
              </option>
            ))}
          </select>
          <textarea
            value={newContent}
            onChange={(e) => setNewContent(e.target.value)}
            rows={3}
            placeholder="e.g. Prefer plain English answers even when I speak Finnish."
            className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-white"
          />
          <input
            value={newTags}
            onChange={(e) => setNewTags(e.target.value)}
            placeholder="tags (comma-separated, optional)"
            className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-white"
          />
          <button
            onClick={() => void handleRemember()}
            className="w-full rounded-lg bg-purple-600 py-1.5 text-xs font-medium text-white hover:bg-purple-500"
          >
            Remember
          </button>
        </div>
      </section>

      <section className="min-w-0 rounded-xl border border-slate-800 bg-slate-900/60 p-3.5 sm:p-5 lg:col-span-2">
        <div className="mb-4 flex flex-col gap-3 sm:flex-row sm:flex-wrap sm:items-center sm:justify-between">
          <h2 className="flex items-center gap-2 text-sm font-semibold text-white sm:text-base">
            <Brain className="h-4 w-4 shrink-0 text-purple-400" /> Stored Memories
            <span className="text-xs font-normal text-slate-400">({memories.length})</span>
          </h2>
          <div className="flex flex-wrap items-center gap-2">
            <select
              value={filterCat}
              onChange={(e) => {
                const next = e.target.value
                setFilterCat(next)
                void load(query, next, includeUntrusted)
              }}
              className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-200"
            >
              <option value="">All categories</option>
              {CATEGORIES.map((c) => (
                <option key={c} value={c}>
                  {c}
                </option>
              ))}
            </select>
            <label className="flex items-center gap-1.5 text-xs text-slate-400">
              <input
                type="checkbox"
                checked={includeUntrusted}
                onChange={(e) => {
                  const next = e.target.checked
                  setIncludeUntrusted(next)
                  void load(query, filterCat, next)
                }}
                className="rounded border-slate-700 bg-slate-950"
              />
              Untrusted
            </label>
            <div className="flex gap-1.5">
              <input
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') void load(query, filterCat, includeUntrusted)
                }}
                placeholder="Semantic / keyword recall..."
                className="min-w-0 flex-1 rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-white"
              />
              <button
                onClick={() => void load(query, filterCat, includeUntrusted)}
                className="flex items-center gap-1 rounded-lg bg-slate-800 px-3 py-1.5 text-xs text-purple-300 hover:bg-slate-700"
              >
                <Search className="h-3.5 w-3.5" /> Recall
              </button>
            </div>
          </div>
        </div>

        <div className="space-y-2.5">
          {memories.length === 0 && <p className="text-xs text-slate-500">No memories stored yet.</p>}
          {memories.map((m) => (
            <div
              key={m.id}
              onClick={() => setSelectedMemory(m)}
              className="flex cursor-pointer flex-col gap-2 rounded-lg border border-slate-800 bg-slate-950/60 p-3 transition hover:border-purple-500/50 hover:bg-slate-900/80 sm:flex-row sm:items-start sm:justify-between"
            >
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-1.5 overflow-hidden">
                  <span className="shrink-0 rounded bg-purple-500/15 px-1.5 py-0.5 font-mono text-[10px] text-purple-300">
                    {m.category}
                  </span>
                  <span className="shrink-0 rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-slate-400">
                    {m.provenance}
                  </span>
                  {m.tags.map((t) => (
                    <span key={t} className="truncate rounded bg-slate-800/80 px-1.5 py-0.5 text-[10px] text-cyan-300">
                      #{t}
                    </span>
                  ))}
                </div>
                <p className="mt-1.5 line-clamp-2 break-words text-xs text-slate-200">{m.content}</p>
              </div>
              <button
                onClick={async (ev) => {
                  ev.stopPropagation()
                  try {
                    await cortexApi.forgetMemory(m.id)
                    onToast('Memory forgotten')
                    void load()
                  } catch (e) {
                    onToast(`Delete error: ${(e as Error).message}`)
                  }
                }}
                title="Forget memory"
                className="flex shrink-0 items-center gap-1 self-start rounded bg-rose-950/60 px-2 py-1 text-[11px] text-rose-300 hover:bg-rose-900/60"
              >
                <Trash2 className="h-3 w-3" /> Forget
              </button>
            </div>
          ))}
        </div>
      </section>

      {selectedMemory && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/80 p-3 backdrop-blur-sm sm:p-6"
          onClick={() => setSelectedMemory(null)}
        >
          <div
            className="flex max-h-[82vh] w-full max-w-xl flex-col overflow-hidden rounded-2xl border border-slate-700 bg-slate-900 shadow-2xl"
            onClick={(ev) => ev.stopPropagation()}
          >
            <div className="flex items-center justify-between gap-3 border-b border-slate-800 px-5 py-3.5">
              <div className="flex flex-wrap items-center gap-2">
                <span className="rounded bg-purple-500/20 px-2 py-0.5 font-mono text-[11px] text-purple-300">
                  {selectedMemory.category}
                </span>
                <span className="rounded bg-slate-800 px-2 py-0.5 font-mono text-[11px] text-slate-300">
                  {selectedMemory.provenance}
                </span>
                <span className="font-mono text-[10px] text-slate-500">id: {selectedMemory.id}</span>
              </div>
              <button
                type="button"
                onClick={() => setSelectedMemory(null)}
                className="rounded-lg p-1.5 text-slate-400 hover:bg-slate-800 hover:text-white"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4">
              {selectedMemory.tags.length > 0 && (
                <div className="mb-3 flex flex-wrap gap-1.5">
                  {selectedMemory.tags.map((t) => (
                    <span key={t} className="rounded bg-slate-800 px-2 py-0.5 text-[10px] text-cyan-300">
                      #{t}
                    </span>
                  ))}
                </div>
              )}
              <pre className="whitespace-pre-wrap break-words rounded-lg border border-slate-800 bg-slate-950 p-3.5 font-sans text-xs leading-relaxed text-slate-100">
                {selectedMemory.content}
              </pre>
            </div>
            <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-800 bg-slate-950/60 px-5 py-3">
              <div className="flex gap-2">
                <button
                  type="button"
                  onClick={() => {
                    void navigator.clipboard?.writeText(selectedMemory.content)
                    onToast('Copied memory to clipboard')
                  }}
                  className="flex items-center gap-1.5 rounded-lg bg-slate-800 px-3 py-1.5 text-xs text-slate-200 hover:bg-slate-700"
                >
                  <Copy className="h-3.5 w-3.5" /> Copy
                </button>
                <button
                  type="button"
                  onClick={async () => {
                    try {
                      await cortexApi.postBlackboard({
                        author_organ: 'owner',
                        kind: 'observation',
                        topic: selectedMemory.category,
                        content: selectedMemory.content.slice(0, 400),
                      })
                      onToast('Posted memory to Shared Blackboard')
                    } catch (err) {
                      onToast(`Blackboard error: ${(err as Error).message}`)
                    }
                  }}
                  className="flex items-center gap-1.5 rounded-lg bg-cyan-900/50 px-3 py-1.5 text-xs text-cyan-200 hover:bg-cyan-800/60"
                >
                  <Send className="h-3.5 w-3.5" /> Send to Blackboard
                </button>
              </div>
              <button
                type="button"
                onClick={async () => {
                  try {
                    await cortexApi.forgetMemory(selectedMemory.id)
                    setSelectedMemory(null)
                    onToast('Memory forgotten')
                    void load()
                  } catch (err) {
                    onToast(`Delete error: ${(err as Error).message}`)
                  }
                }}
                className="flex items-center gap-1.5 rounded-lg bg-rose-900/60 px-3 py-1.5 text-xs font-medium text-rose-200 hover:bg-rose-800"
              >
                <Trash2 className="h-3.5 w-3.5" /> Forget
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
