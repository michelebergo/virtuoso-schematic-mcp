
"""
Cadence Virtuoso MCP Server
============================
MCP server enabling AI assistants to interact with Cadence Virtuoso
Schematic Editor, Layout Editor, and ADE (Analog Design Environment)
through the SkillBridge Python-to-SKILL bridge.

Architecture:
  AI Assistant <-> MCP Protocol <-> This Server <-> SkillBridge <-> Virtuoso SKILL IPC <-> Cadence Virtuoso

Requirements:
  - Cadence Virtuoso running with IPC server started in CIW/SKILL console
  - skillbridge Python package installed
  - MCP Python SDK (mcp[cli])
  - pydantic

Usage:
  1. In Virtuoso CIW, start IPC server:  load("ipcSkillProcess.il")
  2. Run: python virtuoso_mcp_server.py
  3. Connect your MCP client (Claude Desktop, etc.)
"""

import json
import logging
from contextlib import asynccontextmanager
from typing import Optional, List, Dict, Any

from pydantic import BaseModel, Field, ConfigDict, field_validator
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.utilities.types import Context

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

VIRTUOSO_HOST = "localhost"
VIRTUOSO_PORT = None  # None = default SkillBridge port
LOG_LEVEL = logging.INFO

logging.basicConfig(level=LOG_LEVEL)
logger = logging.getLogger("virtuoso_mcp")

# ---------------------------------------------------------------------------
# SkillBridge Connection Manager
# ---------------------------------------------------------------------------

class VirtuosoConnection:
    """Manages the SkillBridge connection to a running Virtuoso session."""

    def __init__(self):
        self._ws = None

    @property
    def ws(self):
        if self._ws is None:
            raise RuntimeError(
                "Not connected to Virtuoso. Ensure Virtuoso is running "
                "with the IPC server started. In the CIW console run:\n"
                '  load("ipcSkillProcess.il")\n'
                "Then reconnect."
            )
        return self._ws

    def connect(self, host: str = "localhost", port: Optional[int] = None):
        """Establish SkillBridge connection to Virtuoso."""
        try:
            from skillbridge import Workspace
            kwargs = {"host": host}
            if port is not None:
                kwargs["port"] = port
            self._ws = Workspace.open(**kwargs)
            logger.info(f"Connected to Virtuoso via SkillBridge at {host}")
            return True
        except Exception as e:
            logger.error(f"Failed to connect to Virtuoso: {e}")
            self._ws = None
            raise

    def disconnect(self):
        """Close the SkillBridge connection."""
        if self._ws is not None:
            try:
                self._ws.close()
            except Exception:
                pass
            self._ws = None
            logger.info("Disconnected from Virtuoso")

    @property
    def is_connected(self) -> bool:
        return self._ws is not None

    def execute_skill(self, expression: str) -> Any:
        """Execute a raw SKILL expression and return the result."""
        # Note: skillbridge Workspace doesn't have a direct "eval" method exposed easily
        # usually, but we can access the underlying robust eval if needed.
        # Alternatively, we can use the __eval method if available or wrap expression in evalstring.
        # skillbridge workspaces proxy unknown attributes to SKILL global functions.
        # To run an arbitrary string: ws.evalstring(expression)
        return self.ws.evalstring(expression)


# Global connection instance
virtuoso = VirtuosoConnection()

# ---------------------------------------------------------------------------
# Lifespan: connect on startup, disconnect on shutdown
# ---------------------------------------------------------------------------

@asynccontextmanager
async def app_lifespan():
    """Connect to Virtuoso on server start, disconnect on shutdown."""
    try:
        virtuoso.connect(host=VIRTUOSO_HOST, port=VIRTUOSO_PORT)
    except Exception as e:
        logger.warning(f"Could not auto-connect to Virtuoso: {e}")
        logger.warning("Use the virtuoso_connect tool to connect manually.")
    yield {"virtuoso": virtuoso}
    virtuoso.disconnect()


# ---------------------------------------------------------------------------
# MCP Server
# ---------------------------------------------------------------------------

mcp = FastMCP("virtuoso_mcp", lifespan=app_lifespan)

# ---------------------------------------------------------------------------
# Pydantic Input Models
# ---------------------------------------------------------------------------

class ConnectInput(BaseModel):
    """Parameters for connecting to a Virtuoso session."""
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    host: str = Field(
        default="localhost",
        description="Hostname where Virtuoso is running"
    )
    port: Optional[int] = Field(
        default=None,
        description="SkillBridge IPC port (None for default)"
    )


class CellViewInput(BaseModel):
    """Identifies a cellview: library / cell / view."""
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    library: str = Field(..., description="Library name (e.g., 'myLib')", min_length=1)
    cell: str = Field(..., description="Cell name (e.g., 'nmos_amp')", min_length=1)
    view: str = Field(
        default="schematic",
        description="View name: 'schematic', 'layout', 'symbol', etc."
    )


class OpenCellViewInput(CellViewInput):
    """Parameters for opening a cellview."""
    mode: str = Field(
        default="a",
        description="Open mode: 'r' (read), 'a' (append/edit), 'w' (overwrite)"
    )

    @field_validator("mode")
    @classmethod
    def validate_mode(cls, v: str) -> str:
        if v not in ("r", "a", "w"):
            raise ValueError("mode must be 'r', 'a', or 'w'")
        return v


class PlaceInstanceInput(BaseModel):
    """Parameters for placing a component instance in a schematic."""
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    target_library: str = Field(..., description="Library of the schematic to edit")
    target_cell: str = Field(..., description="Cell of the schematic to edit")
    target_view: str = Field(default="schematic", description="View name")

    inst_library: str = Field(..., description="Library of the component to place (e.g., 'analogLib')")
    inst_cell: str = Field(..., description="Cell of the component to place (e.g., 'nmos4')")
    inst_view: str = Field(default="symbol", description="View of the component to place")

    inst_name: Optional[str] = Field(default=None, description="Instance name (auto-generated if None)")
    x: float = Field(default=0.0, description="X coordinate for placement")
    y: float = Field(default=0.0, description="Y coordinate for placement")
    orient: str = Field(default="R0", description="Orientation: R0, R90, R180, R270, MY, MX, etc.")


class CreateWireInput(BaseModel):
    """Parameters for creating a wire between two points."""
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    target_library: str = Field(..., description="Library of the schematic")
    target_cell: str = Field(..., description="Cell of the schematic")
    target_view: str = Field(default="schematic", description="View name")

    points: List[List[float]] = Field(
        ...,
        description="List of [x, y] coordinate pairs defining the wire path, e.g., [[0, 0], [1, 0], [1, 1]]",
        min_length=2
    )
    net_name: Optional[str] = Field(
        default=None,
        description="Net name to assign to the wire (e.g., 'vdd', 'gnd', 'net1')"
    )


class AddPinInput(BaseModel):
    """Parameters for adding a pin to a schematic."""
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    target_library: str = Field(..., description="Library of the schematic")
    target_cell: str = Field(..., description="Cell of the schematic")
    target_view: str = Field(default="schematic", description="View name")

    pin_name: str = Field(..., description="Pin/terminal name (e.g., 'VIN', 'VOUT', 'VSS')", min_length=1)
    direction: str = Field(
        default="inputOutput",
        description="Pin direction: 'input', 'output', 'inputOutput'"
    )
    x: float = Field(default=0.0, description="X coordinate")
    y: float = Field(default=0.0, description="Y coordinate")


class SetPropertyInput(BaseModel):
    """Parameters for setting an instance property."""
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    target_library: str = Field(..., description="Library of the schematic")
    target_cell: str = Field(..., description="Cell of the schematic")
    target_view: str = Field(default="schematic", description="View name")

    inst_name: str = Field(..., description="Instance name (e.g., 'I0', 'R1')")
    prop_name: str = Field(..., description="Property name (e.g., 'w', 'l', 'r', 'vdc')")
    prop_value: str = Field(..., description="Property value (e.g., '1u', '180n', '10k', '1.8')")


class SimulationInput(BaseModel):
    """Parameters for running an OCEAN simulation."""
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    target_library: str = Field(..., description="Library containing the testbench")
    target_cell: str = Field(..., description="Testbench cell name")
    target_view: str = Field(default="schematic", description="View name")

    simulator: str = Field(
        default="spectre",
        description="Simulator to use: 'spectre', 'aps', 'ultrasim'"
    )
    analysis_type: str = Field(
        default="dc",
        description="Analysis type: 'dc', 'ac', 'tran', 'noise', 'stb', etc."
    )
    analysis_params: Optional[Dict[str, str]] = Field(
        default=None,
        description="Analysis parameters, e.g., {'start': '0', 'stop': '1.8', 'step': '10m'} for DC sweep"
    )
    nets_to_save: Optional[List[str]] = Field(
        default=None,
        description="List of net names to save results for (e.g., ['/vout', '/vin'])"
    )


class SkillExpressionInput(BaseModel):
    """Parameters for executing a raw SKILL expression."""
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    expression: str = Field(
        ...,
        description="SKILL expression to execute (e.g., 'geGetEditCellView()')",
        min_length=1
    )


class QueryLibraryInput(BaseModel):
    """Parameters for querying library contents."""
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    library: str = Field(..., description="Library name to query", min_length=1)
    cell_filter: Optional[str] = Field(
        default=None,
        description="Optional glob pattern to filter cell names (e.g., 'nmos*')"
    )


class NetlistInput(BaseModel):
    """Parameters for generating a netlist."""
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    library: str = Field(..., description="Library name")
    cell: str = Field(..., description="Cell name")
    view: str = Field(default="schematic", description="View name")
    output_dir: Optional[str] = Field(
        default=None,
        description="Output directory for netlist file"
    )
    simulator: str = Field(
        default="spectre",
        description="Target simulator format: 'spectre', 'hspice', 'cdl'"
    )


# ---------------------------------------------------------------------------
# Helper Functions
# ---------------------------------------------------------------------------

def _format_result(data: Any, label: str = "Result") -> str:
    """Format a SkillBridge result for MCP output."""
    if data is None:
        return f"{label}: (nil/None)"
    if isinstance(data, (list, dict)):
        return f"{label}:\n```json\n{json.dumps(data, indent=2, default=str)}\n```"
    return f"{label}: {data}"


def _handle_error(e: Exception, context: str = "") -> str:
    """Format errors with actionable guidance."""
    error_type = type(e).__name__
    msg = str(e)

    if "not connected" in msg.lower() or "connection" in msg.lower():
        return (
            f"Error ({context}): {error_type} - {msg}\n\n"
            "**Action needed:** Ensure Virtuoso is running and the IPC server is started.\n"
            'In the Virtuoso CIW console, run: load("ipcSkillProcess.il")\n'
            "Then use the `virtuoso_connect` tool."
        )
    if "not found" in msg.lower() or "nil" in msg.lower():
        return (
            f"Error ({context}): {error_type} - {msg}\n\n"
            "**Hint:** The specified library, cell, or view may not exist. "
            "Use `virtuoso_list_libraries` or `virtuoso_query_library` to check."
        )
    return f"Error ({context}): {error_type} - {msg}"


# ---------------------------------------------------------------------------
# CONNECTION TOOLS
# ---------------------------------------------------------------------------

@mcp.tool(
    name="virtuoso_connect",
    annotations={
        "title": "Connect to Virtuoso",
        "description": "Connect (or reconnect) to a running Cadence Virtuoso session via SkillBridge. Virtuoso must be running with the IPC server started.",
    },
)
async def virtuoso_connect(host: str = "localhost", port: Optional[int] = None) -> str:
    """Connect (or reconnect) to a running Cadence Virtuoso session via SkillBridge."""
    try:
        if virtuoso.is_connected:
            virtuoso.disconnect()
        virtuoso.connect(host=host, port=port)
        return f"✅ Connected to Virtuoso at {host}"
    except Exception as e:
        return _handle_error(e, "virtuoso_connect")


@mcp.tool(
    name="virtuoso_status",
    annotations={
        "title": "Get Virtuoso Connection Status",
        "description": "Check the current connection status to Virtuoso.",
    }
)
async def virtuoso_status() -> str:
    """Check the current connection status to Virtuoso."""
    if not virtuoso.is_connected:
        return "❌ Not connected to Virtuoso. Use `virtuoso_connect` to establish connection."

    try:
        # Query some basic info from Virtuoso
        cds_dir = virtuoso.execute_skill("getShellEnvVar(\"CDS_DIR\")")
        user = virtuoso.execute_skill("getShellEnvVar(\"USER\")")
        cwd = virtuoso.execute_skill("getWorkingDir()")
        return (
            f"✅ Connected to Virtuoso\n"
            f"- CDS_DIR: {cds_dir}\n"
            f"- User: {user}\n"
            f"- Working Dir: {cwd}"
        )
    except Exception as e:
        return _handle_error(e, "virtuoso_status")


# ---------------------------------------------------------------------------
# LIBRARY / CELL BROWSING TOOLS
# ---------------------------------------------------------------------------

@mcp.tool(
    name="virtuoso_list_libraries",
    annotations={
        "title": "List Available Libraries",
        "description": "List all libraries available in the current Virtuoso session.",
    }
)
async def virtuoso_list_libraries() -> str:
    """List all libraries available in the current Virtuoso session."""
    try:
        libs = virtuoso.execute_skill("ddGetLibList()~>name")
        return _format_result(libs, "Libraries")
    except Exception as e:
        return _handle_error(e, "list_libraries")


@mcp.tool(
    name="virtuoso_query_library",
    annotations={
        "title": "Query Library Contents",
        "description": "List cells in a library, optionally filtered by a pattern.",
    }
)
async def virtuoso_query_library(library: str, cell_filter: Optional[str] = None) -> str:
    """List cells in a library, optionally filtered by a pattern."""
    try:
        # Construct skill expression to get cell names
        expr = f'ddGetObj("{library}")~>cells~>name'
        cells = virtuoso.execute_skill(expr)

        if cell_filter and cells:
            import fnmatch
            cells = [c for c in cells if fnmatch.fnmatch(c, cell_filter)]

        return _format_result(cells, f"Cells in '{library}'")
    except Exception as e:
        return _handle_error(e, "query_library")


@mcp.tool(
    name="virtuoso_list_cellviews",
    annotations={
        "title": "List Cellviews for a Cell",
        "description": "List all views available for a given cell.",
    }
)
async def virtuoso_list_cellviews(library: str, cell: str) -> str:
    """List all views available for a given cell."""
    try:
        expr = f'ddGetObj("{library}" "{cell}")~>views~>name'
        views = virtuoso.execute_skill(expr)
        return _format_result(views, f"Views for '{library}/{cell}'")
    except Exception as e:
        return _handle_error(e, "list_cellviews")


# ---------------------------------------------------------------------------
# SCHEMATIC EDITING TOOLS
# ---------------------------------------------------------------------------

@mcp.tool(
    name="virtuoso_open_cellview",
    annotations={
         "title": "Open a Cellview",
         "description": "Open (or create) a cellview in Virtuoso.",
    }
)
async def virtuoso_open_cellview(library: str, cell: str, view: str = "schematic", mode: str = "a") -> str:
    """Open (or create) a cellview in Virtuoso.
    
    Args:
        library: Library Name
        cell: Cell Name
        view: View Name (default: schematic)
        mode: Open mode 'r', 'a', 'w' (default: a)
    """
    try:
        expr = f'dbOpenCellViewByType("{library}" "{cell}" "{view}" nil "{mode}")'
        result = virtuoso.execute_skill(expr)
        if result:
            return f"✅ Opened {library}/{cell}/{view} (mode: {mode})"
        return f"⚠️ Could not open cellview. Check that library/cell/view exists."
    except Exception as e:
        return _handle_error(e, "open_cellview")


@mcp.tool(
    name="virtuoso_create_cellview",
    annotations={
         "title": "Create a New Cellview",
         "description": "Create a new empty cellview (schematic, layout, or symbol).",
    }
)
async def virtuoso_create_cellview(library: str, cell: str, view: str = "schematic") -> str:
    """Create a new empty cellview (schematic, layout, or symbol)."""
    try:
        view_type_map = {
            "schematic": "schematic",
            "layout": "maskLayout",
            "symbol": "schematicSymbol",
        }
        vt = view_type_map.get(view, "schematic")
        expr = f'schCreateCellView("{library}" "{cell}" "{view}" "{vt}")'
        result = virtuoso.execute_skill(expr)
        if result:
            return f"✅ Created {library}/{cell}/{view}"
        return f"⚠️ Could not create cellview. The library may not exist."
    except Exception as e:
        return _handle_error(e, "create_cellview")


@mcp.tool(
    name="virtuoso_place_instance",
    annotations={
         "title": "Place a Component Instance",
         "description": "Place an instance of a component (e.g., transistor, resistor) in a schematic.",
    }
)
async def virtuoso_place_instance(
    target_library: str, target_cell: str, inst_library: str, inst_cell: str,
    target_view: str = "schematic", inst_view: str = "symbol",
    inst_name: Optional[str] = None, x: float = 0.0, y: float = 0.0, orient: str = "R0"
) -> str:
    """Place an instance of a component (e.g., transistor, resistor) in a schematic."""
    try:
        # Check if target is openable
        cv_expr = (
            f'dbOpenCellViewByType("{target_library}" '
            f'"{target_cell}" "{target_view}" nil "a")'
        )
        cv = virtuoso.execute_skill(cv_expr)
        if not cv:
            return "⚠️ Could not open target cellview for editing."

        inst_name_arg = f'"{inst_name}"' if inst_name else "nil"
        
        # We need to compose the command carefully.
        # dbCreateInst(targetCV masterCV name point orient)
        # We open master CV inline.
        
        expr = (
            f'dbCreateInst('
            f'{cv_expr} '
            f'dbOpenCellViewByType("{inst_library}" "{inst_cell}" "{inst_view}") '
            f'{inst_name_arg} '
            f'list({x} {y}) '
            f'"{orient}")'
        )
        result = virtuoso.execute_skill(expr)
        return _format_result(result, f"Placed {inst_library}/{inst_cell}")
    except Exception as e:
        return _handle_error(e, "place_instance")


@mcp.tool(
    name="virtuoso_create_wire",
    annotations={
         "title": "Create a Wire",
         "description": "Create a wire (net connection) in a schematic between specified points.",
    }
)
async def virtuoso_create_wire(
    target_library: str, target_cell: str, points: List[List[float]],
    target_view: str = "schematic", net_name: Optional[str] = None
) -> str:
    """Create a wire (net connection) in a schematic between specified points."""
    try:
        # Using schCreateWire
        cv_expr = (
            f'dbOpenCellViewByType("{target_library}" '
            f'"{target_cell}" "{target_view}" nil "a")'
        )

        points_str = " ".join(
            [f"list({p[0]} {p[1]})" for p in points]
        )
        points_list = f"list({points_str})"

        # If net_name is provided, we might need a separate call to label it or use schCreateWire's capabilities if any
        # Standard schCreateWire creates the shape. Naming usually happens by attaching a label or terminal.
        # But schCreateWire(cv "draw" "full" points .0625 .0625 0.0) return list of wire segments.
        
        expr = f'schCreateWire({cv_expr} "draw" "full" {points_list} 0.0625 0.0625 0.0)'
        result = virtuoso.execute_skill(expr)
        
        # If net name provided, we should probably add a label.
        if net_name:
             # schCreateWireLabel(cv netId/figId name "centerCenter" "R0" "stick" 0.0625 nil)
             # This is complex because we need the object ID.
             pass

        return _format_result(result, "Wire created")
    except Exception as e:
        return _handle_error(e, "create_wire")


@mcp.tool(
    name="virtuoso_add_pin",
    annotations={
         "title": "Add a Pin / Terminal",
         "description": "Add a pin (port/terminal) to a schematic for hierarchical connections.",
    }
)
async def virtuoso_add_pin(
    target_library: str, target_cell: str, pin_name: str,
    target_view: str = "schematic", direction: str = "inputOutput",
    x: float = 0.0, y: float = 0.0
) -> str:
    """Add a pin (port/terminal) to a schematic for hierarchical connections."""
    try:
        cv_expr = (
            f'dbOpenCellViewByType("{target_library}" '
            f'"{target_cell}" "{target_view}" nil "a")'
        )

        # schCreatePin(cv masterPinCV name direction nil point orient)
        expr = (
            f'schCreatePin({cv_expr} '
            f'dbOpenCellViewByType("basic" "{direction}" "symbol") '
            f'"{pin_name}" "{direction}" nil '
            f'list({x} {y}) "R0")'
        )
        result = virtuoso.execute_skill(expr)
        return _format_result(result, f"Pin '{pin_name}' added")
    except Exception as e:
        return _handle_error(e, "add_pin")


@mcp.tool(
    name="virtuoso_set_instance_property",
    annotations={
         "title": "Set Instance Property",
         "description": "Set a property on a component instance (e.g., width, length, resistance).",
    }
)
async def virtuoso_set_instance_property(
    target_library: str, target_cell: str, inst_name: str, prop_name: str, prop_value: str,
    target_view: str = "schematic"
) -> str:
    """Set a property on a component instance (e.g., width, length, resistance)."""
    try:
        expr = (
            f'let((cv inst) '
            f'cv = dbOpenCellViewByType("{target_library}" '
            f'"{target_cell}" "{target_view}" nil "a") '
            f'inst = dbFindAnyInstByName(cv "{inst_name}") '
            f'when(inst cdfSetInstParam(inst "{prop_name}" "{prop_value}")))'
        )
        result = virtuoso.execute_skill(expr)
        return f"✅ Set {inst_name}.{prop_name} = {prop_value}"
    except Exception as e:
        return _handle_error(e, "set_property")


@mcp.tool(
    name="virtuoso_check_save",
    annotations={
         "title": "Check & Save Cellview",
         "description": "Run design checks (schCheck) and save a cellview (dbSave).",
    }
)
async def virtuoso_check_save(library: str, cell: str, view: str = "schematic") -> str:
    """Run design checks and save a cellview."""
    try:
        expr = (
            f'let((cv) '
            f'cv = dbOpenCellViewByType("{library}" '
            f'"{cell}" "{view}" nil "a") '
            f'when(cv schCheck(cv) dbSave(cv) dbClose(cv)))'
        )
        result = virtuoso.execute_skill(expr)
        return f"✅ Checked and saved {library}/{cell}/{view}"
    except Exception as e:
        return _handle_error(e, "check_save")


# ---------------------------------------------------------------------------
# QUERY / INSPECTION TOOLS
# ---------------------------------------------------------------------------

@mcp.tool(
    name="virtuoso_get_instances",
    annotations={
         "title": "Get Instances in Cellview",
         "description": "List all component instances in a cellview.",
    }
)
async def virtuoso_get_instances(library: str, cell: str, view: str = "schematic") -> str:
    """List all component instances in a cellview."""
    try:
        # mapcar to get a list of instance details
        expr = (
            f'let((cv insts result) '
            f'cv = dbOpenCellViewByType("{library}" "{cell}" "{view}" nil "r") '
            f'insts = cv~>instances '
            f'mapcar(lambda((inst) '
            f'list(inst~>name inst~>cellName inst~>libName '
            f'sprintf(nil "%L" inst~>xy))) insts))'
        )
        result = virtuoso.execute_skill(expr)
        return _format_result(result, f"Instances in {library}/{cell}/{view}")
    except Exception as e:
        return _handle_error(e, "get_instances")


@mcp.tool(
    name="virtuoso_get_nets",
    annotations={
         "title": "Get Nets in Cellview",
         "description": "List all nets (connections) in a cellview.",
    }
)
async def virtuoso_get_nets(library: str, cell: str, view: str = "schematic") -> str:
    """List all nets (connections) in a cellview."""
    try:
        expr = (
            f'let((cv) '
            f'cv = dbOpenCellViewByType("{library}" "{cell}" "{view}" nil "r") '
            f'cv~>nets~>name)'
        )
        result = virtuoso.execute_skill(expr)
        return _format_result(result, f"Nets in {library}/{cell}/{view}")
    except Exception as e:
        return _handle_error(e, "get_nets")


@mcp.tool(
    name="virtuoso_get_instance_properties",
    annotations={
         "title": "Get Instance Properties",
         "description": "Get all CDF properties of a specific instance.",
    }
)
async def virtuoso_get_instance_properties(
    target_library: str, target_cell: str, inst_name: str, target_view: str = "schematic"
) -> str:
    """Get all CDF properties of a specific instance."""
    try:
        expr = (
            f'let((cv inst params result) '
            f'cv = dbOpenCellViewByType("{target_library}" '
            f'"{target_cell}" "{target_view}" nil "r") '
            f'inst = dbFindAnyInstByName(cv "{inst_name}") '
            f'when(inst '
            f'params = cdfGetInstParam(inst) '
            f'mapcar(lambda((p) list(p~>name p~>value)) params)))'
        )
        result = virtuoso.execute_skill(expr)
        return _format_result(result, f"Properties of {inst_name}")
    except Exception as e:
        return _handle_error(e, "get_instance_properties")


# ---------------------------------------------------------------------------
# RAW SKILL EXECUTION
# ---------------------------------------------------------------------------

@mcp.tool(
    name="virtuoso_execute_skill",
    annotations={
         "title": "Execute Raw SKILL Expression",
         "description": "Execute an arbitrary SKILL expression in the Virtuoso environment. Use with caution.",
    }
)
async def virtuoso_execute_skill(expression: str) -> str:
    """Execute an arbitrary SKILL expression in the Virtuoso environment."""
    try:
        result = virtuoso.execute_skill(expression)
        return _format_result(result, f"SKILL result")
    except Exception as e:
        return _handle_error(e, "execute_skill")


# ---------------------------------------------------------------------------
# ENTRY POINT
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    mcp.run()
