export type RoutingTier = 'local_only' | 'auto_escalate' | 'paid_only'

export interface GpuMetrics {
  name: string
  vram_total_mb: number
  vram_used_mb: number
  vram_free_mb: number
  vram_used_pct: number
  temperature_c: number
  utilization_pct: number
}

export interface GuiStatus {
  service: string
  gui_running: boolean
  mode: 'headless' | 'greeter_only' | 'desktop_session' | 'unknown'
  active_user_sessions: Array<Record<string, string>>
}

export interface NodeStatusResponse {
  node: 'desktop' | 'router'
  status?: string
  desktop_status?: string
  desktop_online?: boolean
  busy: boolean
  active_model?: string | null
  loaded_models?: string[]
  gpu?: GpuMetrics | null
  gui?: GuiStatus | null
  desktop?: NodeStatusResponse
  version?: string
}

export interface PaidProviderInfo {
  name: string
  kind: string
  base_url: string
  api_key_env: string
  default_model: string
  available_models: string[]
  catalog_source?: string
  enabled: boolean
  secret_configured: boolean
  ready: boolean
  daily_budget_usd: number
  today_usd: number
}

export interface SubsystemModelOverride {
  local_model: string
  paid_provider: string
  paid_model: string
}

export interface RoutingSnapshot {
  default_paid_provider: string
  complexity_threshold: number
  max_local_retries_before_escalate: number
  policies: Record<string, RoutingTier>
  subsystem_models: Record<string, SubsystemModelOverride>
  local_models: string[]
  default_local_expert: string
  router_model: string
  valid_tiers: RoutingTier[]
  paid_providers: PaidProviderInfo[]
}

export interface PlanOption {
  id: string
  label: string
  description: string
  choices: string[]
  selected: string
}

export interface PlanStep {
  id: string
  title: string
  description: string
  phase: number
  files: string[]
  verification_cmd: string
  checkpoint_after: boolean
  status: 'pending' | 'in_progress' | 'completed' | 'paused' | 'failed' | 'skipped'
  worker_mode: 'sequential' | 'parallel'
  subsystem: string
  notes: string
  last_error: string
}

export interface ComponentAudit {
  path: string
  name: string
  status: 'verified_audited' | 'tests_passing' | 'needs_work' | 'blocked' | 'pending'
  tests_passed: boolean
  audited: boolean
  reasons: string[]
  updated_at: number
}

export interface ProjectBuildState {
  project_name: string
  project_dir: string
  exported_path: string | null
  lifecycle: string
  goal: string
  pause_requested: boolean
  stop_after_phase: number | null
  active_step_id: string | null
  options: PlanOption[]
  steps: PlanStep[]
  components: Record<string, ComponentAudit>
  steering_notes: Array<{ timestamp: number; instruction: string; applied: boolean }>
}

export interface ProjectListItem {
  name: string
  path: string
  goal: string
  lifecycle: string
  steps_completed: number
  steps_total: number
  exported_path?: string | null
}

export interface KBEntry {
  id: string
  namespace: string
  kind: 'skill' | 'tool' | 'subagent' | 'prompt' | 'doc'
  title: string
  summary: string
  content: string
  tags: string[]
  source: string
}

export interface KBMergeResult {
  source_namespace: string
  target_namespace: string
  dry_run: boolean
  conflict_policy: 'skip' | 'overwrite' | 'rename'
  matched: number
  added: string[]
  overwritten: string[]
  renamed: string[]
  skipped: string[]
  unchanged: string[]
}

export interface AgentStatusCard {
  agent_id: string
  project_name: string
  step_id: string
  role: string
  model: string
  target: 'local' | 'paid' | string
  status: 'queued' | 'thinking' | 'tool_call' | 'verifying' | 'completed' | 'failed' | 'paused' | string
  current_action: string
  current_file: string
  tool_calls_count: number
  started_at: number
  updated_at: number
  elapsed_s: number
}

export interface ActivityEvent {
  id: number
  ts: number
  project_name: string
  agent_id: string
  role: string
  kind: string
  message: string
  detail: string
}

export interface SwarmActivitySnapshot {
  active_count: number
  agents: AgentStatusCard[]
  events: ActivityEvent[]
  ts: number
}

export interface HardwareScanReport {
  gpu: GpuMetrics | null
  gui: GuiStatus
  ram: { ram_total_mb: number; ram_available_mb: number }
  models: Array<{
    name: string
    current_ctx_size: number
    error?: string
    gguf?: {
      architecture: string
      gpu_weights_mb: number
      cpu_offloaded_mb: number
      full_attention_layers: number
      recurrent_layers: number
    }
    recommendations?: {
      desktop_gui: { recommended_ctx: Record<string, number> }
      headless: { recommended_ctx: Record<string, number> }
    }
  }>
}

export type ActionPolicyTier = 'auto_allow' | 'ask_once' | 'always_approve' | 'blocked'

export interface ActionPolicyItem {
  capability: string
  category: string
  organ: string
  description: string
  risk: string
  tier: ActionPolicyTier
  configured_tier: ActionPolicyTier
  default_tier: ActionPolicyTier
  attached: boolean
  taint_protected: boolean
  sandbox_blocked: boolean
  forged: boolean
}

export interface ActionPolicyBoard {
  tiers: ActionPolicyTier[]
  default_new_action_policy: ActionPolicyTier
  sandbox_only_mode: boolean
  taint_gating_enabled: boolean
  node_role: string
  actions: ActionPolicyItem[]
  persisted?: boolean
}

export interface PendingApprovalItem {
  approval_id: string
  capability: string
  reason: string
  organ_id: string
  turn_id: string | null
  payload_preview: Record<string, unknown>
  tainted: boolean
  taint_sources: string[]
  created_at: number
  expires_at: number
  status: 'pending' | 'approved' | 'denied' | 'expired'
  decided_by: string
  decided_at: number | null
}

export type MemoryCategory = 'fact' | 'preference' | 'decision' | 'project_note' | 'episode'

export interface MemoryItem {
  id: string
  content: string
  category: MemoryCategory
  tags: string[]
  provenance: string
  confidence: number
  created_at: number
  updated_at: number
  expires_at: number | null
}

export interface HeartJobItem {
  job_id: string
  name: string
  kind: 'cron' | 'timer' | 'web_watch' | 'rss_watch' | 'json_watch' | 'folder_watch' | 'health_watch' | string
  enabled: boolean
  cron_expr?: string
  interval_s?: number
  run_at?: number | null
  target?: string
  action?: string
  action_capability?: string
  action_payload?: Record<string, unknown>
  last_run_at?: number | null
  last_status?: string
  last_summary?: string
}

export interface CompiledSkillItem {
  skill_id: string
  name: string
  goal: string
  version: number
  preferred_tier: string
  scope: string
  archived: boolean
  stale: boolean
  runs_total: number
  runs_passed: number
  confidence: number
  steps: Array<{ step_id: string; tier: string; capability: string; action: string }>
  updated_at: number
}

export interface ReflectionProposalItem {
  proposal_id: string
  kind: string
  target_id: string
  title: string
  rationale: string
  priority: string
}

export interface ReflectionReport {
  generated_at: number
  notes_reviewed: number
  skills_reviewed: number
  stale_skills: string[]
  proposals: ReflectionProposalItem[]
  markdown?: string
}

export interface ReflectionConfigState {
  enabled: boolean
  idle_threshold_minutes: number
  pending_notes: number
  last_report: ReflectionReport | null
}

export interface McpConnectorItem {
  name: string
  transport: 'stdio' | 'http'
  command: string[]
  url: string
  env_vars: string[]
  auth_header_env: string
  default_risk: string
  taints_turn: boolean
  enabled: boolean
  timeout_s: number
  attached?: boolean
  tool_count?: number
}
