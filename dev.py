import os

import uvicorn

from src.server import listen_options

if __name__ == "__main__":
    uvicorn.run("src.server:app", **listen_options(),
                reload=not os.environ.get("OAT_LOCAL_PORT"), access_log=False)
