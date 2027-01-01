import os

import uvicorn

from src.server import listen_options

if __name__ == "__main__":
    uvicorn.run("src.server:app", **listen_options(),
                reload="OAT_LOCAL_PORT" not in os.environ, access_log=False)
