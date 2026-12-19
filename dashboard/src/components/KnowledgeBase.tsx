import { BookOpen, GitMerge, Globe, Plus, Search } from 'lucide-react'
import { useEffect, useState } from 'react'
import { cortexApi } from '../api/client'
import type { KBEntry } from '../types/cortex'

interface Props {
  onToast: (msg: string) => void
}

export function KnowledgeBase({ onToast }: Props) {
  const [entries, setEntries] = useState<KBEntry[]>([])
  const [namespaces, setNamespaces] = useState<string[]>([])
  const [query, setQuery] = useState('')
  const [title, setTitle] = useState('')
  const [kind, setKind] = useState<KBEntry['kind']>('skill')
  const [namespace, setNamespace] = useState('core')
  const [content, setContent] = useState('')
  const [ingestUrl, setIngestUrl] = useState('')
  const [mergeSrc, setMergeSrc] = useState('')
  const [mergeDst, setMergeDst] = useState('core')

  const load = async (q = query) => {
    try {
      const res = await cortexApi.listKB(q)
      setEntries(res.entries)
      setNamespaces(res.namespaces)
    } catch (e) {
      onToast(`KB error: ${(e as Error).message}`)
    }
  }

  useEffect(() => {
    void load('')
  }, [])

  return (
    <div className="grid gap-6 lg:grid-cols-3">
      <div className="space-y-4">
        <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
          <h2 className="mb-3 flex items-center gap-2 text-sm font-semibold text-white">
            <Plus className="h-4 w-4 text-cyan-400" /> Save Skill / Tool / Subagent / Doc
          </h2>
          <div className="space-y-2">
            <div className="grid grid-cols-2 gap-2">
              <select
                value={kind}
                onChange={(e) => setKind(e.target.value as KBEntry['kind'])}
                className="rounded-lg border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs text-white"
              >
                <option value="skill">skill</option>
                <option value="tool">tool</option>
                <option value="subagent">subagent</option>
                <option value="prompt">prompt</option>
                <option value="doc">doc</option>
              </select>
              <input
                value={namespace}
                onChange={(e) => setNamespace(e.target.value)}
                placeholder="namespace"
                className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-white"
              />
            </div>
            <input
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="Title"
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-white"
            />
            <textarea
              value={content}
              onChange={(e) => setContent(e.target.value)}
              rows={3}
              placeholder="Skill instructions, Python tool code, or reference text..."
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-white"
            />
            <button
              onClick={async () => {
                if (!title.trim() || !content.trim()) return
                try {
                  await cortexApi.putKBEntry({ title, content, kind, namespace })
                  setTitle('')
                  setContent('')
                  void load()
                  onToast('Saved to unified KB')
                } catch (e) {
                  onToast(`Error: ${(e as Error).message}`)
                }
              }}
              className="w-full rounded-lg bg-cyan-600 py-1.5 text-xs font-medium text-white hover:bg-cyan-500"
            >
              Save to KB
            </button>
          </div>
        </section>

        <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
          <h2 className="mb-2 flex items-center gap-2 text-sm font-semibold text-white">
            <Globe className="h-4 w-4 text-emerald-400" /> Ingest Web Page (SSRF-Safe)
          </h2>
          <div className="flex gap-2">
            <input
              value={ingestUrl}
              onChange={(e) => setIngestUrl(e.target.value)}
              placeholder="https://docs.example.com/..."
              className="flex-1 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-white"
            />
            <button
              onClick={async () => {
                if (!ingestUrl.trim()) return
                try {
                  await cortexApi.ingestKBUrl(ingestUrl.trim())
                  setIngestUrl('')
                  void load()
                  onToast('Web page ingested into KB')
                } catch (e) {
                  onToast(`Ingest failed: ${(e as Error).message}`)
                }
              }}
              className="rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-emerald-500"
            >
              Ingest
            </button>
          </div>
        </section>

        <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
          <h2 className="mb-2 flex items-center gap-2 text-sm font-semibold text-white">
            <GitMerge className="h-4 w-4 text-violet-400" /> Selective KB Merge
          </h2>
          <div className="grid grid-cols-2 gap-2">
            <input
              value={mergeSrc}
              onChange={(e) => setMergeSrc(e.target.value)}
              placeholder="source ns"
              className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-white"
            />
            <input
              value={mergeDst}
              onChange={(e) => setMergeDst(e.target.value)}
              placeholder="target ns"
              className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-white"
            />
          </div>
          <div className="mt-2 flex gap-2">
            <button
              onClick={async () => {
                if (!mergeSrc.trim() || !mergeDst.trim()) return
                try {
                  const r = await cortexApi.mergeKB(mergeSrc.trim(), mergeDst.trim(), true)
                  onToast(`Dry-run: +${r.added.length} added, ${r.skipped.length} skipped`)
                } catch (e) {
                  onToast(`Merge error: ${(e as Error).message}`)
                }
              }}
              className="flex-1 rounded-lg border border-slate-700 bg-slate-950 py-1.5 text-xs text-slate-200 hover:bg-slate-800"
            >
              Preview
            </button>
            <button
              onClick={async () => {
                if (!mergeSrc.trim() || !mergeDst.trim()) return
                try {
                  const r = await cortexApi.mergeKB(mergeSrc.trim(), mergeDst.trim(), false)
                  void load()
                  onToast(`Merged: +${r.added.length} added`)
                } catch (e) {
                  onToast(`Merge error: ${(e as Error).message}`)
                }
              }}
              className="flex-1 rounded-lg bg-violet-600 py-1.5 text-xs font-medium text-white hover:bg-violet-500"
            >
              Merge
            </button>
          </div>
        </section>
      </div>

      <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-5 lg:col-span-2">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
          <h2 className="flex items-center gap-2 text-base font-semibold text-white">
            <BookOpen className="h-4 w-4 text-cyan-400" /> Unified Knowledge Base
            <span className="text-xs font-normal text-slate-400">({namespaces.join(', ') || 'empty'})</span>
          </h2>
          <div className="flex gap-2">
            <input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') void load(query)
              }}
              placeholder="FTS5 full-text search..."
              className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-white"
            />
            <button
              onClick={() => void load(query)}
              className="flex items-center gap-1 rounded-lg bg-slate-800 px-3 py-1.5 text-xs text-cyan-300 hover:bg-slate-700"
            >
              <Search className="h-3.5 w-3.5" /> Search
            </button>
          </div>
        </div>

        <div className="space-y-2.5">
          {entries.length === 0 && <p className="text-xs text-slate-500">No entries match your query yet.</p>}
          {entries.map((e) => (
            <div key={`${e.namespace}/${e.kind}/${e.id}`} className="rounded-lg border border-slate-800 bg-slate-950/60 p-3">
              <div className="flex items-center justify-between gap-2">
                <span className="text-sm font-medium text-white">{e.title}</span>
                <span className="rounded bg-slate-800 px-2 py-0.5 font-mono text-[10px] text-cyan-300">
                  {e.namespace}/{e.kind}
                </span>
              </div>
              <p className="mt-1 text-xs text-slate-400">{e.summary}</p>
            </div>
          ))}
        </div>
      </section>
    </div>
  )
}
