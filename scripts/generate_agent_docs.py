"""Generate agent-optimized artifacts: `llms.txt` and live Pydantic v2 JSON Schemas.

Usage:
    uv run python scripts/generate_agent_docs.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from cortex import __version__
from cortex.cerebellum.state import ProjectBuildState
from cortex.prefrontal.app import app
from cortex.prefrontal.config import BrainConfig


def generate() -> dict[str, Path]:
    schemas_dir = REPO_ROOT / "docs" / "schemas"
    schemas_dir.mkdir(parents=True, exist_ok=True)

    brain_schema_path = schemas_dir / "brain_config.schema.json"
    brain_schema_path.write_text(
        json.dumps(BrainConfig.model_json_schema(), indent=2) + "\n",
        encoding="utf-8",
    )

    state_schema_path = schemas_dir / "project_state.schema.json"
    state_schema_path.write_text(
        json.dumps(ProjectBuildState.model_json_schema(), indent=2) + "\n",
        encoding="utf-8",
    )

    openapi_paths = sorted(app.openapi().get("paths", {}).items())
    endpoint_lines = [
        f"- `{', '.join(m.upper() for m in methods)} {path}`"
        for path, methods in openapi_paths
    ]

    llms_txt = "\n".join([
        f"# br.ai.n ({__version__}) — LLM / Agent Context Index",
        "",
        "> Modular local and hybrid AI orchestration system (`cortex/`).",
        "> Desktop is the source of truth (`brain.toml`); all secrets live strictly in `.env`.",
        "",
        "## Core Entrypoints & Specs",
        "- [AGENTS.md](AGENTS.md): Concise agent architecture guide, invariants & test commands",
        "- [brain.toml](brain.toml): Unified non-secret configuration",
        "- [docs/schemas/brain_config.schema.json](docs/schemas/brain_config.schema.json): JSON Schema for `brain.toml`",
        "- [docs/schemas/project_state.schema.json](docs/schemas/project_state.schema.json): JSON Schema for `.brain/state.json`",
        "",
        "## Documentation Pages",
        "- [docs/index.md](docs/index.md): System overview",
        "- [docs/architecture.md](docs/architecture.md): Neuroanatomical module boundaries (`cortex/`)",
        "- [docs/control-plane-api.md](docs/control-plane-api.md): REST & SSE Control Plane API",
        "- [docs/routing-and-paid.md](docs/routing-and-paid.md): Local/Auto-Escalate/Paid routing & budgets",
        "- [docs/builds-and-swarms.md](docs/builds-and-swarms.md): Action Plans, checkpoints, pause/redirect & swarms",
        "- [docs/knowledge-base.md](docs/knowledge-base.md): Unified `kb/`, FTS5, Open WebUI sync & merge",
        "- [docs/interfaces.md](docs/interfaces.md): Open WebUI, Dashboard, Telegram & VS Code",
        "- [docs/telegram-setup.md](docs/telegram-setup.md): Pi-hosted Telegram Bot setup & commands",
        "- [docs/vscode-extension.md](docs/vscode-extension.md): VS Code Extension setup & usage",
        "- [docs/installation-and-testing.md](docs/installation-and-testing.md): Installer profiles & isolated E2E tests",
        "",
        "## Live HTTP Endpoints",
        *endpoint_lines,
        "",
    ])

    llms_path = REPO_ROOT / "llms.txt"
    llms_path.write_text(llms_txt, encoding="utf-8")

    return {
        "llms_txt": llms_path,
        "brain_config_schema": brain_schema_path,
        "project_state_schema": state_schema_path,
    }


if __name__ == "__main__":
    written = generate()
    for name, p in written.items():
        print(f"Generated {name}: {p.relative_to(REPO_ROOT)}")
