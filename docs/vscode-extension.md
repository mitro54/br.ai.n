# VS Code Extension Setup & Usage Guide

The `br.ai.n` VS Code extension (`vscode-extension/`) gives you a dedicated Activity Bar sidebar to inspect which components of a project are verified/audited versus needing work, watch `.brain/state.json` live as builds progress, and trigger build automations directly from VS Code.

---

## 1. Build the Extension

From the `br.ai.n` repository root:

```bash
cd vscode-extension
npm install
npm run compile
```

This compiles TypeScript sources into `vscode-extension/out/extension.js`.

---

## 2. Install or Run in VS Code

You have two options:

### Option A - Install Permanently via `.vsix` (Recommended)
Package and install the extension into your regular VS Code installation:

```bash
cd vscode-extension
npx --yes @vscode/vsce package --allow-missing-repository
code --install-extension brain-cortex-vscode-2.0.0.vsix
```

Reload VS Code (`Ctrl+Shift+P` -> `Developer: Reload Window`).

### Option B - Quick Test Without Installing (Extension Development Host)
1. Open the `vscode-extension/` folder in VS Code.
2. Press **`F5`** to launch an Extension Development Host window with the extension loaded.
3. In that new window, open any project folder (for example, a project inside `projects/<name>`).

---

## 3. Configure the Server URL

Open VS Code Settings (`Ctrl+,`), search for **`brain.apiUrl`**, and point it to either your Desktop Orchestrator or Raspberry Pi Router:

- **Local Desktop:** `http://localhost:8000` (default)
- **Via Raspberry Pi Router:** `http://<pi-ip>:8001`
- **Remote Desktop (LAN/Tailscale):** `http://<desktop-ip>:8000`

---

## 4. How to Use the Extension

Open a project folder in VS Code and click the **circuit-board icon (`br.ai.n Cortex`)** in the left Activity Bar.

### Sidebar Panels
1. **Project Chat (Open WebUI Sync) (`brain.chatView`)**
   - Discuss any open project directly inside VS Code with automatic repo file tree, symbol skeleton, and currently open editor file context.
   - Select any model (`Bob`, local Qwen4/Ollama/GGUFs, or enabled paid providers).
   - When `OPENWEBUI_API_KEY` is configured in Desktop `.env` (pointing `OPENWEBUI_URL` to your Open WebUI instance), every thread syncs live into Open WebUI's sidebar (and can be continued on your phone via Telegram `/chats`!).

2. **Component Audit & Verification (`brain.auditView`)**
   - Reads `.brain/state.json` from the open workspace and updates live via a file watcher whenever files change.
   - On any random git repo not yet tracked by `br.ai.n`, click **Adopt & Scan** (`br.ai.n: Adopt Current Workspace & Scan Files`) to index existing files in place (`pending`) without touching any source code.
   - Displays every tracked component with its status icon:
     - `verified_audited` - Tests passed and audit complete
     - `tests_passing` - Tests passing, awaiting final audit
     - `needs_work` / `blocked` - Expand the item to read the exact failure reasons
     - `pending` - Not yet executed/audited
   - **Click any file** to jump straight to it in the editor.

3. **Action Plan & Automations (`brain.stepsView`)**
   - Shows the project's lifecycle status (`awaiting_plan_approval`, `running`, `checkpoint_paused`, `paused`, `failed`, `completed`) and every Phase/Step.
   - Expand any step to inspect its description, checkpoint marker, or last blocker error.
   - Toolbar buttons at the top of the panel let you **Approve/Resume**, **Pause**, and **Redirect** with one click.

### Status Bar Indicator
The bottom-left status bar shows live node connectivity and project state (e.g. `br.ai.n: online_idle · my-app (checkpoint_paused)`). Click it anytime to refresh.

### Command Palette Actions (`Ctrl+Shift+P`)
| Command | Action |
| :--- | :--- |
| `br.ai.n: Refresh Project State` | Reload `.brain/state.json` and poll node status |
| `br.ai.n: Generate / Update Action Plan` | Create an editable phased Action Plan for the workspace |
| `br.ai.n: Approve Checkpoint / Resume Build` | Approve a pending plan or resume from a pause/checkpoint |
| `br.ai.n: Pause Active Build` | Request a clean pause after the current step |
| `br.ai.n: Redirect / Steer Build` | Send a steering instruction to change direction mid-build |
| `br.ai.n: Run Out-of-Isolation Tests` | Run the project's verification command (`uv run pytest`, etc.) |
| `br.ai.n: Escalate Blocker to Paid Model` | Send a blocker description to the configured paid provider and open the fix plan in a Markdown tab |
| `br.ai.n: Promote Project to Main PC` | Export the verified project to the configured host export directory |
