"""The repo list's read writes what it settles only over the status it read (F1847).

GET /api/repos settles statuses as it reads: a repo left "indexing" with no live indexer thread (a restart) becomes
"stopped", and with code embedding off one left in "error" becomes "pending". It wrote those over whatever was stored
by then, so a status the indexer set meanwhile ("indexed" as a pass ends, "indexing" as one starts) was put back to
the one this read settled. Now each settled field is written only while the stored status is still the one the read
settled from; otherwise what is stored stands, and the list answers with it.

The other writer starts just before the read's first write reaches the store (`tests/_fakes/meanwhile.py`): the
indexer in this process, through the repo store's own one-step write (it waits for the read's write and lands after
it), or another process writing the row directly.
"""
from __future__ import annotations

import pytest

from tests._fakes.meanwhile import BY, finished, lands_before_the_first_write, written_elsewhere

REPO = {"id": "repo_harbor", "name": "Harbor & Pine site", "path": "/srv/harbor-pine", "file_count": 0}

#: (status left stored, embedding on, what the indexer sets meanwhile)
CASES = {
    "an-index-ended-meanwhile": ("indexing", True, {"status": "indexed", "file_count": 12}),
    "a-reindex-began-meanwhile": ("error", False, {"status": "indexing"}),
}


async def _stored() -> dict:
    from core.routes import repos

    return next(r for r in await repos.load_repos() if r["id"] == REPO["id"])


@pytest.mark.parametrize("case", list(CASES))
@pytest.mark.parametrize("by", BY)
async def test_a_status_set_meanwhile_is_kept_and_shown(monkeypatch, by, case):
    import services.code_indexer as indexer
    from core.routes import repos

    left, embedding, meanwhile = CASES[case]
    await repos.put_repo({**REPO, "status": left})
    monkeypatch.setattr(repos, "load_settings", lambda *a, **k: {"embed_code": embedding})
    monkeypatch.setattr(indexer, "_active_threads", {})   # after a restart: no thread holds any repo

    async def the_indexer_writes():
        if by == "this-process":
            await indexer._write_repo_status(REPO["id"], meanwhile)
        else:
            await written_elsewhere("repos", REPO["path"], {**await _stored(), **meanwhile})

    landed = lands_before_the_first_write(monkeypatch, the_indexer_writes)
    shown = next(r for r in await repos.get_repos() if r["id"] == REPO["id"])
    await finished(landed)

    stored = await _stored()
    assert {k: stored[k] for k in meanwhile} == meanwhile, f"the read's settled status was written over: {stored}"
    if by == "another-process":
        # Landed before the read's write: the list says what is stored, not what the read had settled.
        assert shown["status"] == meanwhile["status"]


@pytest.mark.parametrize("case", list(CASES))
async def test_with_nothing_written_meanwhile_the_read_settles_as_before(monkeypatch, case):
    import services.code_indexer as indexer
    from core.routes import repos

    left, embedding, _ = CASES[case]
    await repos.put_repo({**REPO, "status": left})
    monkeypatch.setattr(repos, "load_settings", lambda *a, **k: {"embed_code": embedding})
    monkeypatch.setattr(indexer, "_active_threads", {})
    settled = "stopped" if embedding else "pending"
    shown = next(r for r in await repos.get_repos() if r["id"] == REPO["id"])
    assert shown["status"] == (await _stored())["status"] == settled
