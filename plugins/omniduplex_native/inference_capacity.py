"""Typed per-Compose-project startup capacity overrides (never arbitrary env/YAML).

A deployment can still start without Console or Agent. Invalid override records
fall back to the original operator-owned profile rather than preventing startup.
"""
import json
import os
from pathlib import Path
import re
import secrets
import tempfile

PROJECT = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
NATIVE = {"cascade_judge_9b": {"asr": 0, "judge": 1, "llm": 2, "talker": 3, "code2wav": 4},
          "cascade_shared": {"asr": 0, "judge": 1, "llm": 2, "talker": 3, "code2wav": 4}}
API = {"asr-api": "OMNI_ASR_API_MAX_CONCURRENT", "llm-api": "OMNI_LLM_API_MAX_CONCURRENT",
       "tts-api": "OMNI_TTS_API_MAX_CONCURRENT"}
RUNTIME_ROOT = Path('/config/capacity-state')
REPORT = Path('/run/omniduplex-capacity.json')
BOOT = Path('/run/omniduplex-stage-capacity-boot.json')


def max_value(profile, service):
    if service == 'head' and profile in NATIVE:
        return 1024
    if service in NATIVE.get(profile, {}):
        return 1024
    if profile in ('cascade_judge_9b', 'cascade_shared') and service in API:
        return 128
    raise ValueError('unsupported_capacity_target')


def validate_values(profile, values):
    if not isinstance(values, dict) or len(values) > 9:
        raise ValueError('invalid_capacity_values')
    if any(type(v) is not int or not 1 <= v <= max_value(profile, k) for k, v in values.items()):
        raise ValueError('invalid_capacity_value')
    return values


def record_path(root, project):
    if not isinstance(project, str) or PROJECT.fullmatch(project) is None:
        raise ValueError('invalid_project')
    return Path(root) / (project + '.json')


def read(root, project, profile):
    path = record_path(root, project)
    try:
        # A symlink is not an authorised project configuration file.
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
            raw = stream.read(8193)
    except FileNotFoundError:
        return {'version': 1, 'project': project, 'profile': profile, 'revision': 0, 'values': {}, 'previous': {}}
    if len(raw) > 8192:
        raise ValueError('capacity_record_too_large')
    data = json.loads(raw)
    if (not isinstance(data, dict) or set(data) != {'version', 'project', 'profile', 'revision', 'values', 'previous'}
            or type(data['version']) is not int or data['version'] != 1 or data['project'] != project
            or data['profile'] != profile or type(data['revision']) is not int or not 0 <= data['revision'] < 2**53):
        raise ValueError('invalid_capacity_record')
    validate_values(profile, data['values']); validate_values(profile, data['previous'])
    return data


def write(root, data):
    path = record_path(root, data['project'])
    validate_values(data['profile'], data['values']); validate_values(data['profile'], data['previous'])
    # The directory is a fixed dedicated mount, not an arbitrary path from a request.
    fd, temp = tempfile.mkstemp(prefix='.capacity-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump(data, stream, separators=(',', ':'), sort_keys=True)
            stream.flush(); os.fsync(stream.fileno())
        os.replace(temp, path)
        dfd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def configured(root=RUNTIME_ROOT):
    project, profile = os.getenv('OMNI_CAPACITY_PROJECT'), os.getenv('OMNI_CAPACITY_PROFILE')
    if profile not in NATIVE or not project:
        return None
    try:
        return read(root, project, profile)
    except (OSError, ValueError, TypeError):
        # An invalid/corrupt optional record may not change the operator baseline.
        return None


def native_targets(record):
    """Only the Head and GPU-native Stage overrides need a coordinated restart."""
    allowed = {'head', *NATIVE[record['profile']]}
    return {k:v for k,v in record['values'].items() if k in allowed}


def native_loaded_matches(record, service, observed):
    desired = native_targets(record)
    return service in desired and observed.get('service') == service and observed.get('value') == desired[service]


def apply_native(config, record):
    if record is None:
        return False
    expected = 'omniduplex_cascade_judged'
    if config.get('pipeline') != expected:
        return False
    changed = False
    for service, value in record['values'].items():
        if service == 'head':
            config['duplex_session']['max_sessions'] = value
            changed = True
        elif service in NATIVE[record['profile']]:
            for stage in config['stages']:
                if stage.get('stage_id') == NATIVE[record['profile']][service] and stage.get('backend') != 'api':
                    stage['max_num_seqs'] = value
                    changed = True
    return changed


def api_override(name, baseline):
    service = next((k for k, env in API.items() if env == name), None)
    record = configured()
    if service and os.getenv('OMNI_CAPACITY_PROJECT') and os.getenv('OMNI_CAPACITY_PROFILE') in NATIVE:
        os.environ['OMNI_CAPACITY_SERVICE'] = service
        os.environ['OMNI_CAPACITY_LOADED_REVISION'] = str(record['revision'] if record else -1)
    value = record['values'].get(service, baseline) if record else baseline
    os.environ['OMNI_CAPACITY_STARTUP_VALUE'] = str(value)
    return value


def process_start(pid):
    # Linux /proc stat starttime identifies PID reuse across container restarts.
    text = Path(f'/proc/{pid}/stat').read_text()
    return text.rsplit(')', 1)[1].split()[19]


def _boot_identity(service=None):
    data = json.loads(BOOT.read_text())
    if (data['project'] != os.getenv('OMNI_CAPACITY_PROJECT')
            or data['profile'] != os.getenv('OMNI_CAPACITY_PROFILE')
            or data['service'] != (service or os.getenv('OMNI_CAPACITY_SERVICE'))
            or data['start'] != process_start(data['pid'])
            or type(data['revision']) is not int
            or not isinstance(data['nonce'], str) or not re.fullmatch(r'[0-9a-f]{32}', data['nonce'])):
        raise ValueError('stale_stage_capacity_boot')
    return {k: data[k] for k in ('project', 'profile', 'service', 'revision', 'nonce')}


def _seed_boot(project, profile, service, revision):
    if revision < 0 or service not in NATIVE.get(profile, {}):
        return
    try:
        pid = os.getpid()
        data = {'project':project, 'profile':profile, 'service':service, 'revision':revision,
                'nonce':secrets.token_hex(16), 'pid':pid, 'start':process_start(pid)}
        path = BOOT.with_name(BOOT.name + '.' + str(pid))
        path.write_text(json.dumps(data, separators=(',', ':')))
        os.replace(path, BOOT)
    except (OSError, ValueError, IndexError):
        # Legacy startup must remain possible; new individual apply will fail closed.
        pass


def add_registration_capacity(serialized):
    if not isinstance(serialized, dict):
        return serialized
    try:
        boot = _boot_identity()
    except (OSError, ValueError, TypeError, KeyError, IndexError):
        return serialized
    return {**serialized, '_od_stage_capacity': boot}


def report_loaded(value, kind):
    """Called only after actual runtime admission/scheduler construction."""
    project, profile = os.getenv('OMNI_CAPACITY_PROJECT'), os.getenv('OMNI_CAPACITY_PROFILE')
    service = os.getenv('OMNI_CAPACITY_SERVICE')
    if kind == 'stage' and os.getenv('_OD_CLUSTER_PIPELINE'):
        from omniduplex_native.cluster_ops import scheduler_loaded
        scheduler_loaded(value)
        return
    if kind == 'stage' and os.getenv('OMNI_NATIVE_ROLE') == 'worker':
        from omniduplex_native.remote_stages import scheduler_loaded
        scheduler_loaded()
    if (not project or profile not in NATIVE or not service
            or kind != ('head' if service == 'head' else 'worker' if service in API else 'stage')):
        return
    try:
        if type(value) is not int or not 1 <= value <= max_value(profile, service):
            return
        pid = os.getpid()
        revision = int(os.environ.get('OMNI_CAPACITY_LOADED_REVISION', '-1'))
        if revision < 0:
            return
        startup = int(os.environ.get('OMNI_CAPACITY_STARTUP_VALUE', '0'))
        if not 1 <= startup <= max_value(profile, service):
            return
        data = {'project': project, 'profile': profile, 'service': service,
                'revision': revision, 'value': value, 'startup': startup, 'pid': pid, 'start': process_start(pid)}
        if kind == 'stage':
            try:
                identity = _boot_identity()
                if identity['revision'] == revision:
                    data['nonce'] = identity['nonce']
            except (OSError, ValueError, TypeError, KeyError, IndexError):
                pass
        # Container-private /run, no shared stage-tmp visibility.
        temp = REPORT.with_name(REPORT.name + '.' + str(pid))
        temp.write_text(json.dumps(data, separators=(',', ':')))
        os.replace(temp, REPORT)
    except (OSError, ValueError, IndexError):
        # Monitoring cannot prevent a deployment from starting.
        return


def loaded(stage_contract=False):
    data = json.loads(REPORT.read_text())
    if (data['project'] != os.getenv('OMNI_CAPACITY_PROJECT') or
            data['profile'] != os.getenv('OMNI_CAPACITY_PROFILE') or
            data['start'] != process_start(data['pid'])):
        raise ValueError('stale_capacity_report')
    result = {k: data[k] for k in ('project','profile','service','revision','value','startup')}
    if stage_contract:
        boot = _boot_identity(data['service'])
        if (data.get('nonce') != boot['nonce'] or data['revision'] != boot['revision'] or data['service'] != boot['service']):
            raise ValueError('stage_capacity_boot_unverified')
        result['nonce'] = boot['nonce']
    return result


def configure_native(config, argv):
    project, profile = os.getenv('OMNI_CAPACITY_PROJECT'), os.getenv('OMNI_CAPACITY_PROFILE')
    if not project or profile not in NATIVE or '--stage-id' not in argv:
        return False
    stage_id = argv[argv.index('--stage-id')+1]
    service = 'head' if stage_id == 'none' else next((k for k, i in NATIVE[profile].items() if str(i) == stage_id), None)
    if service is None:
        return False
    record = configured()
    os.environ['OMNI_CAPACITY_SERVICE'] = service
    os.environ['OMNI_CAPACITY_LOADED_REVISION'] = str(record['revision'] if record else -1)
    # A headless Stage consumes only its own saved capacity. Head retains
    # the complete startup plan; independent reattachment negotiates the one
    # authorized scheduler field, not unrelated pending settings.
    selected = record if service == "head" or record is None else {**record, "values": {service: record["values"][service]} if service in record["values"] else {}}
    changed = apply_native(config, selected)
    if service == 'head':
        startup = config.get('duplex_session', {}).get('max_sessions')
    else:
        startup = next((stage.get('max_num_seqs') for stage in config.get('stages', []) if stage.get('stage_id') == NATIVE[profile][service]), None)
    if type(startup) is int and 1 <= startup <= max_value(profile, service):
        os.environ['OMNI_CAPACITY_STARTUP_VALUE'] = str(startup)
    else:
        os.environ.pop('OMNI_CAPACITY_STARTUP_VALUE', None)
    if service != 'head':
        _seed_boot(project, profile, service, record['revision'] if record else -1)
    return changed


if __name__ == '__main__':
    try:
        import sys
        if sys.argv[1:] == ["--head-contract"]:
            from omniduplex_native.stage_capacity_contract import loaded_head_contract
            result = loaded_head_contract()
        elif sys.argv[1:] == ["--stage-contract"]:
            result = loaded(stage_contract=True)
        elif not sys.argv[1:]:
            result = loaded()
        else:
            raise ValueError("unsupported_capacity_readback")
        print(json.dumps(result, separators=(',', ':')))
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        raise SystemExit(1) from None
