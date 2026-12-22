import { BookOpen, Brain, FolderInput, GitMerge, Globe, Plus, Search } from 'lucide-react'
import { useEffect, useState } from 'react'
import { cortexApi } from '../api/client'
import type { KBEntry, KBMergeResult } from '../types/cortex'
import { MemoryManager } from './MemoryManager'

interface Props {
  onToast: (msg: string) => void
}

const ALL_KINDS: Array<KBEntry['kind']> = ['skill', 'tool', 'subagent', 'prompt', 'doc']

export function KnowledgeBase({ onToast }: Props) {
  const [view, setView] = useState<'kb' | 'memory'>('kb')
  const [entries, setEntries] = useState<KBEntry[]>([])
  const [namespaces, setNamespaces] = useState<string[]>([])
  const [query, setQuery] = useState('')
  const [filterNs, setFilterNs] = useState('')

  // Create entry form
  const [title, setTitle] = useState('')
  const [kind, setKind] = useState<KBEntry['kind']>('skill')
  const [namespace, setNamespace] = useState('core')
  const [content, setContent] = useState('')

  // Web & Local Path ingest
  const [ingestUrl, setIngestUrl] = useState('')
  const [ingestUrlNs, setIngestUrlNs] = useState('web')
  const [localPath, setLocalPath] = useState('')
  const [localPathNs, setLocalPathNs] = useState('core')
  const [localPathKind, setLocalPathKind] = useState<KBEntry['kind']>('doc')
  const [localIsDir, setLocalIsDir] = useState(true)

  // Upgraded Selective Merge state
  const [mergeSrc, setMergeSrc] = useState('')
  const [mergeDst, setMergeDst] = useState('core')
  const [mergeKinds, setMergeKinds] = useState<string[]>([])
  const [mergeConflict, setMergeConflict] = useState<'skip' | 'overwrite' | 'rename'>('skip')
  const [mergeEntryIds, setMergeEntryIds] = useState<string[]>([])
  const [sourceEntries, setSourceEntries] = useState<KBEntry[]>([])
  const [mergePreview, setMergePreview] = useState<KBMergeResult | null>(null)

  const load = async (q = query, ns = filterNs) => {
    try {
      const res = await cortexApi.listKB(q, ns)
      setEntries(res.entries)
      setNamespaces(res.namespaces)
    } catch (e) {
      onToast(`KB error: ${(e as Error).message}`)
    }
  }

  useEffect(() => {
    void load('', '')
  }, [])

  // Load entries belonging to selected merge source namespace so user can cherry-pick items
  useEffect(() => {
    setMergePreview(null)
    setMergeEntryIds([])
    if (!mergeSrc.trim()) {
      setSourceEntries([])
      return
    }
    void cortexApi
      .listKB('', mergeSrc.trim())
      .then((res) => setSourceEntries(res.entries))
      .catch(() => setSourceEntries([]))
  }, [mergeSrc])

  const toggleMergeKind = (k: string) => {
    setMergePreview(null)
    setMergeKinds((prev) => (prev.includes(k) ? prev.filter((x) => x !== k) : [...prev, k]))
  }

  const toggleMergeEntryId = (id: string) => {
    setMergePreview(null)
    setMergeEntryIds((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]))
  }

  const runMerge = async (dryRun: boolean) => {
    if (!mergeSrc.trim() || !mergeDst.trim()) {
      onToast('Choose both a source and target namespace')
      return
    }
    try {
      const res = await cortexApi.mergeKB({
        source_namespace: mergeSrc.trim(),
        target_namespace: mergeDst.trim(),
        kinds: mergeKinds.length > 0 ? mergeKinds : undefined,
        entry_ids: mergeEntryIds.length > 0 ? mergeEntryIds : undefined,
        conflict_policy: mergeConflict,
        dry_run: dryRun,
      })
      setMergePreview(res)
      if (!dryRun) {
        void load()
        onToast(
          `Merged ${mergeSrc} -> ${mergeDst}: +${res.added.length} added, ${res.overwritten.length} overwritten, ${res.renamed.length} renamed`,
        )
      } else {
        onToast(`Preview ready: ${res.matched} matched (+${res.added.length} new)`)
      }
    } catch (e) {
      onToast(`Merge error: ${(e as Error).message}`)
    }
  }

  const filteredSourceEntries =
    mergeKinds.length > 0 ? sourceEntries.filter((e) => mergeKinds.includes(e.kind)) : sourceEntries

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap gap-1.5 rounded-xl border border-slate-800 bg-slate-900/60 p-2">
        <button
          onClick={() => setView('kb')}
          className={`flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium transition ${
            view === 'kb'
              ? 'bg-cyan-500/20 text-cyan-300 ring-1 ring-cyan-500/40'
              : 'text-slate-400 hover:bg-slate-800 hover:text-slate-200'
          }`}
        >
          <BookOpen className="h-3.5 w-3.5" /> Unified Knowledge Base
        </button>
        <button
          onClick={() => setView('memory')}
          className={`flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium transition ${
            view === 'memory'
              ? 'bg-purple-500/20 text-purple-300 ring-1 ring-purple-500/40'
              : 'text-slate-400 hover:bg-slate-800 hover:text-slate-200'
          }`}
        >
          <Brain className="h-3.5 w-3.5" /> Personal &amp; Episodic Memory
        </button>
      </div>

      {view === 'memory' ? (
        <MemoryManager onToast={onToast} />
      ) : (
        <div className="grid gap-4 sm:gap-6 lg:grid-cols-3">
      <div className="min-w-0 space-y-4">
        <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-3.5 sm:p-4">
          <h2 className="mb-3 flex items-center gap-2 text-sm font-semibold text-white">
            <Plus className="h-4 w-4 shrink-0 text-cyan-400" /> Save Skill / Tool / Subagent / Doc
          </h2>
          <div className="space-y-2">
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
              <select
                value={kind}
                onChange={(e) => setKind(e.target.value as KBEntry['kind'])}
                className="w-full min-w-0 rounded-lg border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs text-white"
              >
                {ALL_KINDS.map((k) => (
                  <option key={k} value={k}>
                    {k}
                  </option>
                ))}
              </select>
              <input
                value={namespace}
                onChange={(e) => setNamespace(e.target.value)}
                list="kb-namespaces"
                placeholder="namespace"
                className="w-full min-w-0 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-white"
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

        {/* Local Folder / File Ingest (great for pulled repos or doc folders) */}
        <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-3.5 sm:p-4">
          <h2 className="mb-1 flex items-center gap-2 text-sm font-semibold text-white">
            <FolderInput className="h-4 w-4 shrink-0 text-cyan-400" /> Ingest Local Folder / File
          </h2>
          <p className="mb-2.5 text-[11px] text-slate-400">
            Point to any pulled repo folder or file on Desktop (auto-skips <code>.env</code> &amp; secrets).
          </p>
          <div className="space-y-2">
            <input
              value={localPath}
              onChange={(e) => setLocalPath(e.target.value)}
              placeholder="~/projects/my-repo/docs"
              className="w-full min-w-0 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-white"
            />
            <div className="grid grid-cols-2 gap-1.5 sm:grid-cols-3">
              <input
                value={localPathNs}
                onChange={(e) => setLocalPathNs(e.target.value)}
                list="kb-namespaces"
                placeholder="namespace"
                className="col-span-2 w-full min-w-0 rounded-lg border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs text-white sm:col-span-1 sm:py-1"
              />
              <select
                value={localPathKind}
                onChange={(e) => setLocalPathKind(e.target.value as KBEntry['kind'])}
                className="w-full min-w-0 rounded-lg border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs text-white sm:py-1"
              >
                {ALL_KINDS.map((k) => (
                  <option key={k} value={k}>
                    {k}
                  </option>
                ))}
              </select>
              <select
                value={localIsDir ? 'dir' : 'file'}
                onChange={(e) => setLocalIsDir(e.target.value === 'dir')}
                className="w-full min-w-0 rounded-lg border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs text-white sm:py-1"
              >
                <option value="dir">Folder</option>
                <option value="file">Single File</option>
              </select>
            </div>
            <button
              onClick={async () => {
                if (!localPath.trim()) return
                try {
                  const res = await cortexApi.ingestKBPath(localPath.trim(), localPathNs.trim() || 'core', localPathKind, localIsDir)
                  setLocalPath('')
                  void load()
                  onToast(localIsDir ? `Ingested ${res.count ?? 0} files into '${localPathNs}'` : `Ingested file into '${localPathNs}'`)
                } catch (e) {
                  onToast(`Ingest failed: ${(e as Error).message}`)
                }
              }}
              className="w-full rounded-lg bg-slate-800 py-1.5 text-xs font-medium text-cyan-300 hover:bg-slate-700"
            >
              Ingest Path
            </button>
          </div>
        </section>

        <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-3.5 sm:p-4">
          <h2 className="mb-2 flex items-center gap-2 text-sm font-semibold text-white">
            <Globe className="h-4 w-4 shrink-0 text-emerald-400" /> Ingest Web Page (SSRF-Safe)
          </h2>
          <div className="space-y-2">
            <input
              value={ingestUrl}
              onChange={(e) => setIngestUrl(e.target.value)}
              placeholder="https://docs.example.com/..."
              className="w-full min-w-0 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-white"
            />
            <div className="flex flex-col gap-2 sm:flex-row">
              <input
                value={ingestUrlNs}
                onChange={(e) => setIngestUrlNs(e.target.value)}
                list="kb-namespaces"
                placeholder="namespace (web)"
                className="w-full min-w-0 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-white sm:w-28"
              />
              <button
                onClick={async () => {
                  if (!ingestUrl.trim()) return
                  try {
                    await cortexApi.ingestKBUrl(ingestUrl.trim(), ingestUrlNs.trim() || 'web')
                    setIngestUrl('')
                    void load()
                    onToast(`Web page ingested into '${ingestUrlNs || 'web'}'`)
                  } catch (e) {
                    onToast(`Ingest failed: ${(e as Error).message}`)
                  }
                }}
                className="flex-1 rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-emerald-500"
              >
                Ingest URL
              </button>
            </div>
          </div>
        </section>

        {/* Upgraded Selective KB Merge */}
        <section className="space-y-2.5 rounded-xl border border-slate-800 bg-slate-900/60 p-3.5 sm:p-4">
          <div>
            <h2 className="flex items-center gap-2 text-sm font-semibold text-white">
              <GitMerge className="h-4 w-4 shrink-0 text-violet-400" /> Selective KB Merge
            </h2>
            <p className="text-[11px] text-slate-400">
              Pull selected kinds or individual entries from one namespace into another with a dry-run diff preview.
            </p>
          </div>

          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
            <label className="flex min-w-0 flex-col gap-0.5 text-[10px] text-slate-400">
              <span className="uppercase tracking-wider">From Namespace</span>
              <select
                value={mergeSrc}
                onChange={(e) => setMergeSrc(e.target.value)}
                className="w-full min-w-0 rounded-lg border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs text-white"
              >
                <option value="">Select source...</option>
                {namespaces.map((ns) => (
                  <option key={ns} value={ns}>
                    {ns}
                  </option>
                ))}
              </select>
            </label>
            <label className="flex min-w-0 flex-col gap-0.5 text-[10px] text-slate-400">
              <span className="uppercase tracking-wider">Into Namespace</span>
              <input
                value={mergeDst}
                onChange={(e) => setMergeDst(e.target.value)}
                list="kb-namespaces"
                placeholder="core"
                className="w-full min-w-0 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-white"
              />
            </label>
          </div>

          {/* Kind filter pills */}
          <div>
            <div className="mb-1 text-[10px] uppercase tracking-wider text-slate-400">
              Filter by Kind <span className="normal-case text-slate-500">(empty = all)</span>
            </div>
            <div className="flex flex-wrap gap-1">
              {ALL_KINDS.map((k) => {
                const active = mergeKinds.includes(k)
                return (
                  <button
                    key={k}
                    onClick={() => toggleMergeKind(k)}
                    className={`rounded px-2 py-0.5 font-mono text-[10px] transition ${
                      active
                        ? 'bg-violet-600 text-white'
                        : 'border border-slate-700 bg-slate-950 text-slate-400 hover:text-slate-200'
                    }`}
                  >
                    {k}
                  </button>
                )
              })}
            </div>
          </div>

          {/* Optional cherry-pick entry checkboxes */}
          {filteredSourceEntries.length > 0 && (
            <div>
              <div className="mb-1 text-[10px] uppercase tracking-wider text-slate-400">
                Cherry-Pick Entries{' '}
                <span className="normal-case text-slate-500">
                  ({mergeEntryIds.length > 0 ? `${mergeEntryIds.length} selected` : `all ${filteredSourceEntries.length}`})
                </span>
              </div>
              <div className="max-h-32 space-y-1 overflow-y-auto rounded-lg border border-slate-800 bg-slate-950 p-2">
                {filteredSourceEntries.map((item) => (
                  <label key={`${item.kind}/${item.id}`} className="flex cursor-pointer items-center gap-2 text-[11px] text-slate-300">
                    <input
                      type="checkbox"
                      checked={mergeEntryIds.includes(item.id)}
                      onChange={() => toggleMergeEntryId(item.id)}
                      className="rounded border-slate-700 bg-slate-900"
                    />
                    <span className="rounded bg-slate-800 px-1 font-mono text-[9px] text-cyan-300">{item.kind}</span>
                    <span className="truncate">{item.title}</span>
                  </label>
                ))}
              </div>
            </div>
          )}

          {/* Conflict policy */}
          <label className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-400">
            <span>On ID conflict:</span>
            <select
              value={mergeConflict}
              onChange={(e) => {
                setMergePreview(null)
                setMergeConflict(e.target.value as 'skip' | 'overwrite' | 'rename')
              }}
              className="rounded border border-slate-700 bg-slate-950 px-2 py-1 text-xs text-slate-200"
            >
              <option value="skip">Skip existing</option>
              <option value="overwrite">Overwrite target</option>
              <option value="rename">Keep both (rename)</option>
            </select>
          </label>

          <div className="flex gap-2">
            <button
              onClick={() => void runMerge(true)}
              className="flex-1 rounded-lg border border-slate-700 bg-slate-950 py-1.5 text-xs text-slate-200 hover:bg-slate-800"
            >
              Preview Diff
            </button>
            <button
              onClick={() => void runMerge(false)}
              className="flex-1 rounded-lg bg-violet-600 py-1.5 text-xs font-medium text-white hover:bg-violet-500"
            >
              Apply Merge
            </button>
          </div>

          {mergePreview && (
            <div className="rounded-lg border border-violet-500/30 bg-slate-950 p-2.5 font-mono text-[10px] text-slate-300">
              <div className="font-semibold text-violet-300">
                {mergePreview.dry_run ? 'Dry-Run Preview' : 'Merge Applied'} ({mergePreview.source_namespace} -&gt;{' '}
                {mergePreview.target_namespace})
              </div>
              <div className="mt-1 flex flex-wrap gap-2">
                <span className="text-emerald-300">+{mergePreview.added.length} add</span>
                <span className="text-amber-300">~{mergePreview.overwritten.length} overwrite</span>
                <span className="text-cyan-300">+{mergePreview.renamed.length} rename</span>
                <span className="text-slate-400">{mergePreview.skipped.length} skip</span>
                <span className="text-slate-500">{mergePreview.unchanged.length} unchanged</span>
              </div>
              {mergePreview.added.length > 0 && (
                <div className="mt-1 truncate text-emerald-400/90">Add: {mergePreview.added.join(', ')}</div>
              )}
            </div>
          )}
        </section>

        <datalist id="kb-namespaces">
          {namespaces.map((ns) => (
            <option key={ns} value={ns} />
          ))}
        </datalist>
      </div>

      <section className="min-w-0 rounded-xl border border-slate-800 bg-slate-900/60 p-3.5 sm:p-5 lg:col-span-2">
        <div className="mb-4 flex flex-col gap-3 sm:flex-row sm:flex-wrap sm:items-center sm:justify-between">
          <h2 className="flex items-center gap-2 text-sm font-semibold text-white sm:text-base">
            <BookOpen className="h-4 w-4 shrink-0 text-cyan-400" /> Unified Knowledge Base
            <span className="text-xs font-normal text-slate-400">({entries.length} shown)</span>
          </h2>
          <div className="grid w-full grid-cols-1 gap-2 sm:flex sm:w-auto sm:flex-wrap">
            <select
              value={filterNs}
              onChange={(e) => {
                const next = e.target.value
                setFilterNs(next)
                void load(query, next)
              }}
              className="w-full min-w-0 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-200 sm:w-auto"
            >
              <option value="">All namespaces</option>
              {namespaces.map((ns) => (
                <option key={ns} value={ns}>
                  {ns}
                </option>
              ))}
            </select>
            <div className="flex gap-2">
              <input
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') void load(query, filterNs)
                }}
                placeholder="FTS5 full-text search..."
                className="min-w-0 flex-1 rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-white"
              />
              <button
                onClick={() => void load(query, filterNs)}
                className="flex shrink-0 items-center gap-1 rounded-lg bg-slate-800 px-3 py-1.5 text-xs text-cyan-300 hover:bg-slate-700"
              >
                <Search className="h-3.5 w-3.5" /> Search
              </button>
            </div>
          </div>
        </div>

        <div className="space-y-2.5">
          {entries.length === 0 && <p className="text-xs text-slate-500">No entries match your query yet.</p>}
          {entries.map((e) => (
            <div key={`${e.namespace}/${e.kind}/${e.id}`} className="min-w-0 rounded-lg border border-slate-800 bg-slate-950/60 p-3">
              <div className="flex flex-wrap items-start justify-between gap-2">
                <span className="min-w-0 break-words text-sm font-medium text-white">{e.title}</span>
                <span className="shrink-0 rounded bg-slate-800 px-2 py-0.5 font-mono text-[10px] text-cyan-300">
                  {e.namespace}/{e.kind}
                </span>
              </div>
              <p className="mt-1 break-words text-xs text-slate-400">{e.summary}</p>
            </div>
          ))}
        </div>
      </section>
        </div>
      )}
    </div>
  )
}
