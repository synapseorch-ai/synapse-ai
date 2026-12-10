"""
Code indexer service: CocoIndex flow definitions, index management, and DB operations.
Handles repo indexing lifecycle — creation, status, deletion, and background indexing.
"""

import asyncio
import json
import os
import threading
import traceback
from datetime import datetime
from typing import Annotated, Any
from core.config import load_settings, sanitize_db_url
# cocoindex's engine sends usage tracking when it is imported, unless its switch is set first (F1567). Importing
# `core` sets it (core/__init__.py); named here so this module never loads cocoindex ahead of it.
from core import library_tracking  # noqa: F401

COCOINDEX_AVAILABLE = False
_coco_import_error: str | None = None

try:
    import cocoindex
    import psycopg
    from psycopg import sql
    import numpy as np
    from numpy.typing import NDArray
    from cocoindex.typing import VectorInfo
    COCOINDEX_AVAILABLE = True
except ImportError as _coco_import_err:
    NDArray = None
    VectorInfo = None
    _coco_import_error = str(_coco_import_err)
    print(
        f"[code-indexer] WARNING: cocoindex/psycopg not available ({_coco_import_err}).\n"
        "  Code indexing is disabled. To enable it, install into the backend venv:\n"
        "    <synapse-install-dir>/backend/venv/bin/pip install 'cocoindex>=0.3.30,<1.0' psycopg\n"
        "  Then restart Synapse.\n"
        "  NOTE: cocoindex 1.x has a different API. This project requires 0.3.x."
    )

# Lock for repos.json read/write
_repos_lock = threading.Lock()
#: The event loop that started indexing — see _update_repo_status.
_owner_loop: 'asyncio.AbstractEventLoop | None' = None

# Cache of active CocoIndex Flow objects
_active_flows: dict[str, object] = {}

# Cache of registered embedding ops, keyed by (model_name, dimension)
_embedding_fn_cache: dict[tuple[str, int], Any] = {}

# Per-repo stop signals — set to request cancellation of an active index task
_stop_events: dict[str, threading.Event] = {}
# Active index threads so we can check is_alive()
_active_threads: dict[str, threading.Thread] = {}

#: What this pass embedded, by model: [estimated tokens, texts] (F394). Added up
#: on CocoIndex's thread and written as one usage row from the owner's loop when
#: the pass ends — `embed_batch` returns vectors only, so the tokens are counted
#: from the text.
_embedded_this_pass: dict[str, list[int]] = {}
_embedded_lock = threading.Lock()

def _get_db_url() -> str:
    """Always read the database URL from settings.json (never from the environment).
    Sanitizes the URL so that an empty password (e.g. user:@host) is rewritten
    to the form psycopg can parse (user@host).
    Also appends sslmode=disable for localhost connections to avoid SSL cert
    verification errors against local PostgreSQL."""
    raw = (load_settings().get("sql_connection_string") or "").strip()
    url = sanitize_db_url(raw)
    if url and ("localhost" in url or "127.0.0.1" in url):
        sep = "&" if "?" in url else "?"
        if "sslmode" not in url:
            url += f"{sep}sslmode=disable"
    return url

# Known output dimensions for popular embedding models.
# Only base model IDs are listed here — provisioned-throughput suffixes
# (e.g. ":2:8k", ":1:512k") are handled by the prefix-match fallback in
# probe_embedding_dim(), so there is no need to enumerate every variant.
EMBEDDING_MODEL_DIMS: dict[str, int] = {
    # Gemini
    "gemini-embedding-001": 768,
    "text-embedding-004": 768,
    "gemini-embedding-004": 768,
    # OpenAI
    "text-embedding-ada-002": 1536,
    "text-embedding-3-small": 1536,
    "text-embedding-3-large": 3072,
    # Bedrock — Titan Text Embeddings
    "bedrock.amazon.titan-embed-text-v1": 1536,
    "bedrock.amazon.titan-embed-text-v2:0": 1024,
    # Bedrock — Cohere
    "bedrock.cohere.embed-english-v3": 1024,
    "bedrock.cohere.embed-multilingual-v3": 1024,
    # Ollama popular models
    "nomic-embed-text": 768,
    "nomic-embed-text:latest": 768,
    "mxbai-embed-large": 1024,
    "all-minilm": 384,
}

# These patterns are ALWAYS excluded, merged with any user-supplied list.
# ALL directory patterns use **/name/** so they match at ANY depth in the tree.
# Without the **/ prefix, CocoIndex matches only against the root-level name.
BASE_EXCLUDED_PATTERNS: list[str] = [
    # --- Version control ---
    "**/.git/**", "**/.svn/**", "**/.hg/**",
    # --- Python virtualenvs & caches ---
    "**/venv/**", "**/.venv/**",
    "**/env/**",  "**/.env/**",
    "**/__pycache__/**",
    "**/*.pyc", "**/*.pyo", "**/*.pyd",
    "**/.eggs/**", "**/*.egg-info/**", "**/*.egg",
    "**/site-packages/**",              # matches both inside venv/lib and system
    "**/.mypy_cache/**", "**/.ruff_cache/**",
    "**/.pytest_cache/**", "**/.tox/**",
    # --- Node.js / JavaScript ---
    "**/node_modules/**",
    "**/.next/**", "**/.nuxt/**", "**/.svelte-kit/**",
    "**/dist/**", "**/build/**", "**/out/**", "**/output/**",
    "**/.cache/**", "**/.parcel-cache/**", "**/.turbo/**",
    # --- Package managers ---
    "**/vendor/**",                     # Go, PHP (Composer)
    "**/bower_components/**",
    "**/.bundle/**",                    # Ruby bundler
    "**/Pods/**",                       # CocoaPods
    # --- IDE / Editor ---
    "**/.idea/**", "**/.vscode/**", "**/.vs/**",
    # --- Build artefacts ---
    "**/target/**",                     # Rust / Maven
    "**/*.min.js", "**/*.min.css",
    "**/*.map",                         # source-maps
    "**/*.class",                       # Java
    "**/*.o", "**/*.so", "**/*.dll", "**/*.dylib",  # compiled objects
    "**/*.jar", "**/*.war", "**/*.ear",
    # --- Test / coverage ---
    "**/coverage/**", "**/htmlcov/**", "**/.nyc_output/**",
    "**/__snapshots__/**",
    # --- Lock files (large, near-zero semantic value) ---
    "**/*.lock",
    # --- Logs & temp ---
    "**/*.log", "**/*.tmp", "**/*.temp",
    # --- OS noise ---
    "**/.DS_Store", "**/Thumbs.db",
]


def get_configured_embedding_model() -> str:
    """Load and validate the configured embedding model. Raises if not set."""
    settings = load_settings()
    model = (settings.get("embedding_model") or "").strip()
    if not model:
        raise ValueError(
            "Embedding model is not configured. "
            "Please set an embedding model in Settings → Models before indexing."
        )
    return model


def probe_embedding_dim(model: str, settings: dict) -> int:
    """Return the embedding output dimension for *model*.

    For known models the lookup table is used directly — this avoids calling
    the API with no output_dimensionality constraint (which can return the full
    Matryoshka size, e.g. 3072 for Gemini, which exceeds pgvector's HNSW limit).
    For unknown models a live probe is made.
    """
    # Prefer the lookup table for known models (safe, no API call needed)
    known_dim = EMBEDDING_MODEL_DIMS.get(model)
    if known_dim is not None:
        print(f"[index] Resolved dim for '{model}' from lookup table: {known_dim}")
        return known_dim

    # Prefix-match fallback: handles provisioned-throughput suffixes like ":2:8k"
    # that Bedrock appends to base model IDs.  Pick the longest matching prefix.
    prefix_match = None
    prefix_len = 0
    for known_model, dim in EMBEDDING_MODEL_DIMS.items():
        if model.startswith(known_model) and len(known_model) > prefix_len:
            prefix_match = (known_model, dim)
            prefix_len = len(known_model)
    if prefix_match is not None:
        matched_model, matched_dim = prefix_match
        print(f"[index] Resolved dim for '{model}' via prefix match on '{matched_model}': {matched_dim}")
        return matched_dim

    # Unknown model — probe by making one test call
    from core.llm_providers import embed_batch
    try:
        probe_settings = dict(settings)
        new_loop = asyncio.new_event_loop()
        try:
            result = new_loop.run_until_complete(embed_batch(["dimension probe"], model, probe_settings))
        finally:
            new_loop.close()
        # `embed_batch` answers a failed call with zeros, whose length is a
        # default, not the model's width: refuse it (B2a, D163).
        if result and len(result[0]) > 0 and any(result[0]):
            dim = len(result[0])
            print(f"[index] Probed embedding dim for '{model}': {dim}")
            return dim
    except Exception as e:
        print(f"[index] Warning: probe failed ({e})")

    raise ValueError(
        f"Unknown embedding model '{model}' and dimension probe failed. "
        f"Add it to EMBEDDING_MODEL_DIMS in code_indexer.py or use a known model."
    )


def get_embedding_fn(model: str, dim: int):
    """Return (and cache) the cocoindex-registered embedding op for the given model+dim."""
    from core.llm_providers import embed_batch

    cache_key = (model, dim)
    if cache_key in _embedding_fn_cache:
        return _embedding_fn_cache[cache_key]

    # The return type annotation must specify the exact dimension so CocoIndex
    # creates a vector(N) pgvector column instead of falling back to jsonb.
    vector_type = Annotated[NDArray[np.float32], VectorInfo(dim=dim)]
    fn_name = f"embed_{model.replace('-', '_').replace('.', '_')}_{dim}d"

    def _impl(texts: list[str]) -> list[vector_type]:
        cfg = load_settings()
        current_model = (cfg.get("embedding_model") or "").strip() or model
        # Tell the provider (Gemini) to return exactly `dim` dimensions so we
        # never store more floats than the pgvector column was created for.
        cfg["__embed_output_dim"] = dim
        try:
            new_loop = asyncio.new_event_loop()
            try:
                embeddings = new_loop.run_until_complete(embed_batch(texts, current_model, cfg))
            finally:
                new_loop.close()
            _count_embedded(current_model, texts)
        except Exception as e:
            print(f"ERROR: embed call failed: {e}")
            traceback.print_exc()
            embeddings = [[0.0] * dim for _ in range(len(texts))]
        # Safety-truncate to `dim` in case any provider returns extra dims
        return [np.array(e[:dim], dtype=np.float32) for e in embeddings]

    _impl.__name__ = fn_name
    _impl.__qualname__ = fn_name

    if COCOINDEX_AVAILABLE:
        try:
            fn = cocoindex.op.function(batching=True, max_batch_size=100)(_impl)
        except RuntimeError:
            # Already registered under this name — reuse cached plain impl.
            # CocoIndex uses the previously-registered schema for functions with
            # the same name, so this is safe as long as dim hasn't changed.
            fn = _impl
    else:
        fn = _impl

    _embedding_fn_cache[cache_key] = fn
    return fn


def get_table_name(repo_id: str) -> str:
    return f"ci_{repo_id}__emb"


def create_repo_flow(repo_id: str, repo_path: str, included_patterns: list[str], excluded_patterns: list[str]):
    """Dynamically create a CocoIndex flow for a specific repo."""
    if not COCOINDEX_AVAILABLE:
        raise RuntimeError("CocoIndex is not installed.")

    # Merge user patterns with the always-on base exclusions (deduped)
    effective_excluded = sorted(set(BASE_EXCLUDED_PATTERNS) | set(excluded_patterns))
    print(f"[index] Excluded patterns ({len(effective_excluded)}): {effective_excluded}")

    # Validate and resolve embedding model + dimension
    model = get_configured_embedding_model()
    settings = load_settings()
    dim = probe_embedding_dim(model, settings)
    get_embeddings = get_embedding_fn(model, dim)
    print(f"[index] Embedding model='{model}' dim={dim}")

    flow_name = f"ci_{repo_id}"
    if flow_name in _active_flows:
        try:
            _active_flows[flow_name].close()
        except Exception:
            pass
        del _active_flows[flow_name]

    @cocoindex.flow_def(name=flow_name)
    def repo_flow(flow_builder: cocoindex.FlowBuilder, data_scope: cocoindex.DataScope):
        data_scope["files"] = flow_builder.add_source(
            cocoindex.sources.LocalFile(
                path=repo_path,
                included_patterns=included_patterns,
                excluded_patterns=effective_excluded,
            )
        )
        code_embeddings = data_scope.add_collector()

        with data_scope["files"].row() as file:
            file["language"] = file["filename"].transform(
                cocoindex.functions.DetectProgrammingLanguage()
            )
            file["chunks"] = file["content"].transform(
                cocoindex.functions.SplitRecursively(),
                language=file["language"],
                chunk_size=1000,
                min_chunk_size=300,
                chunk_overlap=300,
            )
            with file["chunks"].row() as chunk:
                chunk["embedding"] = chunk["text"].transform(get_embeddings)
                code_embeddings.collect(
                    filename=file["filename"],
                    location=chunk["location"],
                    code=chunk["text"],
                    embedding=chunk["embedding"],
                )

        code_embeddings.export(
            "emb",
            cocoindex.targets.Postgres(),
            primary_key_fields=["filename", "location"],
            vector_indexes=[
                cocoindex.VectorIndexDef(
                    field_name="embedding",
                    metric=cocoindex.VectorSimilarityMetric.COSINE_SIMILARITY,
                )
            ],
        )

    _active_flows[flow_name] = repo_flow
    return repo_flow


def _ensure_database_exists():
    if not COCOINDEX_AVAILABLE:
        return
    db_url = _get_db_url()
    if not db_url:
        # No code-index database is set: none to make, and nothing to say (F1494). An empty one became the admin
        # address "/postgres", and psycopg's "missing "=" after "/postgres"" was printed on every start.
        return
    from urllib.parse import urlparse, urlunparse
    parsed = urlparse(db_url)
    db_name = parsed.path.lstrip("/")
    admin_url = urlunparse(parsed._replace(path="/postgres"))
    try:
        with psycopg.connect(admin_url, autocommit=True) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (db_name,))
                if not cur.fetchone():
                    cur.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(db_name)))
                    print(f"Created database '{db_name}'.")
    except Exception as e:
        print(f"Warning: could not ensure database exists: {e}")


def init_cocoindex():
    if not COCOINDEX_AVAILABLE:
        return
    db_url = _get_db_url()
    if not db_url:
        return  # no code-index database set: nothing tried, nothing said (F1494)
    _ensure_database_exists()
    os.environ["COCOINDEX_DATABASE_URL"] = db_url
    print("CocoIndex init check done.")


def get_index_status(repo_id: str) -> dict:
    if not COCOINDEX_AVAILABLE:
        return {"status": "unavailable", "count": 0}
    db_url = _get_db_url()
    if not db_url:
        return {"status": "unavailable", "count": 0}
    table_name = get_table_name(repo_id)
    try:
        with psycopg.connect(db_url) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT to_regclass(%s);", (f"public.{table_name}",))
                if not cur.fetchone()[0]:
                    return {"status": "pending", "count": 0}
                cur.execute(sql.SQL("SELECT COUNT(*) FROM {}").format(sql.Identifier(table_name)))
                count = cur.fetchone()[0]
                return {"status": "indexed", "count": count}
    except Exception as e:
        print(f"Error checking index {repo_id}: {e}")
        return {"status": "error", "message": str(e), "count": 0}


def _get_current_vector_dim(repo_id: str) -> int | None:
    """Return the vector column dimension currently in the DB, or None if absent."""
    if not COCOINDEX_AVAILABLE:
        return None
    table_name = get_table_name(repo_id)
    db_url = _get_db_url()
    if not db_url:
        return None
    try:
        with psycopg.connect(db_url) as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT atttypmod
                    FROM pg_attribute
                    JOIN pg_class ON pg_class.oid = pg_attribute.attrelid
                    WHERE pg_class.relname = %s
                      AND pg_attribute.attname = 'embedding'
                      AND atttypmod > 0
                """, (table_name,))
                row = cur.fetchone()
                return row[0] if row else None
    except Exception:
        return None


def drop_index(repo_id: str):
    """Drop all tables and CocoIndex metadata for a repo — ensures clean rebuild."""
    if not COCOINDEX_AVAILABLE:
        return
    table_name = get_table_name(repo_id)
    tracking = f"ci_{repo_id}__cocoindex_tracking"
    flow_name = f"ci_{repo_id}"
    try:
        with psycopg.connect(_get_db_url()) as conn:
            with conn.cursor() as cur:
                # Names, never SQL: a repo's id is the client's (F1479's sibling, F1480), so each is quoted as an
                # identifier by psycopg, never pasted in.
                for name in (table_name, tracking):
                    cur.execute(sql.SQL("DROP TABLE IF EXISTS {} CASCADE").format(sql.Identifier(name)))
                # cocoindex_setup_metadata is created lazily by cocoindex.init() —
                # it won't exist on a fresh installation.  Use a SAVEPOINT so a
                # missing table is a silent no-op that doesn't affect the DROPs above.
                cur.execute("SAVEPOINT before_meta_delete;")
                try:
                    cur.execute(
                        "DELETE FROM cocoindex_setup_metadata WHERE flow_name = %s;",
                        (flow_name,),
                    )
                except Exception:
                    cur.execute("ROLLBACK TO SAVEPOINT before_meta_delete;")
            conn.commit()
    except Exception as e:
        print(f"Warning during drop_index({repo_id}): {e}")


async def _write_repo_status(repo_id: str, fields: dict) -> None:
    """`fields` over this repo's row only (F1847): the whole list written from here put back every other repo as read,
    while the screen and its own reads write them too. Nothing when the repo was deleted meanwhile."""
    from core.routes.repos import change_repo

    await change_repo(repo_id, lambda stored: {**stored, **fields})


def _count_embedded(model: str, texts: list[str]) -> None:
    from core.usage_tracker import estimate_tokens

    with _embedded_lock:
        tally = _embedded_this_pass.setdefault(model, [0, 0])
        tally[0] += estimate_tokens(texts)
        tally[1] += len(texts)


def _record_embedded() -> None:
    """One usage row per model for what the pass embedded (F394), on the owner's loop."""
    with _embedded_lock:
        tallies = dict(_embedded_this_pass)
        _embedded_this_pass.clear()
    loop = _owner_loop
    if not tallies or loop is None or loop.is_closed():
        return
    from core import usage_tracker
    from core.providers.registry import provider_for

    for model, (tokens, texts) in tallies.items():
        future = asyncio.run_coroutine_threadsafe(usage_tracker.log_embedding(
            model=model, provider=provider_for(model).id, source="code_index",
            input_tokens=tokens, texts=texts, estimated=True), loop)
        try:
            future.result(timeout=10)
        except Exception as e:
            print(f"Warning: the indexing pass's usage row was not written: {e}")


def _update_repo_status(repo_id: str, **fields):
    """Record indexing progress from the indexer thread.

    Indexing runs in a plain daemon thread with no event loop of its own, so
    the write is submitted to the loop that started it. Running the coroutine
    on a fresh loop here instead would bind the store's engine to a loop that
    dies with the thread, which surfaces much later as "Event loop is closed"
    against whatever unrelated request is running at the time.

    This used to write `backend/data/repos.json` directly — a second writer for
    a collection that had already moved into the store, so indexing status
    updates were going to a file nothing reads.
    """
    loop = _owner_loop
    if loop is None or loop.is_closed():
        return
    with _repos_lock:
        future = asyncio.run_coroutine_threadsafe(_write_repo_status(repo_id, fields), loop)
        try:
            future.result(timeout=10)
        except Exception as e:
            print(f"Warning: could not record repo status for {repo_id}: {e}")


def run_index_task(repo_id: str, repo_path: str, included_patterns: list[str], excluded_patterns: list[str], full_reindex: bool = True):
    if not COCOINDEX_AVAILABLE:
        detail = _coco_import_error or "unknown import error"
        msg = (
            f"CocoIndex not available in the backend venv — indexing skipped.\n"
            f"Import error: {detail}\n"
            f"Fix: run   <synapse-install-dir>/backend/venv/bin/pip install 'cocoindex>=0.3.30,<1.0' psycopg\n"
            f"then restart Synapse.  (Running bare 'pip install cocoindex' installs v1.x\n"
            f"which has an incompatible API. This project requires cocoindex 0.3.x.)"
        )
        print(msg)
        _update_repo_status(repo_id, status="error", error_message=
            f"CocoIndex dependency error: {detail}. "
            f"Install the correct version: pip install 'cocoindex>=0.3.30,<1.0' psycopg "
            f"(into the backend venv), then restart Synapse.")
        return

    stop = _stop_events.setdefault(repo_id, threading.Event())
    stop.clear()  # reset from any previous stop request

    print(f"Starting index builder for {repo_id} (full_reindex={full_reindex})...")
    _update_repo_status(repo_id, status="indexing", error_message=None)
    try:
        if full_reindex:
            print("[index] Step 0: drop stale tables + CocoIndex metadata")
            drop_index(repo_id)
        else:
            # Schema guard: if the embedding dim stored in the DB differs from the currently
            # configured model's dim, a full rebuild is unavoidable (vector columns are fixed-width).
            try:
                model = get_configured_embedding_model()
                settings = load_settings()
                dim = probe_embedding_dim(model, settings)
                current_dim = _get_current_vector_dim(repo_id)
                if current_dim is not None and current_dim != dim:
                    print(f"[index] Embedding dim changed ({current_dim} → {dim}), promoting to full reindex")
                    drop_index(repo_id)
                    full_reindex = True
                else:
                    print("[index] Incremental reindex — tracking table preserved, only changed files will be processed")
            except Exception as e:
                print(f"[index] Schema check failed ({e}), falling back to full reindex")
                drop_index(repo_id)
                full_reindex = True

        if stop.is_set():
            print(f"[index] Stop requested after step 0 — aborting {repo_id}")
            _update_repo_status(repo_id, status="stopped", error_message=None)
            return

        print("[index] Step 1: create_repo_flow")
        repo_flow = create_repo_flow(repo_id, repo_path, included_patterns, excluded_patterns)
        if stop.is_set():
            print(f"[index] Stop requested after step 1 — aborting {repo_id}")
            _update_repo_status(repo_id, status="stopped", error_message=None)
            return

        print("[index] Step 2: cocoindex.init()")
        os.environ["COCOINDEX_DATABASE_URL"] = _get_db_url()
        cocoindex.init()
        if stop.is_set():
            print(f"[index] Stop requested after step 2 — aborting {repo_id}")
            _update_repo_status(repo_id, status="stopped", error_message=None)
            return

        print("[index] Step 3: repo_flow.setup()")
        repo_flow.setup()
        if stop.is_set():
            print(f"[index] Stop requested after step 3 — aborting {repo_id}")
            _update_repo_status(repo_id, status="stopped", error_message=None)
            return

        # update() is a long-running Rust call — we can't interrupt it mid-way,
        # but we check the stop flag immediately after it returns.
        print("[index] Step 4: repo_flow.update()")
        if full_reindex:
            repo_flow.update(full_reprocess=True)
        else:
            repo_flow.update()  # incremental — CocoIndex processes only changed/new files

        if stop.is_set():
            print(f"[index] Stop requested — marking {repo_id} as stopped")
            stats = get_index_status(repo_id)
            _update_repo_status(repo_id, status="stopped",
                                file_count=stats["count"], error_message=None)
            return

        stats = get_index_status(repo_id)
        _update_repo_status(
            repo_id,
            status=stats["status"],
            file_count=stats["count"],
            last_indexed=datetime.now().isoformat(),
            error_message=None,
        )
        print(f"Finished index builder for {repo_id}. Rows indexed: {stats.get('count', 0)}")

    except Exception as e:
        if stop.is_set():
            print(f"[index] Stopped (with exception) for {repo_id}: {e}")
            _update_repo_status(repo_id, status="stopped", error_message=None)
        else:
            print(f"Error running index builder for {repo_id}: {e}")
            traceback.print_exc()
            _update_repo_status(repo_id, status="error", error_message=str(e)[:500])
    finally:
        # Spent whether the pass finished, stopped or failed.
        _record_embedded()
        _active_threads.pop(repo_id, None)
        # Close the CocoIndex flow to release its internal DB connections.
        # Without this, each indexed repo holds persistent connections and
        # eventually exhausts PostgreSQL's max_connections limit.
        flow_name = f"ci_{repo_id}"
        if flow_name in _active_flows:
            try:
                _active_flows[flow_name].close()
            except Exception:
                pass
            del _active_flows[flow_name]


def stop_index(repo_id: str) -> bool:
    """Signal the active index task for *repo_id* to stop. Returns True if a task was running."""
    event = _stop_events.get(repo_id)
    thread = _active_threads.get(repo_id)
    if thread and thread.is_alive():
        if event:
            event.set()
        return True
    return False


def run_index(repo_id: str, repo_path: str, included_patterns: list[str], excluded_patterns: list[str], full_reindex: bool = True):
    global _owner_loop
    try:
        # Captured here, on the caller's thread, because the indexer thread has
        # no loop to find one from. See _update_repo_status.
        _owner_loop = asyncio.get_running_loop()
    except RuntimeError:
        _owner_loop = None

    t = threading.Thread(
        target=run_index_task,
        args=(repo_id, repo_path, included_patterns, excluded_patterns, full_reindex),
        daemon=True,
    )
    _active_threads[repo_id] = t
    t.start()
