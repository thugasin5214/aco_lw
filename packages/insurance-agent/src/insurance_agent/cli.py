"""Independent CLI for local workflows and browser-agent interoperability."""

import argparse
import json
from pathlib import Path

from .compare import compare
from .models import CaseInput, Quote
from .store import Store
from .workflow import FakeAdapter, demo_case, run_workflow


def main():
    parser = argparse.ArgumentParser(prog="insurance-agent")
    parser.add_argument(
        "--data-dir", type=Path, default=Path.home() / ".local/share/insurance-agent"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve")
    serve.add_argument("--port", type=int, default=8791)
    demo = commands.add_parser("demo")
    demo.add_argument(
        "--case-file", type=Path, help="Synthetic input case; prices remain test fixtures"
    )
    commands.add_parser("template")
    commands.add_parser("channels")
    cov = commands.add_parser("coverage")
    cov.add_argument("--channels", help="Comma-separated channel ids; default all")
    schema = commands.add_parser("schema")
    schema.add_argument("kind", choices=["case", "quote"])
    create = commands.add_parser("create")
    create.add_argument("file", type=Path)
    for name in ("show", "plan", "compare", "delete"):
        commands.add_parser(name).add_argument("case_id")
    quote = commands.add_parser("import-quote")
    quote.add_argument("case_id")
    quote.add_argument("file", type=Path)
    args = parser.parse_args()
    if args.command == "serve":
        import uvicorn

        from .app import create_app

        uvicorn.run(create_app(args.data_dir), host="127.0.0.1", port=args.port)
        return
    if args.command == "demo":
        case = (
            CaseInput.model_validate_json(args.case_file.read_text())
            if args.case_file
            else demo_case()
        )
        result = run_workflow(case, FakeAdapter(), synthetic=True)
    elif args.command == "schema":
        result = (CaseInput if args.kind == "case" else Quote).model_json_schema()
    elif args.command == "channels":
        from .providers import PROVIDERS

        result = PROVIDERS
    elif args.command == "coverage":
        from .providers import coverage

        result = coverage(args.channels.split(",") if args.channels else None)
    elif args.command == "template":
        result = demo_case().model_dump(mode="json")
    else:
        store = Store(args.data_dir)
        if args.command == "create":
            result = {"id": store.create(CaseInput.model_validate_json(args.file.read_text()))}
        elif args.command == "show":
            result = store.get(args.case_id).model_dump(mode="json")
        elif args.command == "plan":
            from .providers import plan

            result = plan(store.get(args.case_id))
        elif args.command == "compare":
            result = compare(store.get(args.case_id), store.quotes(args.case_id))
        elif args.command == "delete":
            store.delete(args.case_id)
            result = {"deleted": args.case_id}
        else:
            q = Quote.model_validate_json(args.file.read_text())
            if ".invalid" in str(q.source_url):
                parser.error("Synthetic quotes cannot enter real cases")
            store.add_quote(args.case_id, q)
            result = {"saved": q.id}
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
