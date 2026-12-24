"""
Scrapy signals

These signals are documented in docs/topics/signals.rst. Please don't add new
signals here without documenting them there.
"""

engine_started = object()
engine_stopped = object()
engine_backout = object()
scheduler_empty = object()
spider_opened = object()
spider_idle = object()
spider_closed = object()
spider_error = object()
memusage_warning_reached = object()
request_scheduled = object()
request_dropped = object()
request_reached_downloader = object()
request_left_downloader = object()
response_received = object()
response_downloaded = object()
headers_received = object()
bytes_received = object()
robots_parsed = object()
item_scraped = object()
item_dropped = object()
item_error = object()
feed_slot_closed = object()
feed_exporter_closed = object()
feed_slots_initialized = object()
spider_state_loaded = object()
spider_state_saving = object()

# Request lifecycle signals (for observability)
request_scraping_complete = object()  # After ALL processing for request (in enqueue_scrape finally)
item_processing_complete = object()   # After all items processed with statistics

# Middleware chain processing signals (for observability)
middleware_chain_complete = object()  # After all middlewares in a chain have been processed
middleware_method_complete = object()  # After each individual middleware method completes

# Rate limiting signals (429 Too Many Requests)
spider_rate_limited = object()          # 429 received, engine pausing
spider_rate_limited_resumed = object()  # Engine resumed after rate-limit pause
spider_rate_limited_shutdown = object() # Retry-After exceeds max wait, shutting down

# Engine performance telemetry signals (per-subsystem snapshots)
downloader_state = object()   # Downloader active/queued/transferring/concurrency snapshot
scraper_state = object()      # Scraper queue/active/itemproc/limits snapshot
scheduler_state = object()    # Scheduler pending + slot inprogress snapshot

_signal_args: dict[object, frozenset[str]] = {
    engine_started: frozenset(),
    engine_stopped: frozenset(),
    engine_backout: frozenset({"spider", "reason"}),
    scheduler_empty: frozenset(),
    spider_opened: frozenset({"spider"}),
    spider_idle: frozenset({"spider"}),
    spider_closed: frozenset({"spider", "reason", "error"}),
    spider_error: frozenset({"failure", "response", "spider"}),
    memusage_warning_reached: frozenset(),
    request_scheduled: frozenset({"request", "spider"}),
    request_dropped: frozenset({"request", "spider"}),
    request_reached_downloader: frozenset({"request", "spider"}),
    request_left_downloader: frozenset({"request", "spider"}),
    response_received: frozenset({"response", "request", "spider"}),
    response_downloaded: frozenset({"response", "request", "spider"}),
    headers_received: frozenset({"headers", "body_length", "request", "spider"}),
    bytes_received: frozenset({"data", "request", "spider"}),
    robots_parsed: frozenset({"robotparser", "request", "response"}),
    item_scraped: frozenset({"item", "response", "spider"}),
    item_dropped: frozenset({"item", "response", "spider", "exception"}),
    item_error: frozenset({"item", "response", "spider", "failure"}),
    feed_slot_closed: frozenset({"slot"}),
    feed_exporter_closed: frozenset(),
    feed_slots_initialized: frozenset({"slots"}),
    spider_state_loaded: frozenset({"state"}),
    spider_state_saving: frozenset({"state"}),
    request_scraping_complete: frozenset({"request", "response", "spider"}),
    item_processing_complete: frozenset({
        "request", "response", "spider", "item_count", "items_scraped",
        "items_dropped", "items_errored", "start_time", "duration", "error",
        "pipelines",
    }),
    middleware_chain_complete: frozenset({
        "manager", "method_name", "obj", "args", "middlewares_executed",
        "middleware_count", "start_time", "duration", "error",
    }),
    middleware_method_complete: frozenset({
        "manager_type", "method_name", "middleware_name", "duration", "error",
    }),
    spider_rate_limited: frozenset({"spider", "duration", "request"}),
    spider_rate_limited_resumed: frozenset({"spider", "duration"}),
    spider_rate_limited_shutdown: frozenset({"spider", "duration", "request"}),
    downloader_state: frozenset({
        "spider", "active", "queued", "transferring", "total_concurrency",
        "slot_count",
    }),
    scraper_state: frozenset({
        "spider", "queue", "active_count", "active_size", "max_active_size",
        "itemproc_size", "concurrent_items",
    }),
    scheduler_state: frozenset({"spider", "has_pending", "slot_inprogress"}),
}
"""Arguments that each signal sends, used to catch handlers that declare an
argument their signal never sends. ``signal`` and ``sender`` are omitted
because every signal sends them.
"""
