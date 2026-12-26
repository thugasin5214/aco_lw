"""us-visa-agent CLI: serve the page, or check / show status from a terminal."""

import argparse
import getpass
import json
from pathlib import Path

from .store import DEFAULT_DIR, Store


def main():
    parser = argparse.ArgumentParser(prog="us-visa-agent")
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DIR)
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve")
    serve.add_argument("--port", type=int, default=8792)
    commands.add_parser("status")
    commands.add_parser("check")
    commands.add_parser("login")
    args = parser.parse_args()
    if args.command == "serve":
        import uvicorn

        from .app import create_app

        uvicorn.run(create_app(args.data_dir), host="127.0.0.1", port=args.port)
        return
    from .service import VisaService

    store = Store(args.data_dir)
    svc = VisaService(store)
    if args.command == "login":
        email = input("AIS email: ").strip()
        store.save_credentials(email, getpass.getpass("AIS password: "))
        result = svc.check().as_dict()
    elif args.command == "check":
        result = svc.check().as_dict()
    else:
        result = svc.status()
    print(json.dumps(result, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
