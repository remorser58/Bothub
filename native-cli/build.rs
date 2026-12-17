//! Export the local Python protocol once. No interpreter or schema discovery on the hot path.
use std::env;
use std::io;
use std::process::Command;

const EXPORT: &str = r"
import json, os, pathlib, sys
if sys.version_info < (3, 10):
    sys.exit('Bot Hub requires Python 3.10+. Set BOTHUB_PYTHON to a supported interpreter.')
out = pathlib.Path(os.environ['OUT_DIR'])
sys.path.insert(0, str(pathlib.Path.cwd().parent))
import core, protocol, web

def write(name, data):
    (out / (name + '.json')).write_text(
        json.dumps(data, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')

write('hints', core.HINTS)
write('tools', {t['name']: t['inputSchema'] for t in protocol.TOOLS})
for peer in (False, True):
    for room in (None, '{room}'):
        key = ('peer' if peer else 'owner') + ('-room' if room else '')
        request = dict(jsonrpc='2.0', id=1, method='tools/list')
        write(key, protocol.rpc(request, None, peer=peer, room=room)['result'])
for room in (None, '{room}'):
    request = dict(jsonrpc='2.0', id=1, method='initialize')
    write('init-room' if room else 'init', protocol.rpc(request, None, room=room)['result'])

with (out / 'constants.rs').open('w', encoding='utf-8') as f:
    for name, values in {
        'FINAL': sorted(core.FINAL), 'PRODUCTS': list(core.PRODUCTS),
        'RESERVED': sorted(k for k in core.NAMES if not core.valid_peer(k, existing=True)),
        'ROLES': core.ROLES, 'GRANTS': core.GRANTS, 'VERSIONS': protocol.VERSIONS,
    }.items():
        print('pub const', name, ': &[&str] = &' + json.dumps(values) + ';', file=f)
    print(f'pub const LIMIT: usize = {web.LIMIT:_};', file=f)
    print(f'pub const PROMPT_BYTES: u64 = {core.PROMPT_BYTES:_};', file=f)
    print('pub fn error_type(status: u16) -> &\'static str { match status {', file=f)
    for status, kind in core.ERROR_TYPES.items():
        print(status, '=>', json.dumps(kind), ',', file=f)
    print('500.. =>', json.dumps(core.error_body(500, '')['error']['type']),
          ', _ =>', json.dumps(core.error_body(400, '')['error']['type']), ', }}', file=f)
";

fn main() -> io::Result<()> {
    for input in ["core.py", "protocol.py", "web.py"] {
        println!("cargo::rerun-if-changed=../{input}");
    }
    println!("cargo::rerun-if-env-changed=BOTHUB_PYTHON");
    println!("cargo::rerun-if-env-changed=PYO3_PYTHON");
    let python = env::var_os("BOTHUB_PYTHON")
        .or_else(|| env::var_os("PYO3_PYTHON"))
        .unwrap_or_else(|| "python3".into());
    let out = env::var("OUT_DIR").map_err(io::Error::other)?;
    let status = Command::new(python)
        .env("BOTHUB_NATIVE", "0")
        .args(["-I", "-S", "-B", "-X"])
        .arg(format!("pycache_prefix={out}"))
        .args(["-c", EXPORT])
        .status()?;
    if !status.success() {
        return Err(io::Error::other(
            "failed to export Bot Hub's Python protocol",
        ));
    }
    Ok(())
}
