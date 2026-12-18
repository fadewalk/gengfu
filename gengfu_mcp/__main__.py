"""``python -m gengfu_mcp`` 入口，转发到 :func:`gengfu_mcp.server.main`。"""

import sys

from gengfu_mcp.server import main

if __name__ == "__main__":
    sys.exit(main())
