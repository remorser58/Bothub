"""Owner-only setup for the seven bundled products and their supervised gateways."""
import json
import os
from pathlib import Path
import re
import secrets
import sys
import tempfile

from core import PRODUCTS, SINGLES, require
import management
import onboarding
from providers import _read_json, _secret
from sources import SourceError
import sources
import stack_runtime
import stack_sources


def _binding(profile, account):
    if not (isinstance(profile, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}', profile)
            and isinstance(account, str) and re.fullmatch(r'[^\s@]+@[^\s@]+[.][^\s@]+', account)):
        raise SourceError('--aside-profile ID와 --google-account 이메일을 함께 지정하세요.')
    return {'GEMINATION_ASIDE_PROFILE': profile, 'GEMINATION_GOOGLE_ACCOUNT': account}


def _gateway_config(home, name):
    parent = home / 'gateways' / name
    return parent, parent / 'owner.key'


def _prepare_gateway(home, name, cfg):
    folder, key = _gateway_config(home, name)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not os.path.lexists(key):
        with key.open('x') as f:
            f.write(secrets.token_urlsafe(32) + '\n')
    _secret(key)
    config = folder / 'config.json'
    if name == 'modu' and not os.path.lexists(config):
        with config.open('x') as f:
            json.dump({'harnessMirrorMode': 'off'}, f)
    cfg['key_file'] = str(key)
    if name == 'modu' and 'account' not in cfg and 'accounts' not in cfg and cfg['model'] == 'modu/auto':
        cfg['accounts'] = ['adot', 'eeum', 'talktalk']


def _gateway_binding(home):
    binding = (stack_sources._record(home) or {}).get('gemini')
    if binding:
        return _binding(binding.get('GEMINATION_ASIDE_PROFILE'), binding.get('GEMINATION_GOOGLE_ACCOUNT'))
    if os.environ.get('GEMINATION_PROVIDER_POOL'):
        return {'GEMINATION_PROVIDER_POOL': str(Path(os.environ['GEMINATION_PROVIDER_POOL']).resolve())}
    if 'GEMINATION_ASIDE_PROFILE' in os.environ or 'GEMINATION_GOOGLE_ACCOUNT' in os.environ:
        return _binding(os.getenv('GEMINATION_ASIDE_PROFILE'), os.getenv('GEMINATION_GOOGLE_ACCOUNT'))
    return {}


def diagnosis(home, name, check, cfg):
    if (name == 'gemini' and Path(cfg['key_file']).expanduser() == _gateway_config(home, name)[1]
            and stack_sources.active(home) and not _gateway_binding(home)):
        return {'state': 'setup_required', 'next_command': 'bothub.py setup --aside-profile ID --google-account EMAIL'}
    if name == 'gemini-agent':
        return {
            'state': 'setup_required',
            'error': check.get('error', 'provider_preflight'),
            'next_command': (
                f'GEMINI_API_KEY=... GEMINATION_AGENTS_ALLOW_PAID=1 '
                f'gemination agents serve --port {cfg["port"]} --key-file {cfg["key_file"]} --local-mcp'
            ),
        }
    return check


def gateway_ready(routes, name):
    members = routes.accounts(name)
    return routes.backends.probe(name, account=next(iter(members), None)).get('state') == 'ready'


def gateway_plans(home, routes, discovered, port_open):
    for name in stack_sources.GATEWAYS:
        cfg = routes.settings.get(name, {})
        if not cfg.get('enabled') or name not in discovered:
            continue
        repo = Path(discovered[name])
        folder, key = _gateway_config(home, name)
        if Path(cfg['key_file']).expanduser() != key:
            continue  # An externally managed gateway remains under the owner's control.
        port = cfg['port']
        require(type(port) is int and 0 < port <= 65535, 'invalid_port')
        running = port_open(port)
        if running:
            require(gateway_ready(routes, name), 'wrong_provider', 503)
        complete = key.is_file() and (name != 'gemini' or bool(_gateway_binding(home)))
        yield {'name': name, 'port': port, 'mode': 'gateway', 'repo': str(repo),
               'state_dir': str(folder), 'already_listening': running,
               'provider_state': 'listening' if running else 'stopped' if complete else 'setup_required',
               'ready_to_spawn': not running and complete,
               'next_command': 'bothub.py up' if complete else diagnosis(home, name, {}, cfg).get('next_command', 'bothub.py setup --repair'),
               'argv': [stack_runtime.bun_path(repo.parent), 'src/cli.ts']}


def gateway_command(plan):
    name = plan['name']
    folder = Path(plan['state_dir'])
    root = Path(plan['repo']).parent
    stack_sources.verify_gateway(root, name)
    env = stack_runtime.environment()
    if name == 'gemini':
        binding = _gateway_binding(root.parent)
        if not binding:
            raise SourceError('Gemination 계정 설정을 확인하세요.')
        env.update(binding, GEMINATION_CONFIG_DIR=str(root / 'gateway'),
                   GEMINATION_PROVIDER_API_KEY=_secret(folder / 'owner.key'))
        args = ['provider', 'serve']
    else:
        env['MODUTOMATION_CONFIG_DIR'] = str(folder)
        env['MODUTOMATION_API_KEY_FILE'] = str(folder / 'owner.key')
        args = ['serve', '--host', '127.0.0.1']
    return plan['argv'] + args + ['--port', str(plan['port'])], env


def _configure(api, home, root, record):
    import bothub_product
    bothub_product.init_all(home, sibling_root=root)
    with api.exclusive(home):
        original = (home / 'config.json').read_bytes()
        hub, _, _ = api.load(home)
        routes = hub.routes.settings
    ports = set(api.ports())
    for name in PRODUCTS:
        cfg = routes[name] = {**api.DEFAULTS[name], **routes[name]}
        if name == 'gemini-agent':
            # Optional externally managed Gemini Agent track; keep the owner's setting.
            continue
        if name == 'dots':
            cfg['enabled'] = True
            continue
        port = cfg['port']
        require(type(port) is int, 'invalid_port')
        for used in ([port, port + 1] if name in SINGLES else [port]):
            require(type(used) is int and 0 < used <= 65535 and used not in ports, 'connect_port_collision')
            ports.add(used)
        if name in stack_sources.GATEWAYS:
            new_gateway = not cfg['enabled'] and cfg['key_file'] == api.DEFAULTS[name]['key_file']
            if new_gateway or cfg['key_file'] == str(_gateway_config(home, name)[1]):
                _prepare_gateway(home, name, cfg)
        cfg['enabled'] = True
    api.validate_settings(routes)
    options = {name+'_worker_port': routes[name]['port']+1 for name in SINGLES}
    plan = onboarding._plan(api, home, SINGLES, options, hub=hub)
    with tempfile.TemporaryDirectory(dir=home) as cache:
        onboarding.prepare_providers(sources.resolve_sources(root, list(SINGLES)), plan, cache, relocate=api)
    onboarding._write_fragment(api, home)
    with api.exclusive(home):
        if (home / 'config.json').read_bytes() != original:
            raise SourceError('설치 중 설정이 변경됐습니다. setup을 다시 실행하세요.')
        if routes != _read_json(original):
            management._save(home, routes, [])
        stack_sources.activate(home, record)
    return {'prepared': [name for name in PRODUCTS if name != 'gemini-agent'], 'directory': str(root), 'version': record['version'],
            'account_verified': False, 'gemini': 'configured' if _gateway_binding(home) else 'account_required',
            'next_command': 'python3 -B bothub.py up'}


def setup(api, home, *, start, repair, fetch, aside_profile, google_account):
    import bothub_product
    binding = _binding(aside_profile, google_account) if aside_profile is not None or google_account is not None else None
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    api.validate(home, True)
    guard = home / 'setup-lock'
    guard.mkdir(mode=0o700, exist_ok=True)
    with api.exclusive(guard):
        with api.exclusive(home):
            if os.path.lexists(home / 'peer-modu.key'):
                raise SourceError('기존 modu 피어의 키와 이력을 보존했습니다. 일곱 제품 설치에는 별도 BOTHUB_HOME을 사용하세요.')
            root, record = stack_sources.stage_install(home, repair=repair, fetch=fetch)
            if binding:
                record['gemini'] = binding
            else:
                try:
                    previous = stack_sources._record(home) or {}
                except SourceError:
                    if not repair:
                        raise
                    previous = {}
                if 'gemini' in previous:
                    record['gemini'] = previous['gemini']
        result = _configure(api, home, root, record)
    if not start:
        return result
    print(json.dumps(result, ensure_ascii=False), file=sys.stderr, flush=True)
    return bothub_product.up(api, home, start_bridges=False)
