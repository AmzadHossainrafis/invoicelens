"""RQ worker: `python -m app.worker` (what docker compose runs).

The same as `rq worker --with-scheduler documents`, except that logging is set up first, so
the worker's own lines (job started, job OK, retries) use the InvoiceLens format, text or JSON,
like the API's. RQ adds its own log handler only when none is set up already.
"""
from rq import Worker

from .config import settings
from .jobs import get_queue, redis_conn
from .logging_setup import setup_logging


def main() -> None:
    setup_logging()
    # with_scheduler: RQ runs delayed retries (Retry interval) only when a scheduler is running
    Worker([get_queue()], connection=redis_conn()).work(with_scheduler=True,
                                                         logging_level=settings.log_level.upper())


if __name__ == "__main__":
    main()
