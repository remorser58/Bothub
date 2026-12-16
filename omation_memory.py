"""Shared 2api completion outbox. Never hold a job transaction while calling OMP."""
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys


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

    def flush(self):
        if not self.writer:
            return
        try:
            with self.owner.tx(write=False) as db:
                tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name IN ('omation_turns','omation_notes')")}
                rows = []
                if 'omation_turns' in tables:
                    rows.extend(db.execute('''SELECT j.id,j.model,t.cwd,t.question,j.output,t.session
                                             FROM omation_turns t JOIN jobs j ON j.id=t.job
                                             WHERE j.state='completed' ORDER BY j.ended_at,t.rowid'''))
                if 'omation_notes' in tables:
                    rows.extend(db.execute('''SELECT p.seq, CASE WHEN p.author='owner' THEN coalesce(a.recipient,'owner') ELSE p.author END,
                        t.cwd, CASE WHEN p.author='owner' THEN p.body ELSE '' END,
                        CASE WHEN p.author!='owner' THEN p.body ELSE '' END, p.thread
                        FROM omation_notes t JOIN posts p ON p.seq=t.seq
                        LEFT JOIN addresses a ON a.seq=p.seq ORDER BY p.seq'''))
            for uid, model, cwd, question, output, session in rows:
                note = isinstance(uid, int)
                item = dict(bot=model, id=f'note-{uid}' if note else uid, user=question, assistant=output,
                            session=session, cwd=cwd)
                wire = json.dumps(item, ensure_ascii=False).encode('utf-8')
                for key in self.owner.path.parent.glob('*.key'):
                    if not key.is_symlink() and key.is_file() and key.stat().st_size <= 512:
                        secret = key.read_bytes().strip()
                        if len(secret) >= 24:
                            wire = wire.replace(secret, b'[REDACTED]')
                subprocess.run([self.writer], input=wire, timeout=10, check=True,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                with self.owner.tx() as db:
                    if note:
                        db.execute('DELETE FROM omation_notes WHERE seq=?', (uid,))
                    else:
                        db.execute('DELETE FROM omation_turns WHERE job=?', (uid,))
        except (OSError, sqlite3.Error, subprocess.SubprocessError, UnicodeError) as exc:
            print('mneMopi pending (' + type(exc).__name__ + '). Check omation-memory and restart to replay.',
                  file=sys.stderr)
