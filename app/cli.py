"""Command line:  python -m app.cli <command> ..."""
from __future__ import annotations

import argparse
import json
import sys

from .config import Settings
from .modules.ingest import ingest_folder
from .modules.schema import load_schema
from .modules.vlm.providers import make_client
from .pipeline import open_project, run_pipeline, statistics


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli", description="MSEDCL pole mapping pipeline")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="ingest a folder (optional) and run the whole pipeline")
    run.add_argument("project")
    run.add_argument("--images", help="folder of images (searched recursively)")
    run.add_argument("--template", help="Excel template (default: templates/LT_template.xlsx)")
    run.add_argument("--no-vlm", action="store_true", help="stop after GPS/validation; no model calls")
    status = sub.add_parser("status", help="show project statistics")
    status.add_argument("project")
    inspect = sub.add_parser("inspect-template", help="show how each template column will be filled")
    inspect.add_argument("template", nargs="?")
    sub.add_parser("check-vlm", help="test the configured VLM endpoint")
    serve = sub.add_parser("serve", help="start the web dashboard")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    args = parser.parse_args(argv)
    settings = Settings()

    if args.command == "run":
        project = open_project(args.project)
        if args.images:
            print("ingest:", ingest_folder(project, args.images))
        run_pipeline(project, args.template, use_vlm=not args.no_vlm)
        print(json.dumps(statistics(project), indent=2))
        print("output folder:", project.output)
    elif args.command == "status":
        print(json.dumps(statistics(open_project(args.project)), indent=2))
    elif args.command == "inspect-template":
        schema = load_schema(args.template or settings.default_template, settings.attributes_config)
        print(f"{schema.path.name} / sheet '{schema.sheet}': {len(schema.attributes)} columns")
        for a in schema.attributes:
            print(f"{a.column:>4} {a.name:<40} {a.source:<7} {a.type:<6} "
                  f"{'mandatory' if a.mandatory else '':<10} {' | '.join(a.allowed)}"
                  f"{'' if a.configured else '  <- NOT CONFIGURED'}")
    elif args.command == "check-vlm":
        client = make_client(settings)
        ok, message = client.health() if client else (False, "VLM_PROVIDER=none")
        print(("OK: " if ok else "FAILED: ") + message)
        return 0 if ok else 1
    elif args.command == "serve":
        import uvicorn
        uvicorn.run("app.api:app", host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    sys.exit(main())
