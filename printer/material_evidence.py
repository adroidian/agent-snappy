"""Advisory U1 evidence. Never consumed by preflight or dispatch."""
import time

import snappy_u1 as driver

WINDOW_S = 5


def mapping(value):
    return value if isinstance(value, dict) else {}


def event(snapshot):
    value = mapping(snapshot).get('eventtime')
    return value if type(value) in (int, float) and 0 <= value < 1e12 else None


def freshness(first, second, elapsed):
    # Moonraker eventtime is controller monotonic time, NOT Unix time.
    if elapsed > WINDOW_S:
        return 'stale'
    if first is None or second is None or second <= first:
        return 'unknown'
    return 'stale' if second - first > WINDOW_S else 'recent'


def boolean(value):
    return value if type(value) is bool else None


def token(value):
    return value if isinstance(value, str) and 0 < len(value) <= 64 and value.isprintable() else None


def classify(motion, feed, age):
    sensed = feed['filament_detected']
    issues = []
    if age != 'recent':
        issues.append('snapshot_' + age)
    if motion is None or None in feed.values():
        issues.append('missing_or_invalid_sensor_data')
    if feed['module_exist'] is False:
        issues.append('module_absent')
    if feed['channel_error'] not in (None, 'ok'):
        issues.append('channel_not_ok')
    if feed['channel_state'] not in (None, 'load_finish'):
        issues.append('load_not_confirmed')
    if motion is not None and sensed is not None and motion != sensed:
        issues.append('sensors_disagree')
    if age != 'recent':
        presence = 'unknown'
    elif 'sensors_disagree' in issues:
        presence = 'conflict'
    elif issues:
        presence = 'unknown'
    elif motion:
        presence = 'detected'
    else:
        presence = 'not_detected'
        issues.append('declared_load_not_detected')
    return presence, issues


def reconcile(client):
    start = time.monotonic()
    snapshot = mapping(client.status_snapshot())  # includes pinned controller identity
    first = event(snapshot)
    second = None
    if first is not None:
        check = mapping(client.request('GET', '/printer/objects/query?webhooks=state'))
        if mapping(mapping(check.get('status')).get('webhooks')).get('state') == 'ready':
            second = event(check)
    age = freshness(first, second, time.monotonic() - start)
    status = mapping(snapshot.get('status'))
    if mapping(status.get('webhooks')).get('state') != 'ready' and age == 'recent':
        age = 'unknown'
    return describe(client, status, age, first, second)


def describe(client, status, age, first, second):
    materials = dict(client.c['materials'])
    telemetry = {}
    slots = []
    for i in driver.TOOLS:
        sensor = f'filament_motion_sensor e{i}_filament'
        side = 'filament_feed ' + ('left' if i < 2 else 'right')
        extruder = f'extruder{i}'
        motion = boolean(mapping(status.get(sensor)).get('filament_detected'))
        raw = mapping(mapping(status.get(side)).get(extruder))
        feed = {key: boolean(raw.get(key)) for key in ('filament_detected', 'module_exist')}
        feed.update({key: token(raw.get(key)) for key in ('channel_error', 'channel_state')})
        telemetry[sensor] = {'filament_detected': motion}
        telemetry.setdefault(side, {})[extruder] = feed
        presence, issues = classify(motion, feed, age)
        slots.append(dict(slot=i+1, tool=f'T{i}', declared=materials[str(i)],
                          motion_detected=motion, feeder=feed, presence=presence, issues=issues,
                          observed_material=None, observed_color=None, spool_id=None,
                          remaining_g=None, sufficient=None, estimated_need=None))
    return dict(materials=materials, material_source='configured_declarations',
                telemetry=telemetry, slots=slots, job=None, required_tools=list(driver.TOOLS),
                snapshot=dict(freshness=age, eventtime=first, reference_eventtime=second,
                              window_s=WINDOW_S, received_unix_s=time.time()),
                physical_materials_verified=False, readiness=None, start_authorized=False,
                scope='Point-in-time query only; sensor update age and firmware consumption unknown. '
                      'Verify actual loads, amounts and all four tools in person. Not preflight.')
