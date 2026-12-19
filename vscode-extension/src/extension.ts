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

interface ChatMessage {
  role: 'user' | 'assistant'
  content: string
}

function getApiUrl(): string {
  return vscode.workspace.getConfiguration('brain').get<string>('apiUrl', 'http://localhost:8000').replace(/\/+$/, '')
}

function getWorkspaceRoot(): string | undefined {
  return vscode.workspace.workspaceFolders?.[0]?.uri.fsPath
}

function getActiveRelativeFile(): string {
  const root = getWorkspaceRoot()
  const active = vscode.window.activeTextEditor?.document.uri.fsPath
  if (!root || !active) return ''
  const rel = path.relative(root, active)
  return rel.startsWith('..') ? '' : rel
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
    commandOverride?: vscode.Command,
  ) {
    super(label, collapsible)
    this.description = description
    if (iconId) {
      this.iconPath = new vscode.ThemeIcon(iconId)
    }
    if (commandOverride) {
      this.command = commandOverride
    } else if (filePath) {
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
      return [
        new AuditTreeItem(
          'Workspace not yet tracked by br.ai.n',
          vscode.TreeItemCollapsibleState.None,
          [],
          'Click to Adopt & Scan',
          'folder-active',
          undefined,
          { command: 'brain.adoptWorkspace', title: 'Adopt Current Workspace' },
        ),
      ]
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
      return [
        new AuditTreeItem(
          'No audited components yet',
          vscode.TreeItemCollapsibleState.None,
          [],
          'Click to scan files',
          'folder-active',
          undefined,
          { command: 'brain.adoptWorkspace', title: 'Scan Workspace' },
        ),
      ]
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
    if (!state || (state.steps || []).length === 0) {
      return [
        new AuditTreeItem(
          'No active Action Plan',
          vscode.TreeItemCollapsibleState.None,
          [],
          'Click to Generate Plan',
          'sparkle',
          undefined,
          { command: 'brain.generatePlan', title: 'Generate Action Plan' },
        ),
      ]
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

class ProjectChatViewProvider implements vscode.WebviewViewProvider {
  private _view?: vscode.WebviewView
  private _messages: ChatMessage[] = []
  private _chatId = ''
  private _owuiUrl = ''

  constructor(private readonly _onRefreshAll: () => void) {}

  resolveWebviewView(webviewView: vscode.WebviewView): void {
    this._view = webviewView
    webviewView.webview.options = { enableScripts: true }
    webviewView.webview.html = this._buildHtml()

    webviewView.webview.onDidReceiveMessage(async (msg: Record<string, unknown>) => {
      const type = String(msg.type || '')
      if (type === 'init') {
        await this._hydrate()
      } else if (type === 'newChat') {
        this._chatId = ''
        this._owuiUrl = ''
        this._messages = []
        this._post({ type: 'history', messages: [], chatId: '', owuiUrl: '' })
      } else if (type === 'selectChat') {
        const cid = String(msg.chatId || '')
        if (!cid) {
          this._chatId = ''
          this._owuiUrl = ''
          this._messages = []
          this._post({ type: 'history', messages: [], chatId: '', owuiUrl: '' })
          return
        }
        try {
          const doc = await apiRequest<{ id: string; messages: ChatMessage[]; openwebui_url: string }>(
            `/api/v1/control/owui/chats/${encodeURIComponent(cid)}`,
          )
          this._chatId = doc.id
          this._owuiUrl = doc.openwebui_url || ''
          this._messages = (doc.messages || []).filter((m) => m.role === 'user' || m.role === 'assistant')
          this._post({ type: 'history', messages: this._messages, chatId: this._chatId, owuiUrl: this._owuiUrl })
        } catch (e) {
          this._post({ type: 'error', error: (e as Error).message })
        }
      } else if (type === 'openExternal' && typeof msg.url === 'string' && msg.url) {
        await vscode.env.openExternal(vscode.Uri.parse(msg.url))
      } else if (type === 'adopt') {
        await vscode.commands.executeCommand('brain.adoptWorkspace')
        this._onRefreshAll()
      } else if (type === 'generatePlan') {
        await vscode.commands.executeCommand('brain.generatePlan')
        this._onRefreshAll()
      } else if (type === 'send') {
        const text = String(msg.text || '').trim()
        const model = String(msg.model || 'Bob')
        const includeContext = Boolean(msg.includeContext)
        if (!text) return

        this._messages.push({ role: 'user', content: text })
        this._post({ type: 'history', messages: this._messages, chatId: this._chatId, owuiUrl: this._owuiUrl, busy: true })

        try {
          const wsRoot = includeContext ? (getWorkspaceRoot() || '') : ''
          const activeFile = includeContext ? getActiveRelativeFile() : ''
          const res = await apiRequest<{
            synced_openwebui: boolean
            chat_id: string
            reply: string
            openwebui_url: string
          }>('/api/v1/control/owui/chat', 'POST', {
            message: text,
            model,
            chat_id: this._chatId || undefined,
            workspace_path: wsRoot || undefined,
            active_file: activeFile || undefined,
            history: this._messages.slice(0, -1),
          })
          if (res.chat_id) this._chatId = res.chat_id
          if (res.openwebui_url) this._owuiUrl = res.openwebui_url
          this._messages.push({ role: 'assistant', content: res.reply })
          this._post({
            type: 'history',
            messages: this._messages,
            chatId: this._chatId,
            owuiUrl: this._owuiUrl,
            synced: res.synced_openwebui,
            busy: false,
          })
          if (res.synced_openwebui) {
            await this._hydrateChatsOnly()
          }
        } catch (e) {
          this._messages.push({ role: 'assistant', content: `Error: ${(e as Error).message}` })
          this._post({ type: 'history', messages: this._messages, chatId: this._chatId, owuiUrl: this._owuiUrl, busy: false })
        }
      }
    })
  }

  private _post(payload: Record<string, unknown>): void {
    void this._view?.webview.postMessage(payload)
  }

  private async _hydrateChatsOnly(): Promise<void> {
    try {
      const owui = await apiRequest<{ configured: boolean; openwebui_url: string; chats: Array<{ id: string; title: string }> }>(
        '/api/v1/control/owui/chats?limit=15',
      )
      this._post({ type: 'owuiChats', configured: owui.configured, baseUrl: owui.openwebui_url, chats: owui.chats || [] })
    } catch {
      // ignore
    }
  }

  private async _hydrate(): Promise<void> {
    let models = ['Bob']
    try {
      const mRes = await apiRequest<{ data?: Array<{ id: string }> }>('/v1/models')
      const ids = (mRes.data || []).map((m) => m.id).filter(Boolean)
      if (ids.length > 0) models = ids
    } catch {
      // offline fallback
    }
    this._post({
      type: 'initData',
      models,
      workspaceName: getWorkspaceRoot() ? path.basename(getWorkspaceRoot()!) : '(no folder open)',
      messages: this._messages,
      chatId: this._chatId,
      owuiUrl: this._owuiUrl,
    })
    await this._hydrateChatsOnly()
  }

  private _buildHtml(): string {
    return `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<style>
  body { font-family: var(--vscode-font-family); font-size: 12px; color: var(--vscode-foreground); padding: 8px; margin: 0; display: flex; flex-direction: column; height: 100vh; box-sizing: border-box; gap: 6px; }
  .row { display: flex; gap: 4px; align-items: center; }
  select, input, textarea { background: var(--vscode-input-background); color: var(--vscode-input-foreground); border: 1px solid var(--vscode-input-border, #334155); border-radius: 4px; padding: 4px 6px; font-family: inherit; font-size: 11px; }
  select { flex: 1; min-width: 0; }
  button { background: var(--vscode-button-background); color: var(--vscode-button-foreground); border: none; border-radius: 4px; padding: 4px 8px; cursor: pointer; font-size: 11px; }
  button.secondary { background: var(--vscode-button-secondaryBackground); color: var(--vscode-button-secondaryForeground); }
  button:disabled { opacity: 0.5; cursor: default; }
  .badge { font-size: 10px; opacity: 0.85; padding: 2px 6px; border-radius: 99px; background: var(--vscode-badge-background); color: var(--vscode-badge-foreground); }
  #log { flex: 1; overflow-y: auto; display: flex; flex-direction: column; gap: 6px; padding: 4px 0; }
  .msg { padding: 6px 8px; border-radius: 6px; white-space: pre-wrap; word-break: break-word; line-height: 1.4; }
  .msg.user { background: var(--vscode-editor-selectionBackground, rgba(56,189,248,0.18)); align-self: flex-end; max-width: 92%; }
  .msg.assistant { background: var(--vscode-sideBarSectionHeader-background, rgba(148,163,184,0.12)); align-self: flex-start; max-width: 96%; }
  .hint { font-size: 11px; opacity: 0.7; }
  textarea { width: 100%; box-sizing: border-box; resize: vertical; min-height: 48px; }
</style>
</head>
<body>
  <div class="row" style="justify-content: space-between;">
    <span id="syncBadge" class="badge">Checking Open WebUI...</span>
    <div class="row">
      <button id="openOwuiBtn" class="secondary" style="display:none;">Open in WebUI</button>
      <button id="newBtn" class="secondary">New</button>
    </div>
  </div>

  <div class="row">
    <select id="modelSel"><option value="Bob">Bob</option></select>
    <select id="chatSel"><option value="">New Chat Thread</option></select>
  </div>

  <div class="row" style="justify-content: space-between;">
    <label style="display:flex;align-items:center;gap:4px;font-size:11px;cursor:pointer;">
      <input type="checkbox" id="ctxChk" checked /> Include repo &amp; open file
    </label>
    <div class="row">
      <button id="adoptBtn" class="secondary">Adopt</button>
      <button id="planBtn" class="secondary">Plan</button>
    </div>
  </div>

  <div id="log"><div class="hint">Discuss this project here — when OPENWEBUI_API_KEY is set, this thread syncs live with Open WebUI &amp; Telegram.</div></div>

  <textarea id="input" placeholder="Ask about this project, architecture, bugs, or next steps... (Ctrl+Enter to send)"></textarea>
  <button id="sendBtn">Send</button>

<script>
  const vscode = acquireVsCodeApi();
  const modelSel = document.getElementById('modelSel');
  const chatSel = document.getElementById('chatSel');
  const syncBadge = document.getElementById('syncBadge');
  const openOwuiBtn = document.getElementById('openOwuiBtn');
  const logEl = document.getElementById('log');
  const inputEl = document.getElementById('input');
  const sendBtn = document.getElementById('sendBtn');
  const ctxChk = document.getElementById('ctxChk');
  let activeOwuiUrl = '';

  function renderMessages(msgs, busy) {
    logEl.innerHTML = '';
    if (!msgs || msgs.length === 0) {
      const d = document.createElement('div');
      d.className = 'hint';
      d.textContent = 'Start discussing this project. Threads sync to Open WebUI when OPENWEBUI_API_KEY is configured.';
      logEl.appendChild(d);
    } else {
      for (const m of msgs) {
        const d = document.createElement('div');
        d.className = 'msg ' + m.role;
        d.textContent = m.content;
        logEl.appendChild(d);
      }
    }
    if (busy) {
      const d = document.createElement('div');
      d.className = 'hint';
      d.textContent = 'Thinking...';
      logEl.appendChild(d);
    }
    logEl.scrollTop = logEl.scrollHeight;
    sendBtn.disabled = !!busy;
  }

  function send() {
    const text = inputEl.value.trim();
    if (!text) return;
    inputEl.value = '';
    vscode.postMessage({ type: 'send', text, model: modelSel.value, includeContext: ctxChk.checked });
  }

  sendBtn.onclick = send;
  inputEl.addEventListener('keydown', (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') send();
  });
  document.getElementById('newBtn').onclick = () => vscode.postMessage({ type: 'newChat' });
  document.getElementById('adoptBtn').onclick = () => vscode.postMessage({ type: 'adopt' });
  document.getElementById('planBtn').onclick = () => vscode.postMessage({ type: 'generatePlan' });
  chatSel.onchange = () => vscode.postMessage({ type: 'selectChat', chatId: chatSel.value });
  openOwuiBtn.onclick = () => { if (activeOwuiUrl) vscode.postMessage({ type: 'openExternal', url: activeOwuiUrl }); };

  window.addEventListener('message', (event) => {
    const m = event.data || {};
    if (m.type === 'initData') {
      modelSel.innerHTML = '';
      for (const id of (m.models || ['Bob'])) {
        const o = document.createElement('option');
        o.value = id; o.textContent = id;
        modelSel.appendChild(o);
      }
      renderMessages(m.messages || [], false);
    } else if (m.type === 'owuiChats') {
      syncBadge.textContent = m.configured ? 'Open WebUI Sync: ON' : 'Direct Mode (no OWUI key)';
      const prev = chatSel.value;
      chatSel.innerHTML = '<option value="">New Chat Thread</option>';
      for (const c of (m.chats || [])) {
        const o = document.createElement('option');
        o.value = c.id; o.textContent = c.title;
        chatSel.appendChild(o);
      }
      if (prev) chatSel.value = prev;
    } else if (m.type === 'history') {
      activeOwuiUrl = m.owuiUrl || '';
      openOwuiBtn.style.display = activeOwuiUrl ? 'inline-block' : 'none';
      if (m.chatId) chatSel.value = m.chatId;
      renderMessages(m.messages || [], !!m.busy);
    } else if (m.type === 'error') {
      const d = document.createElement('div');
      d.className = 'hint';
      d.textContent = 'Error: ' + m.error;
      logEl.appendChild(d);
    }
  });

  vscode.postMessage({ type: 'init' });
</script>
</body>
</html>`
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

  const chatProvider = new ProjectChatViewProvider(refreshAll)
  context.subscriptions.push(
    vscode.window.registerWebviewViewProvider('brain.chatView', chatProvider, {
      webviewOptions: { retainContextWhenHidden: true },
    }),
  )

  const watcher = vscode.workspace.createFileSystemWatcher('**/.brain/state.json')
  watcher.onDidChange(refreshAll)
  watcher.onDidCreate(refreshAll)
  watcher.onDidDelete(refreshAll)
  context.subscriptions.push(watcher)

  const ensureWorkspaceAdopted = async (): Promise<string | undefined> => {
    const local = loadLocalBrainState()
    if (local?.project_name) return local.project_name
    const root = getWorkspaceRoot()
    if (!root) {
      return vscode.window.showInputBox({ prompt: 'br.ai.n Project Name' })
    }
    try {
      const adopted = await apiRequest<ProjectBuildState>('/api/v1/control/projects/adopt', 'POST', { path: root })
      refreshAll()
      return adopted.project_name
    } catch {
      return path.basename(root)
    }
  }

  context.subscriptions.push(
    vscode.commands.registerCommand('brain.refresh', refreshAll),

    vscode.commands.registerCommand('brain.adoptWorkspace', async () => {
      const root = getWorkspaceRoot()
      if (!root) {
        vscode.window.showWarningMessage('Open a local folder in VS Code first.')
        return
      }
      try {
        const res = await apiRequest<ProjectBuildState>('/api/v1/control/projects/adopt', 'POST', { path: root })
        const count = Object.keys(res.components || {}).length
        vscode.window.showInformationMessage(`br.ai.n adopted '${res.project_name}' (${count} files indexed in .brain/state.json).`)
        refreshAll()
      } catch (e) {
        vscode.window.showErrorMessage(`Adopt failed: ${(e as Error).message}`)
      }
    }),

    vscode.commands.registerCommand('brain.generatePlan', async () => {
      const name = await ensureWorkspaceAdopted()
      if (!name) return
      const goal = await vscode.window.showInputBox({ prompt: `Goal / Action Plan for '${name}'` })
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
      const name = await ensureWorkspaceAdopted()
      if (!name) return
      const local = loadLocalBrainState()
      const endpoint =
        local?.lifecycle === 'awaiting_plan_approval'
          ? `/api/v1/control/projects/${encodeURIComponent(name)}/approve`
          : `/api/v1/control/projects/${encodeURIComponent(name)}/resume`
      try {
        await apiRequest(endpoint, 'POST', { run_all: false })
        vscode.window.showInformationMessage(`br.ai.n: Started/Resumed ${name}.`)
        refreshAll()
      } catch (e) {
        vscode.window.showErrorMessage(`br.ai.n failed: ${(e as Error).message}`)
      }
    }),

    vscode.commands.registerCommand('brain.pauseBuild', async () => {
      const name = await ensureWorkspaceAdopted()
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
      const name = await ensureWorkspaceAdopted()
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
      const name = await ensureWorkspaceAdopted()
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
      const name = await ensureWorkspaceAdopted()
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
