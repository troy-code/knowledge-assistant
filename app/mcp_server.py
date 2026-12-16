"""MCP front end over the shared governed path in app/service.py (stdio transport).

Usage (MCP clients launch this; it works from any working directory):
    KA_USER_ID=analyst_user /abs/path/.venv/bin/python /abs/path/app/mcp_server.py

Identity comes only from the KA_USER_ID environment variable; the role is
looked up in the database. Every tool call writes one audit_log row with
channel "mcp". stdout carries the MCP protocol, so this module never prints:
all diagnostics go to stderr through logging.
"""

import contextlib
import logging
import os
import pathlib
import sys

# MCP clients run this file as a script, possibly from "/", which puts app/ (not
# the project root) at sys.path[0]. Swap in the project root so `from app import
# ...` resolves. All data paths are already absolute (see app/db.py, app/ingest.py).
if __package__ in (None, ""):
    sys.path[0] = str(pathlib.Path(__file__).resolve().parent.parent)

# Imports (chromadb in particular) must not write to stdout before the protocol
# starts; send any stray Python-level output to stderr instead.
with contextlib.redirect_stdout(sys.stderr):
    from typing import Annotated

    from mcp.server import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError
    from mcp.types import ToolAnnotations
    from pydantic import BaseModel, Field

    from app import service

logger = logging.getLogger(__name__)

USER_ID_ENV = "KA_USER_ID"
CHANNEL = "mcp"
MAX_TOP_K = 20

mcp = MCPServer(
    "knowledge-assistant",
    instructions=(
        "Search the data team handbook. Results are limited to the documents the "
        "configured user's role may see; cite filename and source_url when answering."
    ),
)


class DocumentChunk(BaseModel):
    text: str
    filename: str
    heading: str
    source_url: str
    classification: str


class DocumentInfo(BaseModel):
    filename: str
    title: str
    source_url: str
    topic: str
    classification: str


def _user_id() -> str | None:
    """Read the caller's identity at call time (never from tool arguments)."""
    return os.environ.get(USER_ID_ENV)


def _tool_error(exc: service.ServiceError, user_id: str | None) -> ToolError:
    """Translate a service error into a ToolError the model can read."""
    if isinstance(exc, service.UnauthorizedError):
        if not user_id:
            return ToolError(
                f"Unauthorized: the {USER_ID_ENV} environment variable is not set. "
                f"Set {USER_ID_ENV} to a known user_id in this MCP server's configuration."
            )
        return ToolError(
            f"Unauthorized: unknown user {user_id!r} (from {USER_ID_ENV}). "
            f"Set {USER_ID_ENV} to a known user_id in this MCP server's configuration."
        )
    return ToolError(exc.detail)


@mcp.tool(annotations=ToolAnnotations(read_only_hint=True))
def search_documents(
    query: Annotated[str, Field(description="What to search the handbook for.")],
    top_k: Annotated[
        int, Field(ge=1, le=MAX_TOP_K, description="Maximum number of chunks to return.")
    ] = 5,
) -> list[DocumentChunk]:
    """Search handbook chunks the current user's role may see, most relevant first."""
    user_id = _user_id()
    try:
        result = service.search(user_id, query, top_k, channel=CHANNEL)
    except service.ServiceError as exc:
        raise _tool_error(exc, user_id) from exc
    return [
        DocumentChunk(
            text=chunk["text"],
            filename=chunk["filename"],
            heading=chunk["heading"],
            source_url=chunk["source_url"],
            classification=chunk["classification"],
        )
        for chunk in result["chunks"]
    ]


@mcp.tool(annotations=ToolAnnotations(read_only_hint=True))
def list_documents() -> list[DocumentInfo]:
    """List the handbook documents the current user's role may see."""
    user_id = _user_id()
    try:
        result = service.list_documents(user_id, channel=CHANNEL)
    except service.ServiceError as exc:
        raise _tool_error(exc, user_id) from exc
    return [DocumentInfo(**document) for document in result["documents"]]


def main() -> None:
    # MCPServer() has already configured logging to stderr (it always calls
    # logging.basicConfig in mcp 2.3.0).
    logger.info("Starting knowledge-assistant MCP server (stdio) as %s=%r", USER_ID_ENV, _user_id())
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
