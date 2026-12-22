import { Plug, Trash2 } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'
import { cortexApi } from '../api/client'
import type { McpConnectorItem } from '../types/cortex'

interface Props {
  onToast: (msg: string) => void
  refreshSignal: number
}

export function ConnectorsPanel({ onToast, refreshSignal }: Props) {
  const [connectors, setConnectors] = useState<McpConnectorItem[]>([])
  const [bodyOffline, setBodyOffline] = useState<string | null>(null)
  const [connName, setConnName] = useState('')
  const [connTransport, setConnTransport] = useState<'stdio' | 'http'>('stdio')
  const [connCommand, setConnCommand] = useState('')
  const [connUrl, setConnUrl] = useState('')
  const [connEnvVars, setConnEnvVars] = useState('')
  const [connAuthEnv, setConnAuthEnv] = useState('')
  const [connRisk, setConnRisk] = useState<'read_only' | 'low_impact' | 'privileged'>('low_impact')

  const loadConnectors = useCallback(async () => {
    try {
      const res = await cortexApi.listConnectors()
      setBodyOffline(null)
      setConnectors(res.servers ?? [])
    } catch (e) {
      setBodyOffline((e as Error).message)
    }
  }, [])

  useEffect(() => {
    void loadConnectors()
  }, [loadConnectors, refreshSignal])

  const handleSaveConnector = async () => {
    const cleanName = connName.trim().toLowerCase()
    if (!cleanName) {
      onToast('Enter a lowercase connector name (e.g. google_calendar)')
      return
    }
    const cmdParts = connCommand.trim().split(/\s+/).filter(Boolean)
    const envVars = connEnvVars
      .split(',')
      .map((s) => s.trim())
      .filter(Boolean)
    try {
      await cortexApi.saveConnector({
        name: cleanName,
        transport: connTransport,
        command: connTransport === 'stdio' ? cmdParts : [],
        url: connTransport === 'http' ? connUrl.trim() : '',
        env_vars: envVars,
        auth_header_env: connAuthEnv.trim(),
        default_risk: connRisk,
        taints_turn: true,
        enabled: true,
        timeout_s: 30,
      })
      setConnName('')
      setConnCommand('')
      setConnUrl('')
      setConnEnvVars('')
      setConnAuthEnv('')
      onToast(`Saved MCP connector '${cleanName}' to connectors.toml. Start it with: uv run human connector start`)
      void loadConnectors()
    } catch (e) {
      onToast(`Connector error: ${(e as Error).message}`)
    }
  }

  return (
    <div className="grid gap-4 lg:grid-cols-3">
      <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
        <h2 className="mb-2 flex items-center gap-2 text-sm font-semibold text-white">
          <Plug className="h-4 w-4 text-cyan-400" /> Add MCP Server
        </h2>
        <p className="mb-3 text-[11px] text-slate-400">
          Non-secret config only. Put API keys in <code>.env</code> and list only their env var names below.
        </p>
        <div className="space-y-2">
          <input
            value={connName}
            onChange={(e) => setConnName(e.target.value)}
            placeholder="name (e.g. google_calendar)"
            className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-xs text-white"
          />
          <div className="grid grid-cols-2 gap-2">
            <select
              value={connTransport}
              onChange={(e) => setConnTransport(e.target.value as 'stdio' | 'http')}
              className="rounded-lg border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs text-white"
            >
              <option value="stdio">stdio subprocess</option>
              <option value="http">Streamable HTTP</option>
            </select>
            <select
              value={connRisk}
              onChange={(e) => setConnRisk(e.target.value as typeof connRisk)}
              className="rounded-lg border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs text-white"
            >
              <option value="read_only">read_only</option>
              <option value="low_impact">low_impact</option>
              <option value="privileged">privileged</option>
            </select>
          </div>
          {connTransport === 'stdio' ? (
            <input
              value={connCommand}
              onChange={(e) => setConnCommand(e.target.value)}
              placeholder="Command argv (e.g. npx -y @modelcontextprotocol/server-github)"
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-xs text-white"
            />
          ) : (
            <>
              <input
                value={connUrl}
                onChange={(e) => setConnUrl(e.target.value)}
                placeholder="https://mcp.example.com/mcp"
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-xs text-white"
              />
              <input
                value={connAuthEnv}
                onChange={(e) => setConnAuthEnv(e.target.value)}
                placeholder="auth_header_env (e.g. NOTION_API_KEY)"
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-xs text-white"
              />
            </>
          )}
          <input
            value={connEnvVars}
            onChange={(e) => setConnEnvVars(e.target.value)}
            placeholder="Allowed .env var names (comma-separated, e.g. GITHUB_TOKEN)"
            className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-xs text-white"
          />
          <button
            onClick={() => void handleSaveConnector()}
            className="w-full rounded-lg bg-cyan-600 py-1.5 text-xs font-medium text-white hover:bg-cyan-500"
          >
            Save Connector
          </button>
        </div>
      </section>

      <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-4 lg:col-span-2">
        <h2 className="mb-3 text-sm font-semibold text-white">
          Configured MCP Connectors <span className="text-xs font-normal text-slate-400">({connectors.length})</span>
        </h2>
        {bodyOffline && <p className="text-xs text-amber-300">hu.ma.n Body offline: {bodyOffline}</p>}
        {!bodyOffline && connectors.length === 0 && (
          <p className="text-xs text-slate-500">
            No MCP servers in <code>connectors.toml</code> yet. Add one on the left, then run{' '}
            <code>uv run human connector start</code> (each discovered tool appears automatically on the Permissions Board).
          </p>
        )}
        <div className="space-y-2.5">
          {connectors.map((srv) => (
            <div
              key={srv.name}
              className="flex flex-col gap-2 rounded-lg border border-slate-800 bg-slate-950/60 p-3 sm:flex-row sm:items-center sm:justify-between"
            >
              <div className="min-w-0">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-mono text-sm font-medium text-white">{srv.name}</span>
                  <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-cyan-300">{srv.transport}</span>
                  <span
                    className={`rounded px-1.5 py-0.5 text-[10px] ${
                      srv.attached ? 'bg-emerald-500/15 text-emerald-300' : 'bg-slate-800 text-slate-400'
                    }`}
                  >
                    {srv.attached ? `attached (${srv.tool_count ?? 0} tools)` : 'configured (not started)'}
                  </span>
                </div>
                <p className="mt-1 truncate font-mono text-[11px] text-slate-400">
                  {srv.transport === 'stdio' ? srv.command.join(' ') : srv.url}
                </p>
                {srv.env_vars.length > 0 && (
                  <p className="mt-0.5 text-[11px] text-slate-500">Isolated env allowlist: {srv.env_vars.join(', ')}</p>
                )}
              </div>
              <button
                onClick={async () => {
                  try {
                    await cortexApi.deleteConnector(srv.name)
                    onToast(`Removed connector '${srv.name}'`)
                    void loadConnectors()
                  } catch (e) {
                    onToast(`Error: ${(e as Error).message}`)
                  }
                }}
                className="flex shrink-0 items-center gap-1 self-start rounded bg-rose-950/60 px-2.5 py-1 text-xs text-rose-300 hover:bg-rose-900/60 sm:self-center"
              >
                <Trash2 className="h-3 w-3" /> Remove
              </button>
            </div>
          ))}
        </div>
      </section>
    </div>
  )
}
