"""Modular Control API package (`/api/v1/control/*`) composed from focused domain sub-routers."""

from __future__ import annotations

from fastapi import APIRouter

from cortex.nerves.control.host import (
    control_config,
    control_events,
    control_hardware_scan,
    control_host_gui_start,
    control_host_gui_status,
    control_host_gui_stop,
    control_host_shutdown,
    control_patch_config,
    control_status,
    control_sync_snapshot,
)
from cortex.nerves.control.host import router as host_router
from cortex.nerves.control.kb import (
    control_kb_delete_entry,
    control_kb_ingest_directory,
    control_kb_ingest_file,
    control_kb_ingest_url,
    control_kb_list_or_search,
    control_kb_merge,
    control_kb_openwebui_export,
    control_kb_openwebui_import,
    control_kb_put_entry,
)
from cortex.nerves.control.kb import router as kb_router
from cortex.nerves.control.owui import (
    control_owui_get_chat,
    control_owui_list_chats,
    control_owui_send_chat,
    control_owui_status,
)
from cortex.nerves.control.owui import router as owui_router
from cortex.nerves.control.projects import (
    control_adopt_workspace,
    control_approve_plan,
    control_generate_plan,
    control_list_projects,
    control_modify_plan,
    control_pause_build,
    control_project_state,
    control_promote_project,
    control_redirect_build,
    control_resume_build,
    control_test_project,
)
from cortex.nerves.control.projects import router as projects_router
from cortex.nerves.control.routing import (
    control_clear_secret,
    control_escalate,
    control_get_routing,
    control_patch_routing,
    control_provider_models,
    control_set_secret,
    control_spend,
    control_sync_all_providers,
)
from cortex.nerves.control.routing import router as routing_router
from cortex.nerves.control.swarm import (
    control_swarm_activity,
    control_swarm_events,
)
from cortex.nerves.control.swarm import router as swarm_router

router = APIRouter(prefix="/api/v1/control", tags=["control"])
router.include_router(host_router)
router.include_router(routing_router)
router.include_router(projects_router)
router.include_router(kb_router)
router.include_router(owui_router)
router.include_router(swarm_router)

__all__ = [
    "control_adopt_workspace",
    "control_approve_plan",
    "control_clear_secret",
    "control_config",
    "control_escalate",
    "control_events",
    "control_generate_plan",
    "control_get_routing",
    "control_hardware_scan",
    "control_host_gui_start",
    "control_host_gui_status",
    "control_host_gui_stop",
    "control_host_shutdown",
    "control_kb_delete_entry",
    "control_kb_ingest_directory",
    "control_kb_ingest_file",
    "control_kb_ingest_url",
    "control_kb_list_or_search",
    "control_kb_merge",
    "control_kb_openwebui_export",
    "control_kb_openwebui_import",
    "control_kb_put_entry",
    "control_list_projects",
    "control_modify_plan",
    "control_owui_get_chat",
    "control_owui_list_chats",
    "control_owui_send_chat",
    "control_owui_status",
    "control_patch_config",
    "control_patch_routing",
    "control_pause_build",
    "control_project_state",
    "control_promote_project",
    "control_provider_models",
    "control_redirect_build",
    "control_resume_build",
    "control_set_secret",
    "control_spend",
    "control_status",
    "control_swarm_activity",
    "control_swarm_events",
    "control_sync_all_providers",
    "control_sync_snapshot",
    "control_test_project",
    "router",
]
