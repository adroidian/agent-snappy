"""Optional bridge for hosts with an authenticated conversation. No account setup."""
from pathlib import Path
from threading import Lock
import re

from fabrication import printer_config, u1
import snappy_approval


def attended_handler(resolve, current, transport):
    """Bind trusted host functions, not model-supplied code, paths, identities or events.

    resolve(job_id) returns (preflight_path, reviewed_revision, reviewed_sha256)
    from the host's private, active operator job ledger. current() returns Route.
    transport(route) builds a trusted snappy_approval.Transport for that route.
    """
    config = printer_config()
    u1.require(config is not None, 'Missing printer config')
    pinned = u1.load(config)
    client = u1.Client(u1.config(config))
    lock = Lock()

    def request(job_id, revision, sha256):
        u1.require(lock.acquire(blocking=False), 'Another request is active')
        try:
            u1.require(re.fullmatch(r'[a-zA-Z0-9_-]{1,128}', job_id), 'Invalid job reference')
            route = current()
            path, expected_revision, expected_sha = resolve(job_id)
            u1.require((revision, sha256) == (expected_revision, expected_sha), 'Review mismatch')
            path = Path(path).resolve(strict=True)
            u1.require(path.is_relative_to(config.parent/'.snappy-kit'), 'Not a kit receipt')
            channel = transport(route)
            u1.require(current() == route and printer_config() == config, 'Host changed')
            result = snappy_approval.attended(client, config, path, revision, sha256,
                                              route, channel, pinned=pinned)
            return {k:result[k] for k in ('job','sha256','started_verified')}
        finally:
            lock.release()
    return request
