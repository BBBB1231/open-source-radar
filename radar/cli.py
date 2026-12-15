"""Command-line pipeline. Failed/partial collections never replace active data."""
import argparse
import json
import logging
import os
from pathlib import Path

from .common import atomic_json


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=Path("data"))
    commands = parser.add_subparsers(dest="command", required=True)
    archive = commands.add_parser("ingest")
    archive.add_argument("--start", default="2023-02-01")
    archive.add_argument("--end", default="2023-02-08")
    archive.add_argument("--bucket", default=os.getenv("RADAR_BUCKET"))
    archive.add_argument("--hours", type=int, nargs="+", default=list(range(24)))
    archive.add_argument("--remove-local-raw", action="store_true")
    discovery = commands.add_parser("discover")
    discovery.add_argument("--max-repos", type=int, default=120)
    discovery.add_argument("--bucket", default=os.getenv("RADAR_BUCKET"))
    replay = commands.add_parser("replay")
    replay.add_argument("--start", default="2023-02-01")
    replay.add_argument("--target", default="2023-02-08")
    replay.add_argument("--bucket", default=os.getenv("RADAR_BUCKET"))
    replay.add_argument("--local", action="store_true")
    publish = commands.add_parser("publish")
    publish.add_argument("--table", default=os.getenv("RADAR_TABLE"))
    publish.add_argument("--star-history", type=Path, help="Optional aggregate GitHub week evidence")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if args.command == "ingest":
        from .history import ingest
        records = ingest(args.start, args.end, args.data, args.bucket, args.hours, args.remove_local_raw)
        print(json.dumps({"hours": len(records), "raw_bytes": sum(r["raw_bytes"] for r in records)}))
    elif args.command == "discover":
        from .github_ingest import collect_snapshot
        snapshot = collect_snapshot(args.data / "snapshots", args.max_repos)
        if args.bucket:
            import boto3
            client = boto3.client("s3")
            for path in (args.data / "snapshots").glob("*.json"):
                client.upload_file(str(path), args.bucket, f"snapshots/github/{path.name}",
                                   ExtraArgs={"ServerSideEncryption": "AES256"})
        print(json.dumps({"complete": snapshot["complete"], "repositories": len(snapshot["repositories"]),
                          "collected_at": snapshot["collected_at"]}))
        if not snapshot["complete"]:
            raise SystemExit("Snapshot incomplete: retained for diagnostics, not publication")
    elif args.command == "replay":
        from .aws_pipeline import historical_aws, historical_local
        if args.local:
            rows, provenance = historical_local(args.data, args.start, args.target)
        elif args.bucket:
            rows, provenance = historical_aws(args.data, args.bucket, args.start, args.target)
        else:
            parser.error("replay requires --bucket or explicit --local")
        atomic_json(args.data / "historical.json", {"rows": rows, "provenance": provenance})
        print(json.dumps({"rows": len(rows), "raw_bytes": provenance["raw_bytes"]}))
    elif args.command == "publish":
        if (args.data / "publish-hold").exists():
            raise SystemExit("Publication temporarily held for validation")
        from .aws_pipeline import new_index, publish_dynamo
        from .github_ingest import build_discovery_boards, load_snapshot_history, validate_publication_quality
        try:
            history = load_snapshot_history(args.data / "snapshots", strict_latest=True)
        except ValueError as error:
            raise SystemExit(f"{error}: active version unchanged") from error
        boards, provenance = {}, {}
        if history:
            # Explicitly refuse the latest incomplete run rather than hiding it.
            snapshot = history[-1]
            if not snapshot["complete"]:
                raise SystemExit("Latest snapshot incomplete: active version unchanged")
            if args.table:
                try:
                    validate_publication_quality(snapshot)
                except ValueError as error:
                    raise SystemExit(f"{error}: active version unchanged") from error
            boards.update(build_discovery_boards(snapshot, history[:-1]))
            provenance["discovery"] = {**snapshot["provenance"], "collected_at": snapshot["collected_at"],
                                       "complete": True, "tracked_repositories": len(snapshot["repositories"])}
        if args.star_history:
            from datetime import datetime
            from .star_history import weekly_boards
            if not history:
                raise SystemExit("Weekly history requires a matching discovery snapshot")
            filename = datetime.fromisoformat(snapshot["collected_at"]).strftime("%Y%m%dT%H%M%S%fZ.json")
            try:
                weekly, weekly_provenance = weekly_boards(args.data / "snapshots" / filename,
                                                         json.loads(args.star_history.read_text()))
            except (KeyError, ValueError, TypeError, OSError) as error:
                raise SystemExit(f"Weekly history rejected: {error}; active version unchanged") from error
            boards.update(weekly)
            provenance["weekly"] = weekly_provenance
        if (args.data / "historical.json").exists():
            replay = json.loads((args.data / "historical.json").read_text())
            boards["all:historical"] = replay["rows"]
            provenance["historical"] = replay["provenance"]
        if not boards:
            raise SystemExit("No completed datasets available")
        if args.table and (not provenance.get("discovery", {}).get("complete")
                           or provenance.get("historical", {}).get("status") != "SUCCEEDED"
                           or not provenance.get("historical", {}).get("coverage_query_id")
                           or not provenance.get("historical", {}).get("query_id")
                           or provenance.get("historical", {}).get("start_date") != "2023-02-01"
                           or provenance.get("historical", {}).get("target_date") != "2023-02-08"
                           or provenance.get("historical", {}).get("raw_files") != 192
                           or not boards.get("all:historical") or not boards.get("all:discovery")):
            raise SystemExit("AWS publication requires both complete discovery and verified Athena historical replay")
        # Validate every supplied source before creating the immutable version and switching its pointer.
        index = new_index(boards, provenance)
        if args.table:
            print(json.dumps(publish_dynamo(index, args.table)))
        # Retain old versions for local pinned pagination, as DynamoDB does.
        atomic_json(args.data / "versions" / f"{index['version']}.json", index)
        atomic_json(args.data / "index.json", index)
        print(json.dumps({"local_index": str(args.data / "index.json"), "version": index["version"]}))


if __name__ == "__main__":
    main()
