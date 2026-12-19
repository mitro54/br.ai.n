import * as fs from 'fs'
import * as path from 'path'
import * as vscode from 'vscode'

export interface ComponentAudit {
  path: string
  name: string
  status: 'verified_audited' | 'tests_passing' | 'needs_work' | 'blocked' | 'pending'
  tests_passed: boolean
  audited: boolean
  reasons: string[]
  updated_at: number
}

export interface PlanStep {
  id: string
  title: string
  description: string
  phase: number
  files: string[]
  checkpoint_after: boolean
  status: string
  last_error: string
}

export interface ProjectBuildState {
  project_name: string
  project_dir: string
  exported_path?: string | null
  lifecycle: string
  goal: string
  steps: PlanStep[]
  components: Record<string, ComponentAudit>
  steering_notes: Array<{ instruction: string; applied: boolean }>
}

function getApiUrl(): string {
  return vscode.workspace.getConfiguration('brain').get<string>('apiUrl', 'http://localhost:8000').replace(/\/+$/, '')
}

function getWorkspaceRoot(): string | undefined {
  return vscode.workspace.workspaceFolders?.[0]?.uri.fsPath
}

export function loadLocalBrainState(): ProjectBuildState | null {
  const root = getWorkspaceRoot()
  if (!root) return null
  const statePath = path.join(root, '.brain', 'state.json')
  if (!fs.existsSync(statePath)) return null
  try {
    return JSON.parse(fs.readFileSync(statePath, 'utf-8')) as ProjectBuildState
  } catch {
    return null
  }
}

async function apiRequest<T>(endpoint: string, method = 'GET', body?: Record<string, unknown>): Promise<T> {
  const resp = await fetch(`${getApiUrl()}${endpoint}`, {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: body ? JSON.stringify(body) : undefined,
  })
  const data = (await resp.json().catch(() => ({}))) as Record<string, unknown>
  if (!resp.ok) {
    throw new Error(String(data.error || data.message || `HTTP ${resp.status}`))
  }
  return data as T
}

class AuditTreeItem extends vscode.TreeItem {
  constructor(
    label: string,
    collapsible: vscode.TreeItemCollapsibleState,
    public readonly children: AuditTreeItem[] = [],
    description?: string,
    iconId?: string,
    filePath?: string,
  ) {
    super(label, collapsible)
    this.description = description
    if (iconId) {
      this.iconPath = new vscode.ThemeIcon(iconId)
    }
    if (filePath) {
      const root = getWorkspaceRoot()
      const abs = root ? path.join(root, filePath) : filePath
      if (fs.existsSync(abs)) {
        this.command = {
          command: 'vscode.open',
          title: 'Open Component',
          arguments: [vscode.Uri.file(abs)],
        }
      }
    }
  }
}

class ComponentAuditProvider implements vscode.TreeDataProvider<AuditTreeItem> {
  private _onDidChangeTreeData = new vscode.EventEmitter<void>()
  readonly onDidChangeTreeData = this._onDidChangeTreeData.event

  refresh(): void {
    this._onDidChangeTreeData.fire()
  }

  getTreeItem(element: AuditTreeItem): vscode.TreeItem {
    return element
  }

  getChildren(element?: AuditTreeItem): AuditTreeItem[] {
    if (element) return element.children
    const state = loadLocalBrainState()
    if (!state) {
      return [new AuditTreeItem('No .brain/state.json in workspace', vscode.TreeItemCollapsibleState.None, [], 'Run Generate Plan', 'info')]
    }

    const iconByStatus: Record<ComponentAudit['status'], string> = {
      verified_audited: 'pass-filled',
      tests_passing: 'beaker',
      needs_work: 'warning',
      blocked: 'error',
      pending: 'circle-outline',
    }

    const entries = Object.values(state.components || {})
    if (entries.length === 0) {
      return [new AuditTreeItem('No audited components yet', vscode.TreeItemCollapsibleState.None, [], state.lifecycle, 'info')]
    }

    return entries.map((c) => {
      const reasonItems = (c.reasons || []).map(
        (r) => new AuditTreeItem(r, vscode.TreeItemCollapsibleState.None, [], 'reason', 'comment'),
      )
      return new AuditTreeItem(
        c.path,
        reasonItems.length > 0 ? vscode.TreeItemCollapsibleState.Collapsed : vscode.TreeItemCollapsibleState.None,
        reasonItems,
        c.status.replace('_', ' '),
        iconByStatus[c.status] || 'file-code',
        c.path,
      )
    })
  }
}

class ActionPlanProvider implements vscode.TreeDataProvider<AuditTreeItem> {
  private _onDidChangeTreeData = new vscode.EventEmitter<void>()
  readonly onDidChangeTreeData = this._onDidChangeTreeData.event

  refresh(): void {
    this._onDidChangeTreeData.fire()
  }

  getTreeItem(element: AuditTreeItem): vscode.TreeItem {
    return element
  }

  getChildren(element?: AuditTreeItem): AuditTreeItem[] {
    if (element) return element.children
    const state = loadLocalBrainState()
    if (!state) {
      return [new AuditTreeItem('No active Action Plan', vscode.TreeItemCollapsibleState.None, [], 'Run br.ai.n: Generate Plan', 'sparkle')]
    }

    const header = new AuditTreeItem(
      `${state.project_name} (${state.lifecycle})`,
      vscode.TreeItemCollapsibleState.None,
      [],
      state.goal.slice(0, 60),
      'circuit-board',
    )

    const stepIcon: Record<string, string> = {
      completed: 'pass-filled',
      in_progress: 'sync~spin',
      paused: 'debug-pause',
      failed: 'error',
      pending: 'circle-outline',
      skipped: 'debug-step-over',
    }

    const steps = (state.steps || []).map((s) => {
      const details: AuditTreeItem[] = [
        new AuditTreeItem(s.description, vscode.TreeItemCollapsibleState.None, [], `Phase ${s.phase}`, 'note'),
      ]
      if (s.last_error) {
        details.push(new AuditTreeItem(`Error: ${s.last_error}`, vscode.TreeItemCollapsibleState.None, [], 'blocker', 'error'))
      }
      return new AuditTreeItem(
        `Phase ${s.phase}: ${s.title}`,
        vscode.TreeItemCollapsibleState.Collapsed,
        details,
        s.checkpoint_after ? `${s.status} · checkpoint` : s.status,
        stepIcon[s.status] || 'circle-outline',
      )
    })

    return [header, ...steps]
  }
}

export function activate(context: vscode.ExtensionContext): void {
  const auditProvider = new ComponentAuditProvider()
  const stepsProvider = new ActionPlanProvider()

  vscode.window.registerTreeDataProvider('brain.auditView', auditProvider)
  vscode.window.registerTreeDataProvider('brain.stepsView', stepsProvider)

  const statusBar = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Left, 50)
  statusBar.command = 'brain.refresh'
  statusBar.show()
  context.subscriptions.push(statusBar)

  const updateStatusBar = async () => {
    const local = loadLocalBrainState()
    try {
      const st = await apiRequest<{ status?: string; desktop_status?: string }>('/api/v1/control/status')
      const nodeState = st.desktop_status || st.status || 'online'
      statusBar.text = local
        ? `$(circuit-board) br.ai.n: ${nodeState} · ${local.project_name} (${local.lifecycle})`
        : `$(circuit-board) br.ai.n: ${nodeState}`
    } catch {
      statusBar.text = local
        ? `$(circuit-board) br.ai.n: offline · ${local.project_name} (${local.lifecycle})`
        : '$(circuit-board) br.ai.n: offline'
    }
  }

  const refreshAll = () => {
    auditProvider.refresh()
    stepsProvider.refresh()
    void updateStatusBar()
  }

  // Watch .brain/state.json live so audit/step trees update automatically as builds progress
  const watcher = vscode.workspace.createFileSystemWatcher('**/.brain/state.json')
  watcher.onDidChange(refreshAll)
  watcher.onDidCreate(refreshAll)
  watcher.onDidDelete(refreshAll)
  context.subscriptions.push(watcher)

  const projectNameOrPrompt = async (): Promise<string | undefined> => {
    const local = loadLocalBrainState()
    if (local?.project_name) return local.project_name
    const folder = getWorkspaceRoot()
    return vscode.window.showInputBox({
      prompt: 'br.ai.n Project Name',
      value: folder ? path.basename(folder) : '',
    })
  }

  context.subscriptions.push(
    vscode.commands.registerCommand('brain.refresh', refreshAll),

    vscode.commands.registerCommand('brain.generatePlan', async () => {
      const name = await projectNameOrPrompt()
      if (!name) return
      const goal = await vscode.window.showInputBox({ prompt: `Goal for '${name}'` })
      if (!goal) return
      try {
        await apiRequest(`/api/v1/control/projects/${encodeURIComponent(name)}/plan`, 'POST', { goal })
        vscode.window.showInformationMessage(`br.ai.n: Action Plan generated for ${name}.`)
        refreshAll()
      } catch (e) {
        vscode.window.showErrorMessage(`br.ai.n plan failed: ${(e as Error).message}`)
      }
    }),

    vscode.commands.registerCommand('brain.approveOrResume', async () => {
      const name = await projectNameOrPrompt()
      if (!name) return
      const local = loadLocalBrainState()
      const endpoint =
        local?.lifecycle === 'awaiting_plan_approval'
          ? `/api/v1/control/projects/${encodeURIComponent(name)}/approve`
          : `/api/v1/control/projects/${encodeURIComponent(name)}/resume`
      try {
        await apiRequest(endpoint, 'POST', { run_all: false })
        vscode.window.showInformationMessage(`br.ai.n: Resumed ${name}.`)
        refreshAll()
      } catch (e) {
        vscode.window.showErrorMessage(`br.ai.n failed: ${(e as Error).message}`)
      }
    }),

    vscode.commands.registerCommand('brain.pauseBuild', async () => {
      const name = await projectNameOrPrompt()
      if (!name) return
      try {
        await apiRequest(`/api/v1/control/projects/${encodeURIComponent(name)}/pause`, 'POST')
        vscode.window.showInformationMessage(`br.ai.n: Pause requested for ${name}.`)
        refreshAll()
      } catch (e) {
        vscode.window.showErrorMessage(`br.ai.n pause failed: ${(e as Error).message}`)
      }
    }),

    vscode.commands.registerCommand('brain.redirectBuild', async () => {
      const name = await projectNameOrPrompt()
      if (!name) return
      const instruction = await vscode.window.showInputBox({ prompt: 'Steering / redirect instruction' })
      if (!instruction) return
      try {
        await apiRequest(`/api/v1/control/projects/${encodeURIComponent(name)}/redirect`, 'POST', { instruction })
        vscode.window.showInformationMessage(`br.ai.n: Redirected ${name}.`)
        refreshAll()
      } catch (e) {
        vscode.window.showErrorMessage(`br.ai.n redirect failed: ${(e as Error).message}`)
      }
    }),

    vscode.commands.registerCommand('brain.runTests', async () => {
      const name = await projectNameOrPrompt()
      if (!name) return
      try {
        const res = await apiRequest<{ passed: boolean; command: string }>(`/api/v1/control/projects/${encodeURIComponent(name)}/test`, 'POST')
        vscode.window.showInformationMessage(`br.ai.n tests (${res.command}): ${res.passed ? 'PASSED' : 'FAILED'}`)
      } catch (e) {
        vscode.window.showErrorMessage(`br.ai.n test error: ${(e as Error).message}`)
      }
    }),

    vscode.commands.registerCommand('brain.escalateBlocker', async () => {
      const problem = await vscode.window.showInputBox({ prompt: 'Describe blocker to escalate to paid model' })
      if (!problem) return
      try {
        const res = await apiRequest<{ escalated: boolean; guidance?: string; reason?: string }>('/api/v1/control/escalate', 'POST', {
          problem,
          force: true,
        })
        if (res.escalated && res.guidance) {
          const doc = await vscode.workspace.openTextDocument({ content: res.guidance, language: 'markdown' })
          await vscode.window.showTextDocument(doc)
        } else {
          vscode.window.showWarningMessage(`Escalation skipped: ${res.reason}`)
        }
      } catch (e) {
        vscode.window.showErrorMessage(`Escalation error: ${(e as Error).message}`)
      }
    }),

    vscode.commands.registerCommand('brain.promoteProject', async () => {
      const name = await projectNameOrPrompt()
      if (!name) return
      try {
        const res = await apiRequest<{ exported_path: string }>(`/api/v1/control/projects/${encodeURIComponent(name)}/promote`, 'POST', {})
        vscode.window.showInformationMessage(`br.ai.n: Promoted ${name} -> ${res.exported_path}`)
        refreshAll()
      } catch (e) {
        vscode.window.showErrorMessage(`Promote failed: ${(e as Error).message}`)
      }
    }),
  )

  refreshAll()
}

export function deactivate(): void {
  // No cleanup required
}
