"""Gracefully stop the actual uvicorn process behind the Windows venv launcher."""
import sys
import time
from pathlib import Path
from threading import Thread
import uvicorn


def run():
    module, port, marker, *flags = sys.argv[1:]
    access_log = '--access-log' in flags
    server = uvicorn.Server(uvicorn.Config(module, host='127.0.0.1', port=int(port), access_log=access_log))
    def watch():
        while Path(marker).exists():
            time.sleep(.25)
        server.should_exit = True
    Thread(target=watch, daemon=True).start()
    server.run()


if __name__ == '__main__':
    run()
