"""An in-memory SRSDatabase is safe to share across threads (tunatale-fcbq).

``SRSDatabase(":memory:")`` hands ONE sqlite connection to every caller, and
tests drive it from worker threads (``asyncio.to_thread`` via ``gather``). Two
threads stepping the same connection at once raise
``sqlite3.InterfaceError: bad parameter or other API misuse``. A file database
opens a connection per call, so this is a test-fixture hazard, not production.
"""

from concurrent.futures import ThreadPoolExecutor


def test_concurrent_reads_and_writes_on_one_in_memory_db_do_not_collide(srs_db):
    def work(i: int) -> None:
        for _ in range(200):
            srs_db.langeek_image_fingerprints(exclude_collocation_id=i)
            srs_db.set_media_fingerprints({})

    with ThreadPoolExecutor(max_workers=8) as pool:
        for f in [pool.submit(work, i) for i in range(8)]:
            f.result()
