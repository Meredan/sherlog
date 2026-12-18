import os

import uvicorn

from fleet.app import app


def main() -> None:
    # 8081 is the demo port. FLEET_PORT lets a test bind a free one.
    port = int(os.environ.get("FLEET_PORT", "8081"))
    uvicorn.run(app, host="127.0.0.1", port=port)


if __name__ == "__main__":
    main()
