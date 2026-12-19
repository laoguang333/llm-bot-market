"""Schedule independent markets while keeping an open worker on its product."""

from collections import Counter, defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from itertools import chain
from threading import Lock


def dispatch(jobs, workers, run_batch):
    """A job starts with the product code. One run_batch owns one process.

    Keep using the worker's loaded archive while work for it is available.
    When its product is done, help with another product instead of waiting
    for a fixed partition. Never split a job's shared opening or retime it.
    """
    pending = defaultdict(deque)
    for job in jobs:
        pending[job[0]].append(job)
    active = Counter()
    lock = Lock()

    def drain(queue):
        while True:
            with lock:
                if not queue:
                    return
                job = queue.popleft()
            yield job

    def worker():
        while True:
            with lock:
                if not pending:
                    return
                code = max(pending, key=lambda c: len(pending[c]) / (active[c] + 1))
                queue = pending[code]
                if not queue:
                    return
                first = queue.popleft()
                active[code] += 1
            try:
                run_batch(chain((first,), drain(queue)))
            except Exception:
                # No more launches after a failed market. Other workers
                # finish whatever they already sent to their Rust process.
                with lock:
                    for other in pending.values():
                        other.clear()
                raise
            finally:
                with lock:
                    active[code] -= 1

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(worker) for _ in range(min(len(jobs), workers))]
        for future in futures:
            future.result()
