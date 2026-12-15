"""Owner management commands for the bridge's current Discord allowlist."""
import hashlib
import re

from discord_http import DiscordError, _check, _snowflake
from formatting import split_for_discord


_HELP = """manage 명령 · 대상은 현재 방(.), ID 또는 고유 이름(공백이 있으면 큰따옴표)
send 대상 내용 · reply|edit 대상 메시지ID 내용 · react|remove 대상 메시지ID 이모지
purpose list · purpose get|clear 대상 · purpose set 대상 용도
thread create 대상 제목 [| 첫 글 [| 태그,태그]] · thread from 대상 메시지ID 제목
thread title 대상 제목 · thread tags 대상 태그,태그 (비우려면 -)
thread archive|unarchive|done|working 대상"""
_FORUM = (15, 16)
_THREADS = (10, 11, 12)


def _word(text):
    fields = text.split(maxsplit=1)
    return (fields + ["", ""])[:2]


def _destination(text, room, allowed):
    if text.startswith('"'):
        match = re.fullmatch(r'"([^"]+)"(?:\s+(.+))?', text, re.S)
        if not match:
            return None, ""
        target, rest = match[1], match[2] or ""
    else:
        target, rest = _word(text)
    if target == ".":
        target = room
    elif re.fullmatch(r"<#[0-9]+>", target):
        target = target[2:-1]
    else:
        target = target.removeprefix("#")
    if target and not target.isdecimal():
        matches = [cid for cid, ch in allowed.items() if ch.get("name") == target]
        if len(matches) != 1:
            return None, ""
        target = matches[0]
    channel = allowed.get(target)
    if not _snowflake(target) or not channel or channel.get("id") != target:
        return None, ""
    return channel, rest


def _send(bridge, row, cid, parts, reply=None):
    sent = []
    for index, part in enumerate(parts):
        key = f"{bridge.bot.bot_id}/manage/{row['mid']}/{cid}/{index}"
        nonce = hashlib.sha256(key.encode()).hexdigest()[:24]
        try:
            result = bridge.http.post(cid, reply if index == 0 else None, part, nonce)
        except DiscordError as exc:
            if not sent:
                raise
            state = "전송 여부 불명" if exc.uncertain else "전송 실패"
            return f"{cid} 전송 확인 {', '.join(sent)} · {index+1}번째 부분 {state}. 자동 재전송하지 않습니다."
        sent.append(result["id"])
        if reply and index == 0 and result.get("type") != 19:
            return f"{cid}에 {sent[0]} 게시 · 답글 연결을 확인하지 못해 중단했습니다."
    return f"{cid} 전송 완료 · {', '.join(sent)}"


def _message(bridge, row, action, channel, text):
    cid = channel["id"]
    mid = None
    if action != "send":
        mid, text = _word(text)
        if not _snowflake(mid):
            return "메시지 ID를 확인하세요."
    if not text:
        return _HELP
    if action in ("react", "remove"):
        custom = re.fullmatch(r"<a?:(\w+:[0-9]+)>", text)
        emoji = custom[1] if custom else text
        if "/" in emoji or emoji in (".", "..") or re.search(r"\s", emoji):
            return "이모지 하나를 지정하세요."
        if action == "react":
            bridge.http.add_reaction(cid, mid, emoji)
            return "반응을 추가했습니다."
        bridge.http.remove_reaction(cid, mid, emoji)
        return "봇의 반응을 제거했습니다."
    if channel.get("type") in _FORUM:
        return "포럼에서는 thread create로 글을 만들거나 스레드를 지정하세요."
    if action == "edit":
        if len(text.encode("utf-16-le")) > 4000:
            return "수정할 내용은 UTF-16 기준 2,000자 이내로 작성하세요."
        original = bridge.http.message(cid, mid)
        if original["author"]["id"] != bridge.bot.bot_id:
            return "이 봇이 작성한 메시지만 수정할 수 있습니다."
        bridge.http.edit_message(cid, mid, text)
        return f"메시지 {mid}을 수정했습니다."
    return _send(bridge, row, cid, split_for_discord(text, max_units=2000), mid)


def _tags(parent, text):
    available = parent.get("available_tags", [])
    ids = []
    if text and text != "-":
        for item in text.split(","):
            label = item.strip()
            matches = [t["id"] for t in available if label in (t["id"], t["name"])]
            if len(matches) != 1:
                names = ", ".join(t["name"] for t in available) or "없음"
                return None, f"고유한 태그 이름이나 ID를 지정하세요. 사용 가능 태그 · {names}"
            if matches[0] not in ids:
                ids.append(matches[0])
    if not ids and parent.get("flags", 0) & (1 << 4):
        return None, "이 포럼에서는 태그를 지정해야 합니다."
    if len(ids) > 5:
        return None, "태그는 최대 5개입니다."
    return ids, None


def _create(bridge, row, parent, action, text):
    cid, kind = parent["id"], parent["type"]
    source = None
    path = f"/channels/{cid}"
    if action == "from":
        source, text = _word(text)
        if kind not in (0, 5) or not _snowflake(source) or "|" in text:
            return "텍스트·공지 채널의 메시지 ID와 제목만 지정하세요."
        path += f"/messages/{source}"
    elif kind not in (0, *_FORUM):
        return "텍스트 채널이나 포럼을 지정하세요. 공지에서는 thread from을 사용하세요."
    title, starter, tags = (s.strip() for s in (text.split("|", 2) + ["", ""])[:3])
    title = title[:100].strip()
    if not title:
        return "스레드 제목을 입력하세요."
    payload = {"name": title}
    parts = split_for_discord(starter, max_units=2000) if starter else []
    if kind in _FORUM:
        ids, error = _tags(parent, tags)
        if error:
            return error
        payload.update(applied_tags=ids, message={"content": parts.pop(0) if parts else title,
                       "allowed_mentions": {"parse": [], "replied_user": False}})
    elif tags:
        return "태그는 포럼에서만 지정할 수 있습니다."
    elif not source:
        payload["type"] = 11

    def validate(thread):
        _check(isinstance(thread, dict) and _snowflake(thread.get("id"))
               and thread.get("parent_id") == cid and thread.get("owner_id") == bridge.bot.bot_id
               and thread.get("type") == (10 if kind == 5 else 11)
               and (not source or thread["id"] == source))
        if kind in _FORUM:
            _check(isinstance(thread.get("message"), dict)
                   and _snowflake(thread["message"].get("id"))
                   and thread["message"].get("channel_id") == thread["id"])

    created = bridge.http._request(path + "/threads", validate, payload)
    tid = created["id"]
    result = f"스레드를 만들었습니다. ID {tid}"
    if kind in _FORUM:
        result += " · 첫 글 " + created["message"]["id"]
    if parts:
        try:
            return result + " · " + _send(bridge, row, tid, parts)
        except DiscordError:
            return result + " · 추가 전송을 확인하지 못했습니다. 스레드를 확인하세요."
    return result


def _status(parent, channel, action):
    title = re.sub(r"^(?:\u2705 )+", "", channel["name"]).strip()
    labels = {"working": ("진행", "In progress"), "held": ("확인 필요", "Needs you"),
              "done": ("끝남", "Done")}
    tags = parent.get("available_tags", []) if parent else []
    statuses = {key: [t["id"] for t in tags if t["name"] in names] for key, names in labels.items()}
    fields = {}
    if all(statuses.values()):
        if len(statuses[action]) != 1:
            return None, "상태 태그가 여러 개입니다. thread tags로 직접 지정하세요."
        current = channel.get("applied_tags", [])
        status_ids = {tid for ids in statuses.values() for tid in ids}
        updated = [tid for tid in current if tid not in status_ids] + statuses[action]
        if len(updated) > 5:
            return None, "상태 태그를 추가하려면 기존 태그를 하나 줄이세요."
        if set(updated) != set(current):
            fields["applied_tags"] = updated
    elif action == "done" and title:
        title = "\u2705 " + title
    if not title or len(title) > 100:
        return None, "상태 변경 후 제목은 1~100자여야 합니다."
    if title != channel["name"]:
        fields["name"] = title
    return fields, None


def _thread(bridge, row, allowed, action, channel, text):
    if action in ("create", "from"):
        return _create(bridge, row, channel, action, text)
    if channel.get("type") not in _THREADS:
        return "스레드를 지정하세요."
    cid = channel["id"]
    parent = allowed.get(channel.get("parent_id"))
    if action == "title" and text:
        fields = {"name": text[:100].strip()}
    elif action == "tags" and text:
        if not parent or parent.get("type") not in _FORUM:
            return "허용된 포럼의 스레드만 태그를 바꿀 수 있습니다."
        ids, error = _tags(parent, text)
        if error:
            return error
        fields = {"applied_tags": ids}
    elif action in ("archive", "unarchive") and not text:
        fields = {"archived": action == "archive"}
    elif action in ("done", "working") and not text:
        fields, error = _status(parent, channel, action)
        if not fields:
            return error or "이미 요청한 상태입니다."
    else:
        return _HELP
    bridge.http.modify_channel(cid, **fields)
    return f"스레드 {cid}을 변경했습니다."


def control(bridge, row, room, command, allowed):
    """Run one admitted owner command using only the caller's fresh destinations."""
    group, rest = _word(command.strip())
    group = group.lower()
    if group in ("purpose", "thread"):
        action, rest = _word(rest)
        action = action.lower()
    elif group in ("send", "reply", "edit", "react", "remove"):
        action = group
    else:
        return _HELP
    if group == "purpose" and action == "list" and not rest:
        lines = []
        for cid, channel in allowed.items():
            purpose = bridge.store.get_meta("purpose:" + cid)
            if purpose:
                lines.append(f"{channel.get('name', '')} ({cid}) · {purpose}")
        return "등록된 용도\n" + "\n".join(lines) if lines else "등록된 용도가 없습니다."
    channel, text = _destination(rest, room, allowed)
    if not channel:
        return "허용된 채널이나 스레드의 ID 또는 고유한 이름을 지정하세요."
    if group == "thread":
        if action == "archive" and not text and channel["id"] == room and channel.get("type") in _THREADS:
            if room in bridge._questions().values():
                return "대기 중인 결정에 답하면 스레드가 자동으로 보관됩니다."
            bridge.store.set_rich(row["mid"], {"archive_after_reply": True})
            return "이 답글이 확인되면 스레드를 보관합니다."
        return _thread(bridge, row, allowed, action, channel, text)
    if group == "purpose":
        key = "purpose:" + channel["id"]
        if action == "get" and not text:
            purpose = bridge.store.get_meta(key)
            return "용도 · " + purpose if purpose else "등록된 용도가 없습니다."
        if action == "clear" and not text:
            bridge.store.set_meta(key, None)
            return "용도를 삭제했습니다."
        if action == "set" and text:
            bridge.store.set_meta(key, text)
            return "용도를 저장했습니다."
        return _HELP
    return _message(bridge, row, action, channel, text)
