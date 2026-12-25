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

    @staticmethod
    def _generation(row):
        return [row['id'], row['started']]

    def _head_contract(self, head):
        data = json.loads(self.runner(['exec', head['id'], 'python', '-m',
            'omniduplex_native.inference_capacity', '--head-contract']))
        if (set(data) != {'protocol', 'project', 'profile', 'stages'}
                or type(data['protocol']) is not int or data['protocol'] != 1 or data['project'] != self.project or data['profile'] != self.profile
                or not isinstance(data['stages'], dict)):
            raise ValueError('invalid_head_capacity_contract')
        return data['stages']

    def _inventory(self, service):
        rows = control.inventory(self.project, self.inventory_profile, self.runner)
        heads = [r for r in rows if r['service'] == 'head' and r['running'] and r['external'] != '1']
        targets = [r for r in rows if r['service'] == service and r['running'] and r['external'] != '1']
        if len(heads) != 1 or len(targets) != 1:
            raise ValueError('ambiguous_capacity_inventory')
        peers = {r['service']: self._generation(r) for r in rows
                 if r['service'] in {*config.NATIVE[self.profile], *config.API} and r['service'] != service and r['running']}
        if len(peers) != sum(r['service'] in {*config.NATIVE[self.profile], *config.API} and r['service'] != service and r['running'] for r in rows):
            raise ValueError('ambiguous_capacity_peers')
        return heads[0], targets[0], peers

    def guard_restart(self, service):
        """Return only a pending target's immutable capacity verification plan."""
        if service not in config.NATIVE.get(self.profile, {}):
            return None
        try:
            record = config.read(self.root, self.project, self.profile)
        except (OSError, ValueError, TypeError, KeyError):
            raise control.Rejected('invalid_capacity_record') from None
        desired = record['values'].get(service)
        # Preserve the previous coordinated guard for unverified legacy profiles.
        if self.profile not in ('cascade_shared', 'cascade_judge_9b'):
            rows = {r['service']: r for r in self.inspect()['rows']}
            if any(not config.native_loaded_matches(record, key, {'service':key, 'value':rows.get(key, {}).get('effective')})
                   for key in config.native_targets(record)):
                raise control.Rejected('pipeline_restart_required')
            return None
        if desired is None:
            return None
        rows = {r['service']: r for r in self.inspect()['rows']}
        already_loaded = rows.get(service, {}).get('effective') == desired
        try:
            head, target, peers = self._inventory(service)
            contract = self._head_contract(head).get(service)
            if not isinstance(contract, dict) or set(contract) != {'value','revision','attachment','nonce'}:
                raise ValueError('head_capacity_contract_missing')
            if type(contract['value']) is not int or not 1 <= contract['value'] <= config.max_value(self.profile, service):
                raise ValueError('head_capacity_contract_invalid')
            attachment = contract['attachment']
            if attachment is not None and (type(attachment) is not str or len(attachment) != 32):
                raise ValueError('head_capacity_attachment_invalid')
            if rows.get(service, {}).get('effective') is None:
                raise ValueError('target_capacity_unavailable')
            if already_loaded and contract['value'] == desired:
                return None
        except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, control.Rejected):
            if already_loaded:
                # Existing matching override on a legacy deployment remains a normal restart.
                return None
            raise control.Rejected('pipeline_restart_required') from None
        return {'service': service, 'value': desired, 'revision': record['revision'],
                'head': self._generation(head), 'target': self._generation(target),
                'peers': peers, 'attachment': attachment}

    def verify_target(self, plan):
        """Never confuse registration/readiness with independently applied capacity."""
        if plan is None:
            return True
        try:
            service, value, revision = plan['service'], plan['value'], plan['revision']
            record = config.read(self.root, self.project, self.profile)
            if record['revision'] != revision or record['values'].get(service) != value:
                return False
            head, target, peers = self._inventory(service)
            if (self._generation(head) != plan['head'] or peers != plan['peers']
                    or self._generation(target) == plan['target'] or target['started'] == plan['target'][1]):
                return False
            loaded = json.loads(self.runner(['exec', target['id'], 'python', '-m', 'omniduplex_native.inference_capacity', '--stage-contract']))
            if (set(loaded) != {'project','profile','service','revision','value','startup','nonce'}
                    or loaded['project'] != self.project or loaded['profile'] != self.profile
                    or loaded['service'] != service or loaded['revision'] != revision
                    or loaded['startup'] != value or loaded['value'] != value
                    or any(type(loaded[k]) is not int for k in ('revision','value','startup'))):
                return False
            contract = self._head_contract(head).get(service)
            if not isinstance(contract, dict) or set(contract) != {'value','revision','attachment','nonce'}:
                return False
            attachment = contract['attachment']
            return (type(contract['value']) is int and contract['value'] == value
                    and type(contract['revision']) is int and contract['revision'] == revision
                    and type(attachment) is str and len(attachment) == 32 and attachment != plan['attachment']
                    and isinstance(loaded['nonce'], str) and len(loaded['nonce']) == 32
                    and contract['nonce'] == loaded['nonce'])
        except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, control.Rejected):
            return False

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
            plan = self.guard_restart(service)
            result = control.restart(project, profile, service, replica, started_at)
            if result['state'] == 'service_routable' and not self.verify_target(plan):
                return {'state': 'unknown', 'code': 'capacity_apply_unverified'}
            return result


if __name__ == '__main__':
    import sys
    # Local deployment CLI holds its existing host maintenance lock.
    try:
        action, project, profile, inventory_profile, root = sys.argv[1:6]
        store = CapacityStore(project, profile, inventory_profile, Path(root))
        if action == 'plan' and len(sys.argv) == 7:
            print(json.dumps(store.guard_restart(sys.argv[6]), separators=(',', ':')))
        elif action == 'verify' and len(sys.argv) == 7:
            if not store.verify_target(json.loads(sys.argv[6])):
                raise control.Rejected('capacity_apply_unverified')
        else:
            raise ValueError('invalid_capacity_command')
    except (control.Rejected, OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
        print(str(exc) if isinstance(exc, control.Rejected) else 'capacity_apply_unverified', file=sys.stderr)
        raise SystemExit(1) from None
