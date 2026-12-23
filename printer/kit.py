"""Optional trusted-local facade over snappy_u1; no start operation.

The caller authorizes uploads by invoking stage_print. Config and work are
host-owned paths, never model-supplied receipt paths. Returned receipt_path is
for the trusted host's existing approval flow, not an authorization to start.
Driver Hold/I/O/validation exceptions propagate; ambiguous uploads are not retried.
Material labels are configured declarations, not physical spool identification.
"""
from pathlib import Path
import re
import uuid

import snappy_u1 as driver


OPERATIONS = frozenset({
    'get_printer_status', 'get_materials', 'get_print_progress',
    'stage_print', 'preflight_print',
})
_JOB_ID = re.compile(r'[0-9a-f]{32}')


def _client(config: Path):
    return driver.Client(driver.config(config))


def get_printer_status(config: Path, work: Path) -> dict:
    """Read telemetry even when busy; only preflight evaluates readiness."""
    return {'status': _client(config).status(),
            'required_tools': list(driver.TOOLS), 'start_authorized': False}


def get_materials(config: Path, work: Path) -> dict:
    client = _client(config)
    status = client.status()
    return {'materials': dict(client.c['materials']),
            'material_source': 'configured_declarations',
            'physical_materials_verified': False,
            'telemetry': {k: v for k, v in status.items()
                          if k.startswith(('filament_feed ', 'filament_motion_sensor '))},
            'required_tools': list(driver.TOOLS), 'start_authorized': False}


def get_print_progress(config: Path, work: Path) -> dict:
    client = _client(config)
    client.identity()
    status = client.request(
        'GET', '/printer/objects/query?print_stats=state,filename,total_duration,print_duration'
        '&virtual_sdcard=progress,is_active,file_position,file_size'
        '&display_status=progress')['status']
    return {'status': status, 'start_authorized': False}


def stage_print(config: Path, work: Path, gcode: Path, *, expected_sha256=None) -> dict:
    """Upload without starting; allocate an exclusive, private local job record."""
    client = _client(config)
    root = Path(work).resolve()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    job_id = uuid.uuid4().hex
    directory = root / job_id
    directory.mkdir(mode=0o700)  # No overwrite, including on an ID collision.
    receipt_path = directory / 'stage.json'
    receipt = driver.stage(client, gcode, receipt_path, expected_sha256=expected_sha256)
    return {'job_id': job_id, 'receipt_path': str(receipt_path),
            'stage_receipt_path': str(receipt_path), 'receipt': receipt,
            'start_authorized': False}


def preflight_print(config: Path, work: Path, job_id: str) -> dict:
    """Recheck this staged job, minting a fresh receipt for existing approval gates."""
    driver.require(isinstance(job_id, str) and _JOB_ID.fullmatch(job_id) is not None,
                   'Invalid job_id')
    root = Path(work).resolve()
    directory = root / job_id
    driver.require(not directory.is_symlink() and directory.is_dir(), 'Unknown local job_id')
    stage_path = directory / 'stage.json'
    driver.require(not stage_path.is_symlink() and stage_path.is_file(), 'Missing local stage receipt')
    receipt_path = directory / ('preflight-' + uuid.uuid4().hex + '.json')
    receipt = driver.preflight(_client(config), stage_path, receipt_path)
    return {'job_id': job_id, 'receipt_path': str(receipt_path),
            'preflight_receipt_path': str(receipt_path),
            'stage_receipt_path': str(stage_path), 'receipt': receipt,
            'start_authorized': False}


def call(operation: str, config: Path, work: Path, job_id: str | None = None,
         gcode: Path | None = None, *, expected_sha256=None) -> dict:
    """Dispatch only the five optional operations; reject unused/ambiguous inputs.

    stage_print needs gcode and assigns job_id. preflight_print needs that job_id.
    All other operations are read-only. No start/approval bypass is exposed.
    """
    driver.require(isinstance(operation, str) and operation in OPERATIONS,
                   'Unsupported printer kit operation')
    if operation == 'stage_print':
        if gcode is None or job_id is not None:
            raise driver.Hold('stage_print requires gcode and assigns its own job_id')
        return stage_print(config, work, gcode, expected_sha256=expected_sha256)
    driver.require(expected_sha256 is None, 'Digest only applies to stage_print')
    if operation == 'preflight_print':
        if job_id is None or gcode is not None:
            raise driver.Hold('preflight_print requires job_id only')
        return preflight_print(config, work, job_id)
    driver.require(job_id is None and gcode is None, 'Unexpected job_id or gcode')
    readers = {'get_printer_status': get_printer_status,
               'get_materials': get_materials, 'get_print_progress': get_print_progress}
    return readers[operation](config, work)
