"""Discord team rooms. Discord snowflakes, never display names, authorize intake."""
from dataclasses import replace
import hashlib
import json
import os
import re
import threading
import uuid

from core import FINAL, require
from discord_http import DiscordHTTP, DiscordError, _snowflake, _check
import discord_setup as setup
import decisions

VIEW = 1 << 10
CHAT = VIEW | (1 << 11) | (1 << 16) | (1 << 38)
TEAM = CHAT | sum(1 << n for n in (4, 6, 28, 34, 35, 36))


def invites(bots):
    return [{"bot": b.bot_id, "url": setup._invite(b.bot_id, b.guild_id, TEAM)} for b in bots]


def slug(text):
    require(isinstance(text, str) and re.fullmatch(r"[\w-]{1,40}", text), "discord_space_name")
    return text.lower()


def _acl(room):
    return sorted((str(x['id']), int(x['type']), int(x['allow']), int(x['deny']))
                  for x in room.get('permission_overwrites', []))


def _id(room):
    _check(isinstance(room, dict) and _snowflake(room.get('id')))


def _nonce(key):
    return hashlib.sha256(key.encode()).hexdigest()[:24]


class Spaces:
    def __init__(self, folder, bots):
        self.folder = folder
        self.bots = {b.bot_id: b for b in bots}
        self.guild = bots[0].guild_id
        self.owner = bots[0].owner_id
        self.lock = threading.RLock()
        self.file = 'spaces-' + self.guild + '.json'
        self.clients = {b.bot_id: DiscordHTTP(b.token) for b in bots}
        self.data = {'owner': self.owner, 'rooms': {}, 'projects': {}}
        if os.path.lexists(folder / self.file):
            with setup._directory(folder) as fd:
                self.data = json.loads(setup._read(fd, self.file, 2**20))
            require(self.data['owner'] == self.owner, 'discord_invalid_owner')
        self.rooms = self.data['rooms']
        self.projects = self.data['projects']

    def save(self):
        with setup._directory(self.folder) as fd:
            tmp = self.file + '.' + uuid.uuid4().hex
            setup._write(fd, tmp, json.dumps(self.data, ensure_ascii=False).encode())
            os.replace(tmp, self.file, src_dir_fd=fd, dst_dir_fd=fd)
            os.fsync(fd)

    def _overwrites(self, ids):
        return [{'id': self.guild, 'type': 0, 'allow': '0', 'deny': str(VIEW)}] + [
            {'id': u, 'type': 1, 'allow': str(CHAT), 'deny': '0'} for u in sorted({self.owner, *ids})]

    def _ensure(self, actor, key, name, ids, parent=None, kind=0):
        client = self.clients[actor]
        ids = sorted(ids)
        body = {'name': name[:95], 'type': kind}
        if parent:
            body['parent_id'] = parent
        if kind != 12:
            body['permission_overwrites'] = self._overwrites(ids)
        else:
            body['invitable'] = False
        if key in self.rooms:
            saved = self.rooms[key]
            require(saved['parent'] == parent and saved['type'] == kind, 'discord_space_scope')
            room = client.channel(saved['id'])
            self.check(room, saved)
            if saved['bots'] != ids:
                require(kind != 12, 'discord_space_scope')
                room = client.modify_channel(saved['id'], permission_overwrites=body['permission_overwrites'])
            elif kind == 12 and room.get('thread_metadata', {}).get('archived'):
                room = client.modify_channel(saved['id'], archived=False)
            else:
                return saved['id']
        else:
            # Never repeat a create after a lost receipt. Recover only the exact object.
            pending = self.data.get('pending')
            if pending:
                require(pending == [key, body], 'discord_space_pending')
                listed = client.active_threads(self.guild) if kind == 12 else client._request(
                    f'/guilds/{self.guild}/channels', lambda rows: _check(isinstance(rows, list)))
                found = [r for r in listed if r.get('name') == body['name'] and r.get('type') == kind
                         and r.get('parent_id') == parent and (r.get('owner_id') == actor if kind == 12
                         else _acl(r) == _acl(body))]
                require(len(found) == 1, 'discord_space_pending')
                room = found[0]
            else:
                self.data['pending'] = [key, body]
                self.save()
                path = f'/channels/{parent}/threads' if kind == 12 else f'/guilds/{self.guild}/channels'
                try:
                    room = client._request(path, _id, body)
                except DiscordError as exc:
                    if not exc.uncertain:
                        self.data.pop('pending')
                        self.save()
                    raise
        record = dict(id=room['id'], parent=parent, type=kind, bots=ids)
        self.check(room, record)
        self.rooms[key] = record
        if self.data.get('pending', [None])[0] == key:
            del self.data['pending']
        self.save()
        return room['id']

    def check(self, room, saved):
        require(room.get('guild_id') == self.guild and room.get('id') == saved['id']
                and room.get('type') == saved['type'] and room.get('parent_id') == saved['parent']
                and (room.get('owner_id') in saved['bots'] if saved['type'] == 12 else
                     _acl(room) == _acl({'permission_overwrites': self._overwrites(saved['bots'])})),
                'discord_space_scope')

    def provision(self):
        names = {}
        for uid, client in self.clients.items():
            user = client.me()
            require(user['id'] == uid, 'discord_wrong_bot')
            names[uid] = user['username']
        lead = next(iter(names))
        category = self._ensure(lead, 'all-category', 'Bothub · 전체', names, kind=4)
        self._ensure(lead, 'all', '전체-채팅', names, category)
        for uid, name in names.items():
            cat = self._ensure(uid, 'bot-category:'+uid, f'{name} · {uid[-6:]}', [uid], kind=4)
            self._ensure(uid, 'bot:'+uid, '전용-채팅', [uid], cat)
        self.data['members'] = sorted(names)
        self.save()
        return {k: r['id'] for k, r in self.rooms.items()}

    def bind(self, bot):
        require(self.data.get('members') == sorted(self.bots) and bot.owner_id == self.owner,
                'discord_space_scope')
        room = self.rooms['bot:'+bot.bot_id]['id']
        return replace(bot, channel_id=room, ops_channel_id=room, gateway=True)

    def project(self, actor, name, members):
        name = slug(name)
        ids = sorted({actor, *members})
        require(set(ids) <= self.bots.keys() and self.projects.get(name, ids) == ids, 'discord_space_scope')
        with self.lock:
            require(self.projects.get(name, ids) == ids, 'discord_space_scope')
            self.projects[name] = ids
            cat = self._ensure(actor, 'category:'+name, '프로젝트 · '+name, ids, kind=4)
            return self._ensure(actor, 'project:'+name, '프로젝트-전체', ids, cat)

    def task(self, actor, name, task):
        name, task = slug(name), slug(task)
        with self.lock:
            require(actor in self.projects.get(name, []) and 'project:'+name in self.rooms, 'discord_space_scope')
            key = f'{name}:{task}:{actor}'
            cat = self.rooms['category:'+name]['id']
            channel = self._ensure(actor, 'task:'+key, f'{task}-{actor[-6:]}', [actor], cat)
            thread = self._ensure(actor, 'work:'+key, task, [actor], channel, 12)
            return channel, thread

    def dedicated(self, actor, channel, parent):
        """Only verified personal channels and single-assignee tasks accept plain text."""
        with self.lock:
            return any(row['bots'] == [actor] and row['id'] in (channel, parent)
                       and key.startswith(('bot:', 'bot-category:', 'task:', 'work:'))
                       for key, row in self.rooms.items())

    def shared(self, channel):
        with self.lock:
            return next((r for k, r in self.rooms.items() if (k == 'all' or k.startswith('project:'))
                         and r['id'] == channel), None)

    def allowed(self, actor):
        client = self.clients[actor]
        with self.lock:
            saved = dict(self.rooms)
        listed = client._request(f'/guilds/{self.guild}/channels', lambda rows: _check(isinstance(rows, list)))
        channels = {r['id']: r for r in listed}
        allowed = {}
        cats = set()
        for key, row in saved.items():
            if actor not in row['bots'] or row['type'] == 12:
                continue
            room = channels.get(row['id'], {})
            self.check(room, row)
            if row['type'] == 4:
                if not key.startswith('category:'):
                    cats.add(row['id'])
            else:
                allowed[row['id']] = room
        # Include owner-created channels only with the same private audience as the category.
        for room in listed:
            parent = room.get('parent_id')
            if parent in cats and room['type'] in (0, 5, 15, 16) and _acl(room) == _acl(channels[parent]):
                allowed[room['id']] = room
        for thread in client.active_threads(self.guild):
            if (thread.get('guild_id') == self.guild and thread.get('parent_id') in allowed
                    and thread.get('type') in (10, 11, 12) and thread.get('owner_id') in (actor, self.owner)):
                allowed[thread['id']] = thread
        return allowed

    def public_round(self, bridge, channel, mid, members, topic):
        """Pass only text already posted and read back on an owner-visible channel."""
        room = self.shared(channel)
        require(room and bridge.bot.bot_id in room['bots'] and 1 <= len(members) <= 7, 'discord_space_scope')
        roster = []
        for name in members:
            matches = [uid for uid in room['bots'] if uid in self.bots and name in self.bots[uid].models]
            require(len(matches) == 1 and name != 'auto', 'discord_space_scope')
            roster.append((matches[0], name))
        require(len(set(members)) == len(members), 'discord_space_scope')

        # Use the project chat which started the round, or start a separate project from general.
        project = next((k.split(':', 1)[1] for k, r in self.rooms.copy().items()
                        if k.startswith('project:') and r['id'] == channel), None)
        if not project:
            project = 'collab-' + mid
            self.project(bridge.bot.bot_id, project, [uid for uid, _ in roster])
        project_chat = self.rooms['project:'+project]['id']

        def publish(uid, text, step):
            client = self.clients[uid]
            self.check(client.channel(channel), room)
            return _confirmed(client, channel, mid, uid, text, step)

        links = [f'프로젝트 <#{project_chat}>']
        for uid, model in roster:
            work, thread = self.task(uid, project, model+'-'+mid[-8:])
            links.append(f'{model} <#{work}> · <#{thread}>')
        publish(bridge.bot.bot_id, '\n'.join(links), 'project')
        return dict(channel=channel, roster=roster, topic=topic, transcript=[], index=0)


def single_round(bridge, mid, members, topic):
    """The one common bot's configured room is its sole conversation surface."""
    bot, client = bridge.bot, bridge.http
    require(len(members) == len(set(members)) and all(m in bot.models and m != 'auto' for m in members),
            'discord_space_scope')
    channel = bot.channel_id
    info = client.channel(channel)
    require(info['guild_id'] == bot.guild_id and info['id'] == channel, 'discord_wrong_channel')
    record = bridge.call('hub_thread_open', {'members': members, 'title': topic[:120]})

    return dict(channel=channel, roster=[(bot.bot_id, name) for name in members], topic=topic,
                transcript=[], index=0, record=record['id'])


def _confirmed(client, channel, mid, uid, text, step):
    sent = client.post(channel, mid, text, _nonce(f'{mid}/{step}'))
    receipt = client.message(channel, sent['id'])
    require(receipt.get('author', {}).get('id') == uid and receipt.get('content') == text
            and not receipt.get('edited_timestamp') and receipt['channel_id'] == channel,
            'discord_receipt_mismatch')
    return receipt['content']


def advance_round(bridge, row):
    """Run one turn or a bounded poll. Only a confirmed Discord message may become input."""
    from discord_bridge import parts
    state = json.loads(row['output'])
    mid, channel = row['mid'], state['channel']
    roster, transcript, i = state['roster'], state['transcript'], state['index']
    uid, model = roster[i]
    team = bridge.spaces
    if team:
        room = team.shared(channel)
        require(room and bridge.bot.bot_id in room['bots'] and uid in room['bots']
                and uid in team.bots and model in team.bots[uid].models, 'discord_space_scope')
    else:
        require(bridge.single_bot and channel == bridge.channel and uid == bridge.bot.bot_id
                and model in bridge.bot.models, 'discord_space_scope')

    def publish(author, text, step):
        client = team.clients[author] if team else bridge.http
        if team:
            team.check(client.channel(channel), room)
        body = _confirmed(client, channel, mid, author, text, step)
        if not team:
            bridge.call('hub_thread_post', {'thread': state['record'], 'text': body,
                        'key': bridge.key(mid) + '.' + step.replace('/', '.')})
        return body

    expected = {'model': model, 'job': row['job']}
    if row['job']:
        job = bridge.call('hub_result', {'id': row['job'], 'wait': 0})
        bridge.validate_job(expected, job)
    else:
        bridge.store.move(row, 'submitting')
        prompt = f'[{model}] ' + state['topic'] + ('\n' + '\n'.join(transcript) if transcript else '')
        chunks = parts(model, prompt) if len(prompt.encode('utf-16-le')) > 4000 else [prompt]
        prompt = '\n'.join(publish(bridge.bot.bot_id, piece, f'question{i}/{j}')
                           for j, piece in enumerate(chunks))
        job = bridge.call('hub_delegate', dict(key=bridge.key(mid)+f'.public{i}', model=model,
                          prompt=prompt, role='worker', workspace='none', ttl_seconds=300))
        bridge.validate_job(expected, job)
        bridge.store.move(row, 'round', job=job['id'])
    if job['state'] not in FINAL:
        bridge.store.move(row, 'round')
        return
    bridge.store.move(row, 'submitting')
    if job['state'] != 'completed':
        return bridge.reply(row, f"{model} · {job['state']} · 이번 토론을 중단했습니다.")
    answer = str(job.get('output') or '').strip()
    bots = team.bots.values() if team else [bridge.bot]
    require(answer and not any(b.token in answer for b in bots), 'invalid_discord_output')
    form = decisions.parse_ask_form(answer)
    if form:
        return bridge.reply(row, bridge.ask_in_round(form, job, model, mid))
    for j, piece in enumerate(parts(model, answer)):
        transcript.append(publish(uid, piece, f'answer{i}/{j}'))
    state['index'] += 1
    if state['index'] == len(roster):
        return bridge.reply(row, '공유 스레드 토론 완료 · ' + ' · '.join(f'**[{name}]**' for _, name in roster))
    bridge.store.move(row, 'round', job=None, output=json.dumps(state, ensure_ascii=False))
