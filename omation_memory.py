"""Shared 2api completion outbox. Never hold a job transaction while calling OMP."""
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
import threading
from time import monotonic


_WRITER_TIMEOUT = 10


def _report_pending(exc: Exception) -> None:
    print('mneMopi pending (' + type(exc).__name__ + '). Check omation-memory and restart to replay.',
          file=sys.stderr)


class ConversationMemory:
    def __init__(self, owner):
        self.owner = owner
        override = os.environ.get('OMATION_MEMORY_WRITER')
        default = Path.home() / '.local/bin/omation-memory'
        self.writer = override if override is not None else str(default) if default.is_file() else None
        if self.writer == 'off':
            self.writer = None
        if self.writer and not os.path.isabs(self.writer):
            print('mneMopi disabled: set OMATION_MEMORY_WRITER to an absolute path or off.', file=sys.stderr)
            self.writer = None
        self.cwd = os.path.abspath(os.environ.get('OMATION_MEMORY_CWD') or
                                   getattr(getattr(owner, 'workspace', None), 'root', None) or os.getcwd())
        self._lock = threading.Lock()
        self._worker: threading.Thread | None = None
        self._pending = False

    def stage(self, db, uid, prompt, session):
        if not self.writer:
            return
        from chat import INTRO
        if prompt.startswith(INTRO):
            try:
                turns = json.loads(prompt[len(INTRO):])
                if turns[-1]['role'] != 'user' or not isinstance(turns[-1]['content'], str):
                    return
                prompt = turns[-1]['content']
            except (ValueError, TypeError, KeyError, IndexError, RecursionError):
                return
        db.execute('''CREATE TABLE IF NOT EXISTS omation_turns(
                       job TEXT PRIMARY KEY, cwd TEXT NOT NULL, question TEXT NOT NULL, session TEXT)''')
        db.execute('''CREATE TRIGGER IF NOT EXISTS omation_discard AFTER UPDATE OF state ON jobs
                       WHEN NEW.state NOT IN ('queued','offered','sending','running','completed')
                       BEGIN DELETE FROM omation_turns WHERE job=NEW.id; END''')
        db.execute('''CREATE TRIGGER IF NOT EXISTS omation_cleanup AFTER DELETE ON jobs
                       BEGIN DELETE FROM omation_turns WHERE job=OLD.id; END''')
        db.execute('INSERT INTO omation_turns VALUES(?,?,?,?)', (uid, self.cwd, prompt, session))

    def note(self, db, seq):
        if self.writer:
            db.execute('''CREATE TABLE IF NOT EXISTS omation_notes(
                           seq INTEGER PRIMARY KEY, cwd TEXT NOT NULL)''')
            db.execute('''CREATE TRIGGER IF NOT EXISTS omation_forget_note AFTER DELETE ON posts
                           BEGIN DELETE FROM omation_notes WHERE seq=OLD.seq; END''')
            db.execute('INSERT INTO omation_notes VALUES(?,?)', (seq, self.cwd))

    def replay(self) -> None:
        """Resume a durable backlog without blocking startup on a writer or a lock."""
        if not self.writer:
            return
        try:
            if self._ready(limit=1):
                self.flush_async()
        except (OSError, sqlite3.Error) as exc:
            _report_pending(exc)

    def flush_async(self) -> None:
        """Coalesce notifications. The ledger holds the payloads until delivery succeeds."""
        if not self.writer or self.owner.stop.is_set():
            return
        with self._lock:
            if self._worker is not None and self._worker.is_alive():
                self._pending = True
                return
            self._pending = False
            worker = threading.Thread(target=self._flush_worker, name='bothub-omation', daemon=False)
            try:
                worker.start()
            except RuntimeError as exc:
                _report_pending(exc)
                return
            self._worker = worker

    def _flush_worker(self) -> None:
        while True:
            with self.owner.session():
                self.flush()
            with self._lock:
                if not self._pending or self.owner.stop.is_set():
                    self._worker = None
                    return
                self._pending = False

    def drain(self, timeout: float = 2.0) -> bool:
        """Wait for an outstanding asynchronous flush, including coalesced work."""
        with self._lock:
            worker = self._worker
        if worker is None:
            return True
        worker.join(timeout)
        return not worker.is_alive()

    def _ready(self, limit: int = -1) -> list[str | int]:
        """Snapshot ordered IDs only. A backlog can hold many large answers."""
        with self.owner.tx(write=False) as db:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' "
                                              "AND name IN ('omation_turns','omation_notes')")}
            ids: list[str | int] = []
            if 'omation_turns' in tables:
                ids.extend(row[0] for row in db.execute('''SELECT t.job FROM omation_turns t
                    JOIN jobs j ON j.id=t.job WHERE j.state='completed'
                    ORDER BY j.ended_at,t.rowid LIMIT ?''', (limit,)))
            if 'omation_notes' in tables and len(ids) != limit:
                ids.extend(row[0] for row in db.execute('SELECT seq FROM omation_notes ORDER BY seq LIMIT ?',
                                                       (limit - len(ids),)))
            return ids

    def _turn(self, uid: str | int) -> bytes | None:
        note = isinstance(uid, int)
        with self.owner.tx(write=False) as db:
            if note:
                row = db.execute('''SELECT CASE WHEN p.author='owner' THEN coalesce(a.recipient,'owner') ELSE p.author END,
                    t.cwd, CASE WHEN p.author='owner' THEN p.body ELSE '' END,
                    CASE WHEN p.author!='owner' THEN p.body ELSE '' END, p.thread
                    FROM omation_notes t JOIN posts p ON p.seq=t.seq
                    LEFT JOIN addresses a ON a.seq=p.seq WHERE t.seq=?''', (uid,)).fetchone()
            else:
                row = db.execute('''SELECT j.model,t.cwd,t.question,j.output,t.session
                    FROM omation_turns t JOIN jobs j ON j.id=t.job
                    WHERE t.job=? AND j.state='completed' ''', (uid,)).fetchone()
        if row is None:
            return None  # Deleted while an earlier entry was being delivered.
        model, cwd, question, output, session = row
        item = dict(bot=model, id=f'note-{uid}' if note else uid, user=question, assistant=output,
                    session=session, cwd=cwd)
        return json.dumps(item, ensure_ascii=False).encode('utf-8')

    def _deliver(self, ids: list[str | int]) -> None:
        turns = [turn for uid in ids if (turn := self._turn(uid)) is not None]
        if not turns:
            return
        command = [self.writer]
        if len(turns) == 1:
            wire = turns[0]
        else:
            command.append('--batch')
            wire = b'[' + b','.join(turns) + b']'
        for key in self.owner.path.parent.glob('*.key'):
            if not key.is_symlink() and key.is_file() and key.stat().st_size <= 512:
                secret = key.read_bytes().strip()
                if len(secret) >= 24:
                    wire = wire.replace(secret, b'[REDACTED]')
        subprocess.run(command, input=wire, timeout=_WRITER_TIMEOUT, check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        # A failed batch remains staged. The bundled writer deduplicates by turn ID.
        with self.owner.tx() as db:
            for uid in ids:
                if isinstance(uid, int):
                    db.execute('DELETE FROM omation_notes WHERE seq=?', (uid,))
                else:
                    db.execute('DELETE FROM omation_turns WHERE job=?', (uid,))

    def flush(self) -> None:
        """Serialize replay and delivery across Hub instances without locking SQLite during I/O."""
        if not self.writer or self.owner.stop.is_set():
            return
        try:
            path = self.owner.path.with_name(self.owner.path.name + '.omation.lock')
            flags = os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
            with os.fdopen(os.open(path, flags, 0o600), 'rb+', buffering=0) as lock:
                st = os.fstat(lock.fileno())
                if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077 or st.st_nlink != 1:
                    raise PermissionError(path)
                deadline = monotonic() + _WRITER_TIMEOUT
                while True:
                    try:
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        if monotonic() >= deadline:
                            raise
                        if self.owner.stop.wait(.05):
                            return
                bundled = Path(__file__).resolve().with_name('omation-memory.ts')
                size = 16 if os.path.realpath(self.writer) == str(bundled) else 1
                pending = self._ready()
                for start in range(0, len(pending), size):
                    # Finish the current writer and acknowledgment. Replay later rows on restart.
                    if self.owner.stop.is_set():
                        return
                    self._deliver(pending[start:start+size])
        except (OSError, sqlite3.Error, subprocess.SubprocessError, UnicodeError) as exc:
            _report_pending(exc)
