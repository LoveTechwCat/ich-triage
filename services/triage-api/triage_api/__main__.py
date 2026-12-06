import json
import logging
import os
import sys

import uvicorn


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s", stream=sys.stdout)
    from .app import create_app
    if sys.argv[1:] == ["openapi"]:
        print(json.dumps(create_app("postgresql://unused").openapi(), indent=2))
        return
    url = os.environ.get("DATABASE_URL")
    if not url:
        logging.critical("refusing to start: DATABASE_URL is not set")
        sys.exit(2)
    app = create_app(url, float(os.environ.get("HEARTBEAT_SECONDS", 15)),
                     float(os.environ.get("WORKER_STALE_SECONDS", 30)),
                     float(os.environ.get("CRITICAL_MIN_ML", 30)),
                     tuple((os.environ.get("CRITICAL_SUBTYPES") or "EDH").replace(",", " ").split()))
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", 8090)), log_level="info")


if __name__ == "__main__":
    main()
