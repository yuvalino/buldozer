"""MCP server for buldozer: lets an AI client drive the editor viewer.

* :mod:`buldozer.mcp.tools` - the tools as plain functions (usable without MCP);
* :mod:`buldozer.mcp.workspace` - per-session state: work drive, terrains, viewer instances;
* :mod:`buldozer.mcp.server` - the stdio server (``buldozer-mcp`` / ``python -m buldozer.mcp``).
"""
from .results import Reply
from .workspace import Workspace, WorkspaceError

__all__ = ["Reply", "Workspace", "WorkspaceError"]
