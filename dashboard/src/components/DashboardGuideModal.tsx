import { BookOpen, Brain, Hammer, HelpCircle, ShieldCheck, Sparkles, X } from 'lucide-react'
import { useState } from 'react'

interface Props {
  onClose: () => void
}

type GuideSection = 'overview' | 'build' | 'learn' | 'organs'

export function DashboardGuideModal({ onClose }: Props) {
  const [section, setSection] = useState<GuideSection>('overview')

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/85 p-3 backdrop-blur-sm sm:p-6"
      onClick={onClose}
    >
      <div
        className="flex max-h-[88vh] w-full max-w-3xl flex-col overflow-hidden rounded-2xl border border-slate-700 bg-slate-900 shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between gap-3 border-b border-slate-800 px-5 py-4">
          <div className="flex items-center gap-2">
            <HelpCircle className="h-5 w-5 text-cyan-400" />
            <div>
              <h2 className="text-base font-semibold text-white">hu.ma.n + br.ai.n Interactive Guide</h2>
              <p className="text-[11px] text-slate-400">Everything available in this Dashboard and how to use each capability</p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg p-1.5 text-slate-400 hover:bg-slate-800 hover:text-white"
            aria-label="Close guide"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="flex flex-wrap gap-1.5 border-b border-slate-800 bg-slate-950/50 px-5 py-2.5">
          {(
            [
              ['overview', 'Dashboard Tabs', BookOpen],
              ['build', 'Build a Project', Hammer],
              ['learn', 'How It Learns', Brain],
              ['organs', 'Organs & Safety', ShieldCheck],
            ] as const
          ).map(([id, label, Icon]) => (
            <button
              key={id}
              type="button"
              onClick={() => setSection(id)}
              className={`flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium transition ${
                section === id
                  ? 'bg-cyan-500/20 text-cyan-300 ring-1 ring-cyan-500/40'
                  : 'text-slate-400 hover:bg-slate-800 hover:text-slate-200'
              }`}
            >
              <Icon className="h-3.5 w-3.5" /> {label}
            </button>
          ))}
        </div>

        <div className="min-h-0 flex-1 space-y-4 overflow-y-auto px-5 py-4 text-xs leading-relaxed text-slate-300">
          {section === 'overview' && (
            <>
              <p className="text-slate-200">
                This Dashboard controls your local-first AI stack (<code>br.ai.n</code> + <code>hu.ma.n</code> and all attached organs) from your desktop or phone.
              </p>
              <div className="grid gap-2.5 sm:grid-cols-2">
                <div className="rounded-xl border border-slate-800 bg-slate-950/70 p-3">
                  <div className="font-semibold text-cyan-300">1. Routing &amp; Paid Models</div>
                  <p className="mt-1 text-slate-400">
                    Choose whether chat, coding, vision, and builder roles run strictly on your local GPU, escalate to a paid provider, or stay under daily USD caps.
                  </p>
                </div>
                <div className="rounded-xl border border-slate-800 bg-slate-950/70 p-3">
                  <div className="font-semibold text-cyan-300">2. Permissions &amp; Body</div>
                  <p className="mt-1 text-slate-400">
                    Toggle <strong>Strict Sandbox-Only Mode</strong>, drag-and-drop every capability across 4 approval tiers, and approve/deny live pending requests.
                  </p>
                </div>
                <div className="rounded-xl border border-slate-800 bg-slate-950/70 p-3">
                  <div className="font-semibold text-cyan-300">3. Automation &amp; Mind</div>
                  <p className="mt-1 text-slate-400">
                    Toggle enabled startup organs, inspect the <strong>Shared Cross-Organ Blackboard</strong>, manage <code>he.ar.t</code> schedules/watchers, MCP connectors, compiled skills, and Idle Reflection.
                  </p>
                </div>
                <div className="rounded-xl border border-slate-800 bg-slate-950/70 p-3">
                  <div className="font-semibold text-cyan-300">4. Builds &amp; Checkpoints</div>
                  <p className="mt-1 text-slate-400">
                    Plan multi-phase software projects, execute one phase at a time inside Docker, pause/redirect mid-build, review results, and optionally promote out of sandbox.
                  </p>
                </div>
                <div className="rounded-xl border border-slate-800 bg-slate-950/70 p-3">
                  <div className="font-semibold text-cyan-300">5. KB &amp; Memory</div>
                  <p className="mt-1 text-slate-400">
                    Search, inspect, edit, or delete Knowledge Base docs/skills, ingest URLs or folders, merge namespaces, and manage Personal &amp; Episodic Memory.
                  </p>
                </div>
                <div className="rounded-xl border border-slate-800 bg-slate-950/70 p-3">
                  <div className="font-semibold text-cyan-300">6. Settings &amp; Hardware</div>
                  <p className="mt-1 text-slate-400">
                    Pick GGUF directories and models, run the <strong>5-Check Model Readiness Benchmark</strong>, scan VRAM/context budgets, free VRAM, and store write-only <code>.env</code> secrets.
                  </p>
                </div>
              </div>
            </>
          )}

          {section === 'build' && (
            <>
              <p className="text-slate-200">
                Build real software safely inside isolated containers with human checkpoints at every phase:
              </p>
              <ol className="list-decimal space-y-2 pl-5">
                <li>
                  Open <strong>Builds &amp; Checkpoints</strong>, enter a short project name (e.g. <code>fx-cli</code>) and goal (e.g. <em>"Build a Python CLI converting EUR to USD/SEK using live ECB rates with pytest tests"</em>), then click <strong>Generate Action Plan</strong>.
                </li>
                <li>
                  Review the generated phases (Architecture -&gt; Implementation -&gt; Verification &amp; Audit). Click <strong>Approve &amp; Run Next Phase (Checkpoint)</strong> to run Phase 1 inside Docker and pause automatically.
                </li>
                <li>
                  Want to steer the build? Use <strong>Redirect</strong> to inject a correction (e.g. <em>"Also support NOK and JSON output"</em>) before approving Phase 2.
                </li>
                <li>
                  After all phases pass tests &amp; lint, inspect the files in <code>br.ai.n/projects/&lt;name&gt;/</code>. Only click <strong>Promote to PC</strong> if you want to copy the verified project into your export folder (asks for confirmation first).
                </li>
              </ol>
            </>
          )}

          {section === 'learn' && (
            <>
              <p className="text-slate-200">
                The system learns in <strong>four distinct, inspectable layers</strong> (zero hidden weights mutation):
              </p>
              <div className="space-y-2.5">
                <div className="rounded-xl border border-slate-800 bg-slate-950/70 p-3">
                  <div className="font-semibold text-purple-300">1. Personal &amp; Episodic Memory (KB &amp; Memory -&gt; Personal Memory)</div>
                  <p className="mt-1 text-slate-400">
                    Stores your standing rules, preferences, and recent episodes with CPU ONNX semantic search. Tell chat <em>"Remember that I live in Tampere and prefer plain English replies"</em>, then inspect or forget any item here.
                  </p>
                </div>
                <div className="rounded-xl border border-slate-800 bg-slate-950/70 p-3">
                  <div className="font-semibold text-cyan-300">2. Unified Knowledge Base (KB &amp; Memory -&gt; Unified KB)</div>
                  <p className="mt-1 text-slate-400">
                    Ingest web docs, local folders, or save reusable patterns/skills. Future coding builds and chats automatically search and reuse matching KB skills. Click any entry to read, edit, copy, send to Blackboard, or delete it.
                  </p>
                </div>
                <div className="rounded-xl border border-slate-800 bg-slate-950/70 p-3">
                  <div className="font-semibold text-emerald-300">3. Muscle-Memory Skill Forge (Automation &amp; Mind -&gt; Compiled Skills)</div>
                  <p className="mt-1 text-slate-400">
                    Record a repeatable workflow with <code>uv run hands demo-record</code> (or let Autonomous Explorer test one in Docker). Skill Forge compiles it into a verified, AST-scanned reusable script with confidence tracking.
                  </p>
                </div>
                <div className="rounded-xl border border-slate-800 bg-slate-950/70 p-3">
                  <div className="flex items-center gap-1.5 font-semibold text-amber-300">
                    <Sparkles className="h-3.5 w-3.5" /> 4. Idle Reflection ("Sleep Mode", Opt-In)
                  </div>
                  <p className="mt-1 text-slate-400">
                    Off by default. Click <strong>Run Reflection Now</strong> (or toggle ON) under <strong>Automation &amp; Mind</strong> to review stale skills and friction logs and propose safe cleanup or skill improvements for your approval.
                  </p>
                </div>
              </div>
            </>
          )}

          {section === 'organs' && (
            <>
              <div className="space-y-2.5">
                <div className="rounded-xl border border-slate-800 bg-slate-950/70 p-3">
                  <div className="font-semibold text-white">vi.si.on (Desktop Overlay &amp; Screen Snip)</div>
                  <p className="mt-1 text-slate-400">
                    Global Wayland shortcuts: <code>Alt+1</code> Quick Query (one-off, never clutters chat history), <code>Alt+2</code> Active Thread, <code>Alt+3</code> Region Snip over any terminal error or chart, <code>Alt+4</code> Replay last 30s RAM video buffer.
                  </p>
                </div>
                <div className="rounded-xl border border-slate-800 bg-slate-950/70 p-3">
                  <div className="font-semibold text-white">h.an.ds (Isolated Browser &amp; Sandbox Shell)</div>
                  <p className="mt-1 text-slate-400">
                    Browses the live web inside an isolated Playwright Chromium profile and executes code inside <code>--network none</code> Docker containers. Output is automatically marked <code>tainted</code> so untrusted websites can never trigger privileged actions.
                  </p>
                </div>
                <div className="rounded-xl border border-slate-800 bg-slate-950/70 p-3">
                  <div className="font-semibold text-white">vo.ic.e (Multilingual CPU Voice)</div>
                  <p className="mt-1 text-slate-400">
                    Runs Faster-Whisper (99 languages) + Kokoro/Piper TTS on CPU (<code>0 MiB</code> GPU VRAM). Supports wake phrases, Telegram voice notes, and owner vs guest speaker verification.
                  </p>
                </div>
                <div className="rounded-xl border border-slate-800 bg-slate-950/70 p-3">
                  <div className="font-semibold text-white">he.ar.t (24/7 Cron &amp; Web/Price Watchers) + Shared Blackboard</div>
                  <p className="mt-1 text-slate-400">
                    Ask chat to set reminders or price watchers (zero LLM tokens when unchanged). Real alerts from organs appear automatically on the <strong>Shared Cross-Organ Blackboard</strong> under <strong>Automation &amp; Mind</strong>.
                  </p>
                </div>
              </div>
            </>
          )}
        </div>
      </div>
    </div>
  )
}
