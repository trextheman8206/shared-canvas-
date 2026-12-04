"""Start TritMind as an MCP server (Shared Canvas runs this for you once it's added in Settings -> Connectors).

    python shared_canvas_mcp.py --setup     connect TritMind's brain to Shared Canvas and print the connector
    python shared_canvas_mcp.py             run the server (talks MCP on stdin/stdout)
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from tritmind.mcp_server import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
