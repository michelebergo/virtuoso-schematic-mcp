import asyncio
import argparse
import sys
import json
import logging
from typing import Any, Dict, List, Optional
from mcp.server.models import InitializationOptions
import mcp.types as types
from mcp.server import NotificationOptions, Server
import mcp.server.stdio
from skillbridge import Workspace

# Configure logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger("virtuoso-schematic-mcp")

# Global workspace
ws: Optional[Workspace] = None

server = Server("virtuoso-schematic-mcp")

@server.list_tools()
async def handle_list_tools() -> list[types.Tool]:
    return [
        types.Tool(
            name="connect",
            description="Connect to the running Virtuoso skillbridge server.",
            inputSchema={
                "type": "object",
                "properties": {
                    "host": {"type": "string", "default": "localhost", "description": "Host address"},
                    "port": {"type": "integer", "default": 5000, "description": "Port number"}
                }
            }
        ),
        types.Tool(
            name="get_cellview_info",
            description="Get basic information about a schematic cellview (lib, cell, view, modification time).",
            inputSchema={
                "type": "object",
                "properties": {
                    "lib": {"type": "string"},
                    "cell": {"type": "string"},
                    "view": {"type": "string", "default": "schematic"}
                },
                "required": ["lib", "cell"]
            }
        ),
        types.Tool(
            name="get_instances",
            description="Get a list of all instances in a schematic, including their library, cell, and name.",
            inputSchema={
                "type": "object",
                "properties": {
                    "lib": {"type": "string"},
                    "cell": {"type": "string"},
                    "view": {"type": "string", "default": "schematic"}
                },
                "required": ["lib", "cell"]
            }
        ),
        types.Tool(
            name="get_nets",
            description="Get a list of all nets in a schematic and their connected terminals/pins.",
            inputSchema={
                "type": "object",
                "properties": {
                    "lib": {"type": "string"},
                    "cell": {"type": "string"},
                    "view": {"type": "string", "default": "schematic"}
                },
                "required": ["lib", "cell"]
            }
        ),
        types.Tool(
            name="inspect_instance",
            description="Get detailed properties of a specific instance by name.",
            inputSchema={
                "type": "object",
                "properties": {
                    "lib": {"type": "string"},
                    "cell": {"type": "string"},
                    "view": {"type": "string", "default": "schematic"},
                    "instance_name": {"type": "string"}
                },
                "required": ["lib", "cell", "instance_name"]
            }
        ),
         types.Tool(
            name="check_and_save",
            description="Run schCheck and dbSave on the schematic.",
            inputSchema={
                "type": "object",
                "properties": {
                    "lib": {"type": "string"},
                    "cell": {"type": "string"},
                    "view": {"type": "string", "default": "schematic"}
                },
                "required": ["lib", "cell"]
            }
        )
    ]

def _ensure_connected():
    if not ws:
        raise RuntimeError("Not connected to Virtuoso. Call 'connect' first.")

@server.call_tool()
async def handle_call_tool(
    name: str, arguments: dict | None
) -> list[types.TextContent | types.ImageContent | types.EmbeddedResource]:
    global ws
    
    if name == "connect":
        host = arguments.get("host", "localhost")
        port = arguments.get("port", 5000)
        try:
            logger.info(f"Connecting to {host}:{port}")
            ws = Workspace.open(host=host, port=port)
            return [types.TextContent(type="text", text=f"Connected to Virtuoso at {host}:{port}")]
        except Exception as e:
            return [types.TextContent(type="text", text=f"Connection failed: {str(e)}")]

    try:
        _ensure_connected()
        
        if name == "get_cellview_info":
            lib, cell, view = arguments["lib"], arguments["cell"], arguments.get("view", "schematic")
            cv = ws.db.OpenCellViewByType(lib, cell, view, "schematic", "r")
            if not cv:
                return [types.TextContent(type="text", text=f"Could not open {lib}/{cell}/{view}")]
                
            info = {
                "libName": cv.libName,
                "cellName": cv.cellName,
                "viewName": cv.viewName,
                "cellType": cv.cellType,
                "dBid": str(cv), # String representation of the database ID
            }
            ws.db.Close(cv)
            return [types.TextContent(type="text", text=json.dumps(info, indent=2))]

        elif name == "get_instances":
            lib, cell, view = arguments["lib"], arguments["cell"], arguments.get("view", "schematic")
            cv = ws.db.OpenCellViewByType(lib, cell, view, "schematic", "r")
            if not cv:
                return [types.TextContent(type="text", text=f"Could not open {lib}/{cell}/{view}")]
            
            instances = []
            for inst in cv.instances:
                instances.append({
                    "name": inst.name,
                    "lib": inst.libName,
                    "cell": inst.cellName,
                    "view": inst.viewName,
                    "xy": inst.xy
                })
            ws.db.Close(cv)
            return [types.TextContent(type="text", text=json.dumps(instances, indent=2))]

        elif name == "get_nets":
            lib, cell, view = arguments["lib"], arguments["cell"], arguments.get("view", "schematic")
            cv = ws.db.OpenCellViewByType(lib, cell, view, "schematic", "r")
            if not cv:
                return [types.TextContent(type="text", text=f"Could not open {lib}/{cell}/{view}")]
                
            nets = []
            for net in cv.nets:
                term_names = []
                if net.terminals: # Check if terminals exist
                    term_names = [t.name for t in net.terminals]
                
                # Also check for instTerms (connections to instances)
                inst_terms = []
                if net.instTerms:
                    for it in net.instTerms:
                        # it.inst is the instance object, it.term is the terminal on the instance
                        inst_name = it.inst.name
                        term_name = it.term.name
                        inst_terms.append(f"{inst_name}/{term_name}")

                nets.append({
                    "name": net.name,
                    "pins": term_names,
                    "connections": inst_terms
                })
            ws.db.Close(cv)
            return [types.TextContent(type="text", text=json.dumps(nets, indent=2))]

        elif name == "inspect_instance":
            lib, cell, view = arguments["lib"], arguments["cell"], arguments.get("view", "schematic")
            inst_name = arguments["instance_name"]
            
            cv = ws.db.OpenCellViewByType(lib, cell, view, "schematic", "r")
            if not cv:
                 return [types.TextContent(type="text", text=f"Could not open {lib}/{cell}/{view}")]
            
            # Find the instance
            target_inst = None
            for inst in cv.instances:
                if inst.name == inst_name:
                    target_inst = inst
                    break
            
            if not target_inst:
                ws.db.Close(cv)
                return [types.TextContent(type="text", text=f"Instance {inst_name} not found.")]

            # Gather detailed info (props, connections)
            details = {
                "name": target_inst.name,
                "master": f"{target_inst.libName}/{target_inst.cellName}/{target_inst.viewName}",
                "xy": target_inst.xy,
                "orient": target_inst.orient,
                "props": []
            }
            
            # Get properties (CDF parameters or user properties)
            # This can be tricky via proxy, iterating over prop objects
            if target_inst.prop:
                for prop in target_inst.prop:
                    details["props"].append({
                        "name": prop.name,
                        "value": prop.value,
                        "type": prop.valueType
                    })
            
            ws.db.Close(cv)
            return [types.TextContent(type="text", text=json.dumps(details, indent=2))]

        elif name == "check_and_save":
            lib, cell, view = arguments["lib"], arguments["cell"], arguments.get("view", "schematic")
            # Must open in "a" (append) or "w" (write) mode to save? Usually "a" is safer for existing.
            # But here we probably just want to run check on 'r' or 'a'. 
            # schCheck works on the in-memory cv. 
            
            cv = ws.db.OpenCellViewByType(lib, cell, view, "schematic", "a")
            if not cv:
                return [types.TextContent(type="text", text=f"Could not open {lib}/{cell}/{view} for write")]

            # Run check
            # schCheck(cv)
            check_result = ws.sch.Check(cv)
            
            # Save
            # dbSave(cv)
            save_result = ws.db.Save(cv)
            
            ws.db.Close(cv)
            
            return [types.TextContent(type="text", text=f"Check result: {check_result}, Save result: {save_result}")]

    except Exception as e:
        return [types.TextContent(type="text", text=f"Error: {str(e)}")]

    return [types.TextContent(type="text", text=f"Unknown tool: {name}")]

async def main():
    async with mcp.server.stdio.stdio_server() as (read_stream, write_stream):
        await server.run(
            read_stream,
            write_stream,
            InitializationOptions(
                server_name="virtuoso-schematic-mcp",
                server_version="0.1.0",
                capabilities=server.get_capabilities(
                    notification_options=NotificationOptions(),
                    experimental_capabilities={},
                ),
            ),
        )

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        sys.exit(0)
