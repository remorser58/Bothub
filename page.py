"""A read-only page of what the hub is doing. One static HTML file: no script, no request, no key."""
from html import escape
import time

from core import FINAL, HINTS, PRODUCTS

STYLE = """
:root{color-scheme:light dark;--bg:#f6f7f9;--card:#fff;--ink:#15181d;--soft:#5d6673;--line:#dfe3e8;
--ok:#12805c;--warn:#b25c00;--bad:#b3261e;--idle:#8a94a3;--bar:#e9edf2}
@media (prefers-color-scheme:dark){:root{--bg:#111418;--card:#1a1f25;--ink:#e8ebef;--soft:#a2abb8;
--line:#2c333c;--ok:#3ecf9a;--warn:#f0a756;--bad:#ff8a80;--idle:#74808f;--bar:#262d35}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.55 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:1080px;margin:0 auto;padding:28px 20px 56px}
header{display:flex;flex-wrap:wrap;gap:4px 16px;align-items:baseline;margin-bottom:8px}
h1{font-size:22px;margin:0}
h2{font-size:16px;margin:32px 0 12px}
p{margin:6px 0}
.soft{color:var(--soft)}
.small{font-size:13px}
code,.id{font:12.5px/1.5 ui-monospace,SFMono-Regular,Menlo,monospace;overflow-wrap:anywhere}
.grid{display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(225px,1fr))}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px 16px}
.card h3{font-size:15px;margin:0 0 2px;display:flex;justify-content:space-between;gap:8px;align-items:center}
.pill{font-size:12px;font-weight:600;border-radius:999px;padding:1px 9px;border:1px solid currentColor;white-space:nowrap}
.ok{color:var(--ok)}.warn{color:var(--warn)}.bad{color:var(--bad)}.idle{color:var(--idle)}
.figures{display:flex;gap:18px;margin:10px 0 8px}
.figures b{display:block;font-size:20px;line-height:1.2}
.meter{height:6px;border-radius:3px;background:var(--bar);overflow:hidden}
.meter i{display:block;height:100%;background:var(--ok)}
.meter i.full{background:var(--warn)}
.accounts{margin-top:12px;border-top:1px solid var(--line);padding-top:8px;font-size:13px}
.accounts summary{cursor:pointer}
.accounts ul{margin:4px 0 0;padding:0;list-style:none}
.accounts li{padding:6px 0;overflow-wrap:anywhere}
.accounts li+li{border-top:1px solid var(--line)}
ul.todo{list-style:none;margin:0;padding:0;display:grid;gap:8px}
ul.todo li{background:var(--card);border:1px solid var(--line);border-left:4px solid var(--warn);
border-radius:8px;padding:10px 14px}
ul.todo li.is-bad{border-left-color:var(--bad)}
.scroll{overflow-x:auto;background:var(--card);border:1px solid var(--line);border-radius:12px}
table{border-collapse:collapse;width:100%;min-width:560px}
th,td{text-align:left;padding:8px 12px;border-bottom:1px solid var(--line);vertical-align:top}
th{font-size:12.5px;color:var(--soft);font-weight:600;white-space:nowrap}
tr:last-child td{border-bottom:0}
td.num,th.num{text-align:right;font-variant-numeric:tabular-nums}
td.when{white-space:nowrap}
.days{display:grid;gap:6px;margin-top:14px}
.day{display:grid;grid-template-columns:92px 1fr 64px;gap:10px;align-items:center}
.stack{display:flex;height:14px;border-radius:4px;background:var(--bar);overflow:hidden}
.stack i{display:block;height:100%}
.stack .done{background:var(--ok)}.stack .lost{background:var(--bad)}.stack .open{background:var(--idle)}
.legend{display:flex;flex-wrap:wrap;gap:4px 16px;margin-top:10px}
.legend i{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:6px}
footer{margin-top:36px}
"""
NAMES = {"dots": "Dots", "gemini": "Gemini", "gemini-agent": "Gemini Agent", "duet": "Duet", "muse": "Muse",
         "pickle": "Pickle", "keyring": "Keyring", "bird": "Bird", "modu": "Modutomation"}
# A state that ended without an answer, and one that is still open.
LOST = FINAL - {"completed"}


def collect(call, days):
    """Everything the page shows, read through the owner API. Prompts and answers are never read."""
    return {"status": call("hub_status", {}), "unfinished": call("hub_jobs", {"active": True}),
            "recent": call("hub_jobs", {}), "usage": call("hub_usage", {"days": days}),
            "threads": call("hub_thread_read", {})}


def text(value):
    return escape(str(value), quote=True)


def clock(stamp):
    return time.strftime("%m-%d %H:%M", time.localtime(stamp)) if type(stamp) is int else "—"


def span(seconds):
    """A length of time in the two largest units."""
    seconds = max(0, int(seconds))
    for size, unit, part, small in ((86400, "일", 3600, "시간"), (3600, "시간", 60, "분"), (60, "분", 1, "초")):
        if seconds >= size:
            rest = seconds % size // part
            return f"{seconds // size}{unit}" + (f" {rest}{small}" if rest else "")
    return f"{seconds}초"


def whole(value):
    """A count as the hub reports it. Anything else counts as nothing."""
    return value if type(value) is int and value >= 0 else 0


def hint(code):
    return HINTS.get(code, "") if isinstance(code, str) else ""


def attention(data, now):
    """What the owner should look at, most pressing first: (kind, title, detail)."""
    items = []
    for name, route in data["status"].items():
        unnamed = [str(row.get("account")) for row in route.get("unnamed_holds", [])]
        if unnamed:
            # Shown beside a pause of the route as well: lifting the pause does not lift these.
            blocked = not route.get("accounts")
            # A route that still names accounts takes jobs: the hint of a refused request would be wrong there.
            items.append(("bad" if blocked else "warn",
                          f"{NAMES.get(name, name)} 경로의 설정에 없는 계정에 보류가 남아 있습니다 "
                          f"({', '.join(unnamed)})." + (" 이 경로는 새 작업을 받지 않습니다." if blocked else ""),
                          hint("account_hold_unnamed") if blocked
                          else f"python3 -B bothub.py resume {name} --account <계정>"))
        if route.get("paused"):
            held = whole(route.get("queued")) + whole(route.get("in_flight"))
            items.append(("bad", f"{NAMES.get(name, name)} 경로가 멈춰 있습니다 ({route['paused']})."
                          + (f" 끝나지 않은 작업 {held}건이 기다립니다." if held else ""), hint(route["paused"])))
            continue
        for member in route.get("accounts", []):
            queued = whole(member.get("queued"))
            if member.get("paused") and queued:
                items.append(("warn", f"{NAMES.get(name, name)}의 {member['account']} 계정이 보류되어 "
                              f"작업 {queued}건이 기다립니다.", hint(member["paused"])))
        if route.get("configured") and whole(route.get("dispatches_5h")) >= (whole(route.get("dispatch_cap_5h")) or 1 << 62):
            items.append(("warn", f"{NAMES.get(name, name)} 경로가 5시간 배정 한도에 닿았습니다.",
                          "가장 오래된 배정이 5시간을 넘기면 다시 보냅니다."))
    for job in data["recent"]["jobs"]:
        if job.get("state") in LOST and now - whole(job.get("ended_at")) < 86400:
            code = job.get("error") or job["state"]
            items.append(("warn", f"{job.get('sender')} → {job.get('model')} 작업이 답 없이 끝났습니다 "
                          f"({code}, {clock(job.get('ended_at'))}).", hint(code)))
    for thread in data["threads"]["threads"]:
        if whole(thread.get("pending")):
            items.append(("warn", f"스레드 ‘{thread.get('title')}’에 답을 기다리는 요청이 {thread['pending']}건 있습니다.",
                          "python3 -B bothub.py thread read " + str(thread.get("id"))))
    return items


def accounts_view(members):
    if not members:
        return ""
    rows = []
    for member in members:
        paused = member.get("paused")
        hold = f' <span class="warn">보류 · {text(paused)}</span>' if paused else ""
        rows.append(f'<li><b>{text(member["account"])}</b>{hold}<div class="soft">'
                    f'대기 {whole(member.get("queued"))} · 진행 {whole(member.get("in_flight"))} · '
                    f'5시간 배정 {whole(member.get("dispatches_5h"))}</div></li>')
    return f'<details class="accounts"><summary>계정 {len(rows)}개</summary><ul>{"".join(rows)}</ul></details>'


def routes(status):
    cards = []
    for name, route in status.items():
        members = route.get("accounts", [])
        held = sum(bool(member.get("paused")) for member in members)
        if not route.get("configured"):
            state, label = "idle", "꺼짐"
        elif route.get("paused"):
            state, label = "bad", "멈춤"
        elif route.get("unnamed_holds") and not members:
            # The route names no account while a hold on a former one remains: it takes no new job.
            state, label = "bad", "보류 남음"
        elif held:
            state, label = ("bad", "전체 보류") if held == len(members) else ("warn", "일부 보류")
        else:
            state, label = "ok", "정상"
        used, cap = whole(route.get("dispatches_5h")), whole(route.get("dispatch_cap_5h"))
        share = min(100, round(100 * used / cap)) if cap else 0
        cards.append(
            f'<div class="card"><h3>{text(NAMES.get(name, name))}<span class="pill {state}">{label}</span></h3>'
            f'<div class="soft small">{text(PRODUCTS.get(name, name))}'
            + (f' · {text(route["paused"])}' if route.get("paused") else "") + "</div>"
            f'<div class="figures"><div><b>{text(route.get("queued", 0))}</b><span class="soft small">대기</span></div>'
            f'<div><b>{text(route.get("in_flight", 0))}</b><span class="soft small">진행</span></div>'
            f'<div><b>{text(used)}</b><span class="soft small">5시간 배정'
            + (f" / {text(cap)}" if cap else "") + "</span></div></div>"
            f'<div class="meter"><i class="{"full" if share >= 100 else ""}" style="width:{share}%"></i></div>'
            + accounts_view(members) + '</div>')
    return '<div class="grid">' + "".join(cards) + "</div>"


def jobs(listing, now, finished):
    if not listing["jobs"]:
        return '<p class="soft">' + ("끝난 작업이 없습니다." if finished else "끝나지 않은 작업이 없습니다.") + "</p>"
    rows = []
    for job in listing["jobs"]:
        state = job.get("state")
        tone = "ok" if state == "completed" else "bad" if state in LOST else "warn" if state == "queued" else "idle"
        code = job.get("error")
        when = job.get("ended_at") if finished else job.get("created_at")
        age = span(now - when) + " 전" if type(when) is int else "—"
        account = " · " + text(job["account"]) if job.get("account") else ""
        rows.append(
            f'<tr><td><span class="pill {tone}">{text(state)}</span>'
            + (f'<div class="soft small" title="{text(hint(code))}">{text(code)}</div>' if code and code != state else "")
            + f'</td><td>{text(job.get("sender"))} → {text(job.get("model"))}{account}'
            f'<div class="soft small">{text(job.get("role"))} · {text(job.get("workspace"))}</div></td>'
            f'<td class="when">{clock(when)}<div class="soft small">{age}</div></td>'
            f'<td class="id">{text(job.get("thread") or "—")}</td><td class="id">{text(job.get("id"))}</td></tr>')
    head = ("<tr><th>상태</th><th>보낸 쪽 → 받는 쪽</th><th>" + ("끝난 때" if finished else "맡긴 때")
            + "</th><th>스레드</th><th>작업 번호</th></tr>")
    more = '<p class="soft small">최근 50건만 보입니다. 나머지는 python3 -B bothub.py jobs 로 봅니다.</p>' \
        if listing.get("more") else ""
    return f'<div class="scroll"><table><thead>{head}</thead><tbody>{"".join(rows)}</tbody></table></div>{more}'


def split(bucket):
    """Answered, ended without an answer, still open."""
    states = bucket.get("states", {})
    done = whole(states.get("completed"))
    lost = sum(whole(count) for state, count in states.items() if state in LOST)
    return done, lost, max(0, whole(bucket.get("asked")) - done - lost)


def usage(report):
    rows = []
    for name, bucket in report["routes"].items():
        done, lost, still = split(bucket)
        seconds = bucket.get("avg_seconds")
        rows.append(f'<tr><td>{text(NAMES.get(name, name))}</td><td class="num">{text(bucket.get("asked", 0))}</td>'
                    f'<td class="num">{text(bucket.get("sent", 0))}</td><td class="num">{done}</td>'
                    f'<td class="num">{lost}</td><td class="num">{still}</td>'
                    f'<td class="num">{span(seconds) if type(seconds) in (int, float) else "—"}</td></tr>')
    table = ('<div class="scroll"><table><thead><tr><th>경로</th><th class="num">맡김</th><th class="num">보냄</th>'
             '<th class="num">답 받음</th><th class="num">답 없이 끝남</th><th class="num">진행 중</th>'
             f'<th class="num">평균 걸린 시간</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div>')
    totals = []
    for day in report["by_day"]:
        parts = [split(bucket) for bucket in day["routes"].values()]
        totals.append((day["day"], *(sum(part[n] for part in parts) for n in range(3))))
    most = max([sum(row[1:]) for row in totals] or [0]) or 1
    lines = []
    for day, done, lost, still in totals:
        bars = "".join(f'<i class="{kind}" style="width:{100 * count / most:.2f}%"></i>'
                       for kind, count in (("done", done), ("lost", lost), ("open", still)) if count)
        lines.append(f'<div class="day"><span class="soft small">{text(day)}</span><div class="stack">{bars}</div>'
                     f'<span class="small">{done + lost + still}건</span></div>')
    legend = ('<div class="legend soft small"><span><i style="background:var(--ok)"></i>답 받음</span>'
              '<span><i style="background:var(--bad)"></i>답 없이 끝남</span>'
              '<span><i style="background:var(--idle)"></i>진행 중</span></div>')
    return table + '<div class="days">' + "".join(lines) + "</div>" + legend


def threads(listing):
    if not listing["threads"]:
        return '<p class="soft">열린 스레드가 없습니다.</p>'
    rows = "".join(
        f'<tr><td>{text(item.get("title"))}</td><td>{text(", ".join(map(str, item.get("members", []))))}</td>'
        f'<td class="num">{text(item.get("posts", 0))}</td><td class="num">{text(item.get("pending", 0))}</td>'
        f'<td class="when">{clock(item.get("updated_at"))}</td><td class="id">{text(item.get("id"))}</td></tr>'
        for item in listing["threads"])
    return ('<div class="scroll"><table><thead><tr><th>제목</th><th>참여자</th><th class="num">글</th>'
            '<th class="num">답 대기</th><th>마지막 글</th><th>스레드 번호</th></tr></thead>'
            f"<tbody>{rows}</tbody></table></div>")


def duet(record):
    if record is None:
        return '<p class="soft">저장된 기록을 읽을 수 없습니다. python3 -B bothub.py duet-usage --record 로 다시 기록하세요.</p>'
    if record.get("recorded_at") is None:
        return '<p class="soft">기록이 없습니다. python3 -B bothub.py duet-usage --record 로 기록합니다.</p>'
    cards = []
    for key, label in (("weekly", "Claude Duet 크레딧"), ("last_24h", "24시간 한도")):
        meter = record.get(key) or {}
        cards.append(f'<div class="card"><h3>{label}</h3><div class="figures"><div><b>${text(meter.get("remaining"))}</b>'
                     f'<span class="soft small">남음 · ${text(meter.get("used"))} / ${text(meter.get("limit"))} 사용</span>'
                     "</div></div></div>")
    return ('<div class="grid">' + "".join(cards) + "</div>"
            f'<p class="soft small">{clock(record["recorded_at"])}에 직접 기록한 값입니다. 결제 화면의 값이 아니며 '
            "전송을 막거나 풀지 않습니다.</p>")


def render(data, now):
    todo = attention(data, now)
    listed = "".join(f'<li class="is-{kind}"><div>{text(title)}</div>'
                     + (f'<div class="soft small">{text(detail)}</div>' if detail else "") + "</li>"
                     for kind, title, detail in todo)
    days = data["usage"]["days"]
    ended = [job for job in data["recent"]["jobs"] if job.get("state") in FINAL]
    # The board is newest first by when a job was asked. This list is by when it ended.
    ended.sort(key=lambda job: whole(job.get("ended_at")), reverse=True)
    recent = {**data["recent"], "jobs": ended[:20], "more": False}
    body = (
        f'<header><h1>Bot Hub</h1><span class="soft small">{time.strftime("%Y-%m-%d %H:%M", time.localtime(now))} '
        "기준 · 읽기 전용</span></header>"
        '<p class="soft small">이 파일은 만든 시점의 사본입니다. 요청 원문과 답변, 키는 들어 있지 않습니다. '
        "다시 만들려면 python3 -B bothub.py page 를 실행하세요.</p>"
        '<h2 id="attention">확인할 일</h2>'
        + (f'<ul class="todo">{listed}</ul>' if todo else '<p class="soft">지금 확인할 일이 없습니다.</p>')
        + '<h2 id="routes">경로</h2>' + routes(data["status"])
        + '<h2 id="unfinished">끝나지 않은 작업</h2>' + jobs(data["unfinished"], now, False)
        + f'<h2 id="usage">최근 {text(days)}일 사용량</h2>' + usage(data["usage"])
        + '<h2 id="recent">최근에 끝난 작업</h2>' + jobs(recent, now, True)
        + '<h2 id="threads">스레드</h2>' + threads(data["threads"])
        + '<h2 id="duet">Duet 크레딧 기록</h2>' + duet(data.get("duet"))
        + '<footer class="soft small">배정 수와 사용량은 이 허브의 원장에서 센 값입니다. 제공자 계정의 잔여 한도가 아닙니다.</footer>')
    return ('<!doctype html>\n<html lang="ko"><head><meta charset="utf-8">'
            '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'">'
            '<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="referrer" content="no-referrer">'
            f"<title>Bot Hub 상태</title><style>{STYLE}</style></head><body><main>{body}</main></body></html>\n")
