import type {
  ActionPolicyBoard,
  ActionPolicyTier,
  CompiledSkillItem,
  HardwareScanReport,
  HeartJobItem,
  KBEntry,
  KBMergeResult,
  McpConnectorItem,
  MemoryCategory,
  MemoryItem,
  NodeStatusResponse,
  PendingApprovalItem,
  ProjectBuildState,
  ProjectListItem,
  ReflectionConfigState,
  ReflectionReport,
  RoutingSnapshot,
  SwarmActivitySnapshot,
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
  freeVram: () =>
    apiJson<{ ok: boolean; unloaded: string[]; message: string }>('/api/v1/control/host/vram/free', {
      method: 'POST',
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
  setSecret: (envName: string, value: string) =>
    apiJson<{ ok: boolean; env_name: string; secret_configured: boolean; synced_providers: string[]; routing: RoutingSnapshot }>(
      `/api/v1/control/secrets/${encodeURIComponent(envName)}`,
      { method: 'PUT', body: JSON.stringify({ value }) },
    ),
  clearSecret: (envName: string) =>
    apiJson<{ ok: boolean; env_name: string; secret_configured: boolean; routing: RoutingSnapshot }>(
      `/api/v1/control/secrets/${encodeURIComponent(envName)}`,
      { method: 'DELETE' },
    ),
  getSwarmActivity: (project = '') => {
    const qs = project ? `?project=${encodeURIComponent(project)}` : ''
    return apiJson<SwarmActivitySnapshot>(`/api/v1/control/swarm/activity${qs}`)
  },
  getSpend: () => apiJson<{ date: string; total_today_usd: number }>('/api/v1/control/spend'),

  // Projects & Checkpointed Builds
  listProjects: () => apiJson<{ projects: ProjectListItem[] }>('/api/v1/control/projects'),
  getProjectState: (name: string) => apiJson<ProjectBuildState>(`/api/v1/control/projects/${encodeURIComponent(name)}/state`),
  getProjectReview: (name: string) =>
    apiJson<{
      project_name: string
      lifecycle: string
      workspace_path: string
      steps_completed: number
      steps_total: number
      files_created: string[]
      has_readme: boolean
      runnable_now: boolean
      test_command: string
      status_summary: string
      next_phase: { phase: number; title: string; description: string } | null
      markdown: string
    }>(`/api/v1/control/projects/${encodeURIComponent(name)}/review`),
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
  deleteKBEntry: (namespace: string, kind: string, id: string) =>
    apiJson<{ ok: boolean; deleted: string }>(
      `/api/v1/control/kb/entries/${encodeURIComponent(namespace)}/${encodeURIComponent(kind)}/${encodeURIComponent(id)}`,
      { method: 'DELETE' },
    ),
  ingestKBUrl: (url: string, namespace = 'web') =>
    apiJson<KBEntry>('/api/v1/control/kb/ingest/url', {
      method: 'POST',
      body: JSON.stringify({ url, namespace }),
    }),
  ingestKBPath: (path: string, namespace = 'core', kind = 'doc', isDirectory = true) =>
    apiJson<{ count?: number; entries?: KBEntry[]; id?: string }>(
      isDirectory ? '/api/v1/control/kb/ingest/directory' : '/api/v1/control/kb/ingest/file',
      {
        method: 'POST',
        body: JSON.stringify({ path, namespace, kind }),
      },
    ),
  mergeKB: (payload: {
    source_namespace: string
    target_namespace: string
    kinds?: string[]
    entry_ids?: string[]
    conflict_policy?: 'skip' | 'overwrite' | 'rename'
    dry_run?: boolean
  }) =>
    apiJson<KBMergeResult>('/api/v1/control/kb/merge', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  // hu.ma.n Body Permissions & Live Approvals (24/7 via Hub or local Unix socket)
  getHumanPolicies: () => apiJson<ActionPolicyBoard>('/api/v1/control/human/v1/policy/actions'),
  updateHumanPolicies: (payload: {
    action_policies?: Record<string, ActionPolicyTier>
    default_new_action_policy?: ActionPolicyTier
    sandbox_only_mode?: boolean
    persist?: boolean
  }) =>
    apiJson<ActionPolicyBoard>('/api/v1/control/human/v1/policy/actions', {
      method: 'PUT',
      body: JSON.stringify(payload),
    }),
  listHumanApprovals: (status?: string) => {
    const qs = status ? `?status=${encodeURIComponent(status)}` : ''
    return apiJson<{ approvals: PendingApprovalItem[] }>(`/api/v1/control/human/v1/approvals${qs}`)
  },
  decideHumanApproval: (approvalId: string, decision: 'approve' | 'deny', rememberSession = false) =>
    apiJson<PendingApprovalItem>(`/api/v1/control/human/v1/approvals/${encodeURIComponent(approvalId)}/decide`, {
      method: 'POST',
      body: JSON.stringify({
        decision,
        decided_by: 'dashboard',
        remember_session: rememberSession,
      }),
    }),

  // Body RPC invocation (used for he.ar.t schedules/watchers & attached organ tools)
  invokeBodyCapability: <T = Record<string, unknown>>(capability: string, payload: Record<string, unknown> = {}) =>
    apiJson<{ ok: boolean; organ_id?: string; capability?: string; output?: T; error?: string }>(
      '/api/v1/control/body/invoke',
      {
        method: 'POST',
        body: JSON.stringify({ capability, payload }),
      },
    ),

  // Personal & Episodic Memory (br.ai.n Hippocampus)
  listMemory: (q = '', category = '', includeUntrusted = false) => {
    const params = new URLSearchParams()
    if (q) params.set('q', q)
    if (category) params.set('category', category)
    if (includeUntrusted) params.set('include_untrusted', 'true')
    params.set('limit', '50')
    const qs = params.toString()
    return apiJson<{ count: number; memories: MemoryItem[] }>(`/api/v1/control/memory${qs ? `?${qs}` : ''}`)
  },
  rememberMemory: (payload: { content: string; category: MemoryCategory; tags?: string[] }) =>
    apiJson<MemoryItem>('/api/v1/control/memory', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  forgetMemory: (memoryId: string) =>
    apiJson<{ ok: boolean; deleted: string }>(`/api/v1/control/memory/${encodeURIComponent(memoryId)}`, {
      method: 'DELETE',
    }),

  // hu.ma.n Skill Forge & Idle Reflection
  listSkills: (includeArchived = false) =>
    apiJson<{ skills: CompiledSkillItem[] }>(
      `/api/v1/control/human/v1/forge/skills${includeArchived ? '?include_archived=true' : ''}`,
    ),
  archiveSkill: (skillId: string) =>
    apiJson<CompiledSkillItem>(`/api/v1/control/human/v1/forge/skills/${encodeURIComponent(skillId)}/archive`, {
      method: 'POST',
    }),
  restoreSkill: (skillId: string) =>
    apiJson<CompiledSkillItem>(`/api/v1/control/human/v1/forge/skills/${encodeURIComponent(skillId)}/restore`, {
      method: 'POST',
    }),
  getReflectionConfig: () => apiJson<ReflectionConfigState>('/api/v1/control/human/v1/reflection/config'),
  setReflectionConfig: (enabled: boolean, idleThresholdMinutes?: number) =>
    apiJson<{ enabled: boolean; idle_threshold_minutes: number }>('/api/v1/control/human/v1/reflection/config', {
      method: 'POST',
      body: JSON.stringify({
        enabled,
        ...(idleThresholdMinutes !== undefined ? { idle_threshold_minutes: idleThresholdMinutes } : {}),
      }),
    }),
  runReflection: () =>
    apiJson<ReflectionReport>('/api/v1/control/human/v1/reflection/run', { method: 'POST' }),

  // hu.ma.n MCP Connectors (connectors.toml)
  listConnectors: () => apiJson<{ servers: McpConnectorItem[] }>('/api/v1/control/human/v1/connectors'),
  saveConnector: (server: Omit<McpConnectorItem, 'attached' | 'tool_count'>) =>
    apiJson<{ ok: boolean; server: McpConnectorItem }>('/api/v1/control/human/v1/connectors', {
      method: 'POST',
      body: JSON.stringify(server),
    }),
  deleteConnector: (name: string) =>
    apiJson<{ ok: boolean; deleted: string }>(`/api/v1/control/human/v1/connectors/${encodeURIComponent(name)}`, {
      method: 'DELETE',
    }),

  // hu.ma.n Transactional Self-Update & Auto-Workaround Resilience
  getResilienceConfig: () =>
    apiJson<{
      allow_self_update: boolean
      auto_workaround_enabled: boolean
      loop_guard_tripped: boolean
      loop_guard_reason: string
      resume_briefing: string
    }>('/api/v1/control/human/v1/self-mod/config'),
  setResilienceConfig: (payload: { allow_self_update?: boolean; auto_workaround_enabled?: boolean }) =>
    apiJson<{ allow_self_update: boolean; auto_workaround_enabled: boolean }>('/api/v1/control/human/v1/self-mod/config', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  resetLoopGuard: () =>
    apiJson<{ ok: boolean }>('/api/v1/control/human/v1/self-mod/reset-loop-guard', { method: 'POST' }),

  // Fast isolated Model Readiness Benchmark (local llama.cpp, Ollama, or Paid)
  benchmarkModel: (model: string) =>
    apiJson<{
      ok: boolean
      model?: string
      score?: number
      max_score?: number
      verdict?: 'recommended' | 'caution' | 'not_recommended'
      summary?: string
      total_elapsed_s?: number
      avg_tok_per_s?: number
      checks?: Array<{ id: string; name: string; passed: boolean; elapsed_s: number; detail: string }>
      reference_baselines?: Array<{ model: string; size: string; speed: string; suite_score: string; role: string }>
      error?: string
    }>('/api/v1/control/models/benchmark', {
      method: 'POST',
      body: JSON.stringify({ model }),
    }),

  // GUI Organ Enable/Disable toggles (persisted to hu.ma.n human.toml enabled_parts)
  getEnabledOrgans: () =>
    apiJson<{
      enabled_parts: string[]
      organs: Array<{ key: string; repo: string; description: string; enabled: boolean; attached: boolean }>
    }>('/api/v1/control/human/v1/organs/enabled'),
  setEnabledOrgans: (enabled_parts: string[]) =>
    apiJson<{ ok: boolean; enabled_parts: string[]; persisted: boolean }>('/api/v1/control/human/v1/organs/enabled', {
      method: 'POST',
      body: JSON.stringify({ enabled_parts }),
    }),

  // Shared Cross-Organ Blackboard ("Thought Board")
  listBlackboard: (limit = 25) =>
    apiJson<{
      count: number
      tainted: boolean
      entries: Array<{
        entry_id: string
        author_organ: string
        kind: string
        topic: string
        content: string
        tainted: boolean
        created_at: number
      }>
    }>(`/api/v1/control/human/v1/blackboard?limit=${limit}`),
  postBlackboard: (payload: { author_organ?: string; kind?: string; topic?: string; content: string }) =>
    apiJson<{ ok: boolean }>('/api/v1/control/human/v1/blackboard', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  deleteBlackboardEntry: (entryId: string) =>
    apiJson<{ ok: boolean }>(`/api/v1/control/human/v1/blackboard/${encodeURIComponent(entryId)}`, {
      method: 'DELETE',
    }),

  // Convenience typed helper for he.ar.t jobs
  listHeartJobs: () =>
    apiJson<{ ok: boolean; output?: { ok: boolean; jobs?: HeartJobItem[]; count?: number }; error?: string }>(
      '/api/v1/control/body/invoke',
      {
        method: 'POST',
        body: JSON.stringify({ capability: 'heart.schedule', payload: { op: 'list' } }),
      },
    ),
}
