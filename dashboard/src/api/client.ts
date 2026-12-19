import type {
  HardwareScanReport,
  KBEntry,
  NodeStatusResponse,
  ProjectBuildState,
  ProjectListItem,
  RoutingSnapshot,
} from '../types/cortex'

async function apiJson<T>(path: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(path, {
    headers: { 'Content-Type': 'application/json', ...(init?.headers ?? {}) },
    ...init,
  })
  const data = await resp.json().catch(() => ({}))
  if (!resp.ok) {
    throw new Error(data.error || data.message || `HTTP ${resp.status}`)
  }
  return data as T
}

export const cortexApi = {
  getStatus: () => apiJson<NodeStatusResponse>('/api/v1/control/status'),
  getConfig: () => apiJson<Record<string, unknown>>('/api/v1/control/config'),
  patchConfig: (body: Record<string, unknown>) =>
    apiJson<Record<string, unknown>>('/api/v1/control/config', {
      method: 'PATCH',
      body: JSON.stringify(body),
    }),

  // Host controls
  wakeDesktop: () => apiJson<{ status: string; message: string }>('/wake-desktop'),
  startGui: () => apiJson<{ ok: boolean; message: string }>('/api/v1/control/host/gui/start', { method: 'POST' }),
  stopGui: (force = false) =>
    apiJson<{ ok: boolean; message: string }>('/api/v1/control/host/gui/stop', {
      method: 'POST',
      body: JSON.stringify({ force }),
    }),
  shutdownHost: (force = false) =>
    apiJson<{ ok: boolean; message: string }>('/api/v1/control/host/shutdown', {
      method: 'POST',
      body: JSON.stringify({ force }),
    }),
  scanHardware: () => apiJson<HardwareScanReport>('/api/v1/control/hardware/scan'),

  // Routing & Spend
  getRouting: () => apiJson<RoutingSnapshot>('/api/v1/control/routing'),
  patchRouting: (body: Record<string, unknown>) =>
    apiJson<RoutingSnapshot>('/api/v1/control/routing', {
      method: 'PATCH',
      body: JSON.stringify(body),
    }),
  fetchProviderModels: (providerName: string) =>
    apiJson<{ provider: string; source: string; models: string[]; note?: string }>(
      `/api/v1/control/providers/${encodeURIComponent(providerName)}/models`,
    ),
  syncAllProviders: () =>
    apiJson<{ sync: { refreshed: boolean; providers: Record<string, { source: string; count: number }> }; routing: RoutingSnapshot }>(
      '/api/v1/control/providers/sync-all',
      { method: 'POST' },
    ),
  getSpend: () => apiJson<{ date: string; total_today_usd: number }>('/api/v1/control/spend'),

  // Projects & Checkpointed Builds
  listProjects: () => apiJson<{ projects: ProjectListItem[] }>('/api/v1/control/projects'),
  getProjectState: (name: string) => apiJson<ProjectBuildState>(`/api/v1/control/projects/${encodeURIComponent(name)}/state`),
  generatePlan: (name: string, goal: string) =>
    apiJson<ProjectBuildState>(`/api/v1/control/projects/${encodeURIComponent(name)}/plan`, {
      method: 'POST',
      body: JSON.stringify({ goal }),
    }),
  modifyPlan: (name: string, body: Record<string, unknown>) =>
    apiJson<ProjectBuildState>(`/api/v1/control/projects/${encodeURIComponent(name)}/plan`, {
      method: 'PATCH',
      body: JSON.stringify(body),
    }),
  approvePlan: (name: string, runAll = false) =>
    apiJson<ProjectBuildState>(`/api/v1/control/projects/${encodeURIComponent(name)}/approve`, {
      method: 'POST',
      body: JSON.stringify({ run_all: runAll }),
    }),
  pauseBuild: (name: string) =>
    apiJson<ProjectBuildState>(`/api/v1/control/projects/${encodeURIComponent(name)}/pause`, { method: 'POST' }),
  resumeBuild: (name: string, runAll = false) =>
    apiJson<ProjectBuildState>(`/api/v1/control/projects/${encodeURIComponent(name)}/resume`, {
      method: 'POST',
      body: JSON.stringify({ run_all: runAll }),
    }),
  redirectBuild: (name: string, instruction: string) =>
    apiJson<ProjectBuildState>(`/api/v1/control/projects/${encodeURIComponent(name)}/redirect`, {
      method: 'POST',
      body: JSON.stringify({ instruction }),
    }),
  promoteProject: (name: string) =>
    apiJson<{ ok: boolean; exported_path: string; run_tests_cmd: string }>(
      `/api/v1/control/projects/${encodeURIComponent(name)}/promote`,
      { method: 'POST', body: JSON.stringify({}) },
    ),

  // Unified Knowledge Base
  listKB: (q = '', namespace = '', kind = '') => {
    const params = new URLSearchParams()
    if (q) params.set('q', q)
    if (namespace) params.set('namespace', namespace)
    if (kind) params.set('kind', kind)
    const qs = params.toString()
    return apiJson<{ namespaces: string[]; count: number; entries: KBEntry[] }>(`/api/v1/control/kb${qs ? `?${qs}` : ''}`)
  },
  putKBEntry: (body: Record<string, unknown>) =>
    apiJson<KBEntry>('/api/v1/control/kb/entries', { method: 'POST', body: JSON.stringify(body) }),
  ingestKBUrl: (url: string, namespace = 'web') =>
    apiJson<KBEntry>('/api/v1/control/kb/ingest/url', {
      method: 'POST',
      body: JSON.stringify({ url, namespace }),
    }),
  mergeKB: (source_namespace: string, target_namespace: string, dry_run = true) =>
    apiJson<{ added: string[]; skipped: string[]; unchanged: string[]; dry_run: boolean }>('/api/v1/control/kb/merge', {
      method: 'POST',
      body: JSON.stringify({ source_namespace, target_namespace, dry_run }),
    }),
}
