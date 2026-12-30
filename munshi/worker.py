"""python -m munshi.worker <workspace.sqlite>: handle the oldest open item, save the result, exit."""
import json
import os
import sys
import threading

from .config import model_spec
from .service import Service
from .store import Store, now
from .story import StoryHooks


def stop_with_supervisor():
    """The supervisor holds the other end of stdin. If it dies, the pipe closes and this worker stops too."""
    try:
        os.read(0, 1)
    finally:
        os._exit(75)


def main(path):
    if os.environ.get("MUNSHI_SUPERVISED") == "1":
        threading.Thread(target=stop_with_supervisor, daemon=True).start()
    store = Store(path)
    item = store.row("select * from inbox where status in ('pending','working') order by id limit 1")
    if not item:
        return
    store.run("update inbox set status='working', pid=? where id=?", os.getpid(), item["id"])
    result = Service(store, model_spec(), StoryHooks(store)).handle(item)
    if store.get("killed_at") and not store.get("recovered_at"):
        import time
        store.set("recovered_at", time.time())
    store.run("update inbox set status=?, result=?, finished_at=? where id=?", result["status"], json.dumps(result, ensure_ascii=False), now(), item["id"])


if __name__ == "__main__":
    main(sys.argv[1])
