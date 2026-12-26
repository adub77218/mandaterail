"""Boot the MandateRail API + console."""

from __future__ import annotations

import os

import uvicorn

if __name__ == "__main__":
    host = os.environ.get("MANDATERAIL_HOST", "127.0.0.1")
    port = int(os.environ.get("MANDATERAIL_PORT") or os.environ.get("PORT") or "8787")
    uvicorn.run(
        "mandaterail_server.app:app",
        host=host,
        port=port,
        reload=False,
        factory=False,
    )
