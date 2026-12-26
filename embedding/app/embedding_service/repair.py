"""
Repair index_meta.json after an "Initialize index" run that failed while
publishing.

Before the fix in pipeline.publish_collection, deleting the previous
collection could time out after the alias had already been switched to the
new one: the run then failed without writing index_meta.json (and tried to
discard the new, live collection).  If that collection survived, the index
works, but index_meta.json still describes the previous index, so the UI
shows the old numbers and an export would carry the old version.

This writes index_meta.json for the live collection from the failed run's
counters and log (data/state/jobs/last_job.json), without embedding anything
again:

    docker exec -it embed-service python ingest.py --repair-meta
"""

import json
import os
import re
import time

from core import paper_index
from core.config import (CHUNK_OVERLAP, CHUNK_SIZE, EMBED_MODEL_PATH, MIN_ABSTRACT_CHARS, QDRANT_COLLECTION,
                         QDRANT_TIMEOUT, QDRANT_URL)
from core.index_meta import read_index_meta, write_index_meta

from .errors import IngestError
from .jobs import STATE_PATH
from .pipeline import resolve_live_collection

_QUALITY = re.compile(r"Quality check: (?:only )?(\d+)/(\d+) found by keyword search, (\d+)/\d+ by vector search "
                      r"\(title among the top (\d+)\)")
_AVG_TOKENS = re.compile(r"Keyword index: average passage length ([\d.]+) words")
_FOUND = re.compile(r"Found \d+ MySQL table\(s\): (.+?)(?: and \d+ RIS file\(s\))?$")


def repair_index_meta(print_=print):
    from qdrant_client import QdrantClient

    client = QdrantClient(url=QDRANT_URL, timeout=QDRANT_TIMEOUT)
    live = resolve_live_collection(client)
    if live is None:
        raise IngestError("There is no live index in Qdrant: run 'Initialize index' again.")
    previous = read_index_meta() or {}
    if previous.get("collection") == live:
        print_(f"index_meta.json already describes the live index '{live}'; nothing to repair.")
        return previous

    m = re.fullmatch(rf"{re.escape(QDRANT_COLLECTION)}_(\d{{8}}_\d{{6}})", live)
    try:
        with open(STATE_PATH, "r", encoding="utf-8") as f:
            job = json.load(f)
    except (OSError, ValueError) as exc:
        raise IngestError(f"Cannot read the last job ({STATE_PATH}): {exc}") from exc
    logs = [entry.get("msg", "") for entry in job.get("logs") or []]
    request = job.get("request") or {}
    # Only the run that switched the alias to this collection describes it.
    if not m or request.get("mode") != "replace" or not any(f"now points to '{live}'" in msg for msg in logs):
        raise IngestError(
            f"The live index '{live}' was not published by the last ingest, so its details are unknown. "
            "Run 'Initialize index' again.")

    counters = job.get("counters") or {}
    papers = counters.get("papers")
    if not papers:
        raise IngestError("The last ingest recorded no paper count; run 'Initialize index' again.")
    points = client.get_collection(live).points_count
    if not points:
        raise IngestError(f"The live collection '{live}' holds no points; run 'Initialize index' again.")
    built_at = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(job.get("finished_at") or time.time()))

    # Sources: one per table when the run read one table, else the folder.
    tables = request.get("tables")
    if not tables:
        found = next((_FOUND.search(msg) for msg in logs if _FOUND.search(msg)), None)
        tables = found.group(1).split(", ") if found else []
    single = len(tables) == 1 and not counters.get("ris_files")
    source_name = tables[0] if single else (request.get("label") or "folder")

    quality = next((_QUALITY.search(msg) for msg in logs if _QUALITY.search(msg)), None)
    avg = next((_AVG_TOKENS.search(msg) for msg in logs if _AVG_TOKENS.search(msg)), None)
    if avg is None:
        print_(f"⚠️ The run's average passage length is no longer in its log; using {paper_index.DEFAULT_AVG_TOKENS} "
               "words for later 'Add to index' runs (keyword ranking of added papers can differ slightly).")

    meta = {
        "version": m.group(1),
        "built_at": built_at,
        "mode": "replace",
        "collection": live,
        "alias": QDRANT_COLLECTION,
        "format": paper_index.INDEX_FORMAT,
        "layout": "dense+bm25",
        "papers": papers,
        "chunks": points,
        "vectors": points,
        "embed_model": os.path.basename(EMBED_MODEL_PATH.rstrip("/")),
        "embed_dim": paper_index.dense_size(client, live),
        "bm25_avg_tokens": float(avg.group(1)) if avg else paper_index.DEFAULT_AVG_TOKENS,
        "chunk_size": CHUNK_SIZE,
        "chunk_overlap": CHUNK_OVERLAP,
        "min_abstract_chars": MIN_ABSTRACT_CHARS,
        "quality": ({"sample": int(quality.group(2)), "keyword_found": int(quality.group(1)),
                     "vector_found": int(quality.group(3)), "top": int(quality.group(4))} if quality else None),
        "sources": [{"name": source_name, "papers": papers, "added_at": built_at}],
        "repaired": True,
    }
    write_index_meta(meta)
    print_(f"✅ index_meta.json now describes '{live}': {papers:,} papers, {points:,} chunks "
           f"(source {source_name}, version {meta['version']}).")
    return meta
