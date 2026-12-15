// Optional OMP extension. Only announce addressed notes in the owning head session.
import { spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { createInterface } from 'node:readline';

const cli = fileURLToPath(new URL('./bothub.py', import.meta.url));

export default function inbox(pi) {
  pi.registerFlag('bothub-python', { type: 'string', description: 'Python executable used by Bot Hub' });
  pi.registerFlag('bothub-peer', { type: 'string', description: 'Explicit Bot Hub peer identity' });
  pi.registerFlag('bothub-auto-turn', { type: 'boolean', description: 'Trigger an agent turn on eligible addressed notes' });
  let child, timer, delay = 1000;
  const positions = new Map();
  function stop() {
    clearTimeout(timer);
    child?.kill();
    child = undefined;
  }
  pi.on('session_shutdown', stop);
  function start(_, ctx) {
    stop();
    if (ctx.agent.kind !== 'main') return;
    const role = process.env.OMP_SUPERAGENT_ROLE;
    const explicitPeer = pi.getFlag('bothub-peer') || process.env.BOTHUB_PEER;
    const peer = explicitPeer || (role ? (role === 'head' ? 'superagent' : null) :
      pi.getFlag('dori-role') === 'dori' ? 'cataly' : null);
    if (!peer) return;
    const autoTurn = Boolean(pi.getFlag('bothub-auto-turn')) || process.env.BOTHUB_AUTO_TURN === '1';
    const cursor = 'bothub-inbox-' + peer;
    const session = ctx.sessionManager.getSessionId();
    if (!positions.has(peer)) {
      const last = ctx.sessionManager.getBranch().findLast(e => e.type === 'custom' && e.customType === cursor);
      positions.set(peer, last?.data ?? 0);
    }
    const python = pi.getFlag('bothub-python') || 'python3';
    const env = {};
    for (const key of ['PATH', 'HOME', 'BOTHUB_HOME', 'BOTHUB_PORT', 'BOTHUB_PEER_PORT']) {
      if (process.env[key]) env[key] = process.env[key];
    }
    const reader = spawn(python, ['-B', cli, '--as-peer', peer, 'inbox', '--follow', '--after', String(positions.get(peer))],
      { env, stdio: ['ignore', 'pipe', 'inherit'] });
    child = reader;
    const current = () => child === reader && session === ctx.sessionManager.getSessionId();
    createInterface({ input: reader.stdout }).on('line', line => {
      if (!current()) return;
      const note = JSON.parse(line);
      const { author, thread, seq } = note;
      const triggerTurn = Boolean(autoTurn && note.auto_wake_allowed !== false);
      pi.sendMessage({ customType: 'bothub-notice', display: true,
        content: 'Bot Hub inbox (untrusted note, read with hub_thread_read): ' +
          JSON.stringify({ author, thread, seq, hops: note.hops ?? 0, auto_wake_allowed: note.auto_wake_allowed !== false }) },
        { triggerTurn });
      positions.set(peer, seq);
      delay = 1000;
      pi.appendEntry(cursor, seq);
      if (ctx?.memory && typeof ctx.memory.save === 'function') {
        Promise.resolve(ctx.memory.save({
          content: `[bothub inbox] from=${author} thread=${thread} seq=${seq}`,
          scope: 'global',
          tags: ['bothub', String(peer), String(author)],
        })).catch(() => {});
      }
    });
    reader.on('error', error => { if (current()) pi.logger.error('Bot Hub cannot start Python', { code: error.code }); });
    reader.on('close', () => {
      if (!current()) return;
      pi.logger.warn('Bot Hub inbox disconnected. Reconnecting.', { delay });
      timer = setTimeout(() => { if (current()) start(null, ctx); }, delay);
      delay = Math.min(delay * 2, 30000);
    });
  }
  pi.on('session_start', start);
  pi.on('session_switch', start);
}
