"""
Command-line ingest (the web UI of the embedding service does the same).

    python ingest.py /import/mysql                     # Add to index (default)
    python ingest.py /import/mysql --mode replace      # Initialize index
    python ingest.py --repair-meta                     # describe the live index after a run
                                                       # that failed while publishing
"""

import argparse
import sys

from core.config import IMPORT_ROOT, MARIADB_STAGING_DB
from embedding_service.errors import IngestCancelled, IngestError
from embedding_service.pipeline import run_ingest


def main():
    parser = argparse.ArgumentParser(description="Build the Scopus AI search index from a data folder.")
    parser.add_argument("folder", nargs="?", default=f"{IMPORT_ROOT}/mysql",
                        help="folder with MySQL MyISAM files (.frm/.MYD/.MYI) and/or .ris files")
    parser.add_argument("--mode", choices=["append", "replace"], default="append",
                        help="append = add papers that are not indexed yet (default); "
                             "replace = delete the current index and build a new one")
    parser.add_argument("--tables", nargs="*", help="only these table names (default: all)")
    parser.add_argument("--no-ris", action="store_true", help="ignore .ris files in the folder")
    parser.add_argument("--repair-meta", action="store_true",
                        help="write index_meta.json for the live index after an 'Initialize index' run that "
                             "failed while publishing (switched the index but did not describe it)")
    args = parser.parse_args()

    if args.repair_meta:
        from embedding_service.repair import repair_index_meta
        try:
            repair_index_meta()
        except IngestError as exc:
            print(f"❌ {exc}")
            return 1
        return 0

    try:
        summary = run_ingest(
            folder=args.folder,
            tables=args.tables or None,
            include_ris=not args.no_ris,
            mode=args.mode,
            # Separate staging database so a CLI run cannot clash with the web service.
            staging_db=f"{MARIADB_STAGING_DB}_cli",
        )
    except IngestError as exc:
        print(f"\n❌ {exc}")
        return 1
    except (IngestCancelled, KeyboardInterrupt):
        print("\n⚠️ Cancelled; the current index is unchanged.")
        return 130

    print("\n✅ Index build complete:")
    for key, value in summary.items():
        print(f"   {key}: {value}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
