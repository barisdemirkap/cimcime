import json
import logging
import os
from pathlib import Path

import uvicorn

from .app import make_app
from .db import prepare


def read_config(path):
    try:
        config = json.loads(Path(path).read_text(encoding="utf-8"))
        texts = all(isinstance(config[k], str) and config[k] for k in ("wholesaler_url", "wholesaler_key"))
        numbers = all(type(config[k]) in (int, float) and 0 < config[k] < 10**9 for k in ("timeout_seconds", "retry_seconds", "session_minutes"))
        if not (texts and numbers):
            raise ValueError("a value has the wrong type")
        return config
    except (OSError, ValueError, KeyError, TypeError) as e:
        # Only the kind of error: the text of some of them quotes the file, which holds the key.
        raise SystemExit(f"bookdrop: cannot use the config file {path}: {type(e).__name__}") from None


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        port, path = int(os.environ["BOOKDROP_PORT"]), os.environ["BOOKDROP_DB"]
        config_path = os.environ["BOOKDROP_CONFIG"]
    except (KeyError, ValueError) as e:
        raise SystemExit(f"bookdrop: environment variable missing or wrong: {e}") from None
    config = read_config(config_path)
    prepare(path)
    version = (Path(__file__).resolve().parent.parent / "VERSION").read_text(encoding="utf-8").strip()
    uvicorn.run(make_app(path, config, version), host="127.0.0.1", port=port, timeout_graceful_shutdown=3)


main()
