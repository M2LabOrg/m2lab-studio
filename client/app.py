"""M2Lab Studio web app: the Studio at /studio, with the inbox worker running inside it.

Start it with ``m2lab studio``, ``make studio`` (Docker) or ``python client/app.py``.
It listens on 127.0.0.1 unless HOST says otherwise; see docs/studio/security-model.md.
The older classic chat (folder browser, script runner, installers) has been removed.
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from flask import Flask, redirect

sys.path.insert(0, str(Path(__file__).resolve().parent))
load_dotenv(Path(__file__).resolve().parent.parent / ".env")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

from access_guard import pairing_required

# Flask's debugger can run code, so it is only for this computer.
if os.environ.get("FLASK_DEBUG", "0") == "1" and pairing_required():
    logging.getLogger("m2lab.studio").warning("FLASK_DEBUG is ignored: other devices can reach this app.")
    os.environ["FLASK_DEBUG"] = "0"

app = Flask(__name__)

# The Studio brings the access checks (host names, other websites, pairing). If it cannot load,
# the app does not start: it never runs without them.
import studio_routes

studio_routes.register(app)


@app.route("/")
def index():
    return redirect("/studio")


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5001"))
    # Localhost only by default. Docker sets HOST=0.0.0.0 and publishes the port on 127.0.0.1.
    host = os.environ.get("HOST", "127.0.0.1")
    debug = os.environ.get("FLASK_DEBUG", "0") == "1"
    print(f"\n🌐 M2Lab Studio: http://localhost:{port}/studio\n")
    app.run(host=host, port=port, debug=debug, use_reloader=debug, threaded=True)
