"""Private project capacity control. Write only the allowlisted JSON record."""
import json
from pathlib import Path
import subprocess

import stage_control as control
try:
    import inference_capacity as config
except ImportError:
    import importlib.util
    spec = importlib.util.spec_from_file_location("inference_capacity", Path(__file__).resolve().parents[1] / "plugins/omniduplex_native/inference_capacity.py")
    config = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(config)


class CapacityStore:
    def __init__(self, project, profile, inventory_profile, root=Path('/capacity-state'), runner=control.run):
        self.project, self.profile, self.inventory_profile = project, profile, inventory_profile
        self.root, self.runner = root, runner

    def inspect(self, include_loaded=False):
        record = config.read(self.root, self.project, self.profile)
        inventory = control.inventory(self.project, self.inventory_profile, self.runner)
        rows = []
        services = sorted({'head', *config.NATIVE[self.profile], *config.API} & {r['service'] for r in inventory})
        for service in services:
            try:
                maximum = config.max_value(self.profile, service)
            except ValueError:
                continue
            replicas = [r for r in inventory if r['service'] == service]
            value = loaded_revision = startup = None
            if len(replicas) == 1 and replicas[0]['running'] and replicas[0]['external'] != '1':
                target = replicas[0]
                try:
                    data = json.loads(self.runner(['exec', target['id'], 'python', '-m', 'omniduplex_native.inference_capacity']))
                    if (set(data) == {'project','profile','service','revision','value','startup'}
                            and data['project'] == self.project and data['profile'] == self.profile and data['service'] == service
                            and type(data['revision']) is int and 0 <= data['revision'] <= record['revision']
                            and type(data['value']) is int and 1 <= data['value'] <= maximum
                            and type(data['startup']) is int and 1 <= data['startup'] <= maximum):
                        value, loaded_revision, startup = data['value'], data['revision'], data['startup']
                except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, control.Rejected):
                    pass
            rows.append({'service': service, 'startup': record['values'].get(service, startup), 'effective': value,
                         'loaded_revision': loaded_revision, 'maximum': maximum, 'editable': value is not None})
            if include_loaded:
                rows[-1]['loaded_startup'] = startup
        return {'project': self.project, 'profile': self.profile, 'revision': record['revision'], 'rows': rows}

    def save(self, body):
        if (not isinstance(body, dict) or set(body) != {'service', 'value', 'revision'}
                or type(body['revision']) is not int or type(body['service']) is not str):
            raise control.Rejected('invalid_capacity_request')
        service, value = body['service'], body['value']
        config.validate_values(self.profile, {service: value})
        observed = self.inspect(include_loaded=True)
        if observed['revision'] != body['revision']:
            raise control.Rejected('stale_capacity_revision')
        row = next((r for r in observed['rows'] if r['service'] == service), None)
        if row is None or not row['editable']:
            raise control.Rejected('capacity_readback_unavailable')
        record = config.read(self.root, self.project, self.profile)
        if record['revision'] != body['revision']:
            raise control.Rejected('stale_capacity_revision')
        if row['startup'] != value:
            # Retain previous known runtime numbers per target, not another untested pending value.
            record['previous'][service] = row['loaded_startup']
            record['values'][service] = value
            record['revision'] += 1
            config.write(self.root, record)
        # A single authenticated runtime snapshot suffices: the operation
        # changes only startup state, not the actual running process. Do not
        # re-run serial Docker exec against every Stage after writing; that
        # can exhaust the caller deadline after the record has been saved.
        observed['revision'] = record['revision']
        for item in observed['rows']:
            item.pop('loaded_startup', None)
            if item['service'] in record['values']:
                item['startup'] = record['values'][item['service']]
        return observed

    def guard_restart(self, service):
        if service not in config.NATIVE.get(self.profile, {}):
            return
        record = config.read(self.root, self.project, self.profile)
        native = config.native_targets(record)
        if native:
            rows = {r['service']: r for r in self.inspect()['rows']}
            if any(not config.native_loaded_matches(record, key, {'service':key, 'value':rows.get(key, {}).get('effective')}) for key in native):
                raise control.Rejected('pipeline_restart_required')

    def rollback(self, service):
        config.max_value(self.profile, service)
        record = config.read(self.root, self.project, self.profile)
        if service not in record['previous'] or service not in record['values']:
            raise control.Rejected('capacity_rollback_unavailable')
        before, after = record['values'][service], record['previous'][service]
        if before != after:
            record['values'][service] = after
            record['revision'] += 1
            config.write(self.root, record)
        return {'service':service, 'before':before, 'after':after, 'revision':record['revision']}

    def restart(self, project, profile, service, replica, started_at):
        import stage_control_agent
        with stage_control_agent.maintenance_lock(stage_control_agent.MAINTENANCE_LOCK):
            self.guard_restart(service)
            return control.restart(project, profile, service, replica, started_at)
