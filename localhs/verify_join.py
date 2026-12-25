"""Run every command block from JOIN.md, in order, against the local homeserver.
usage: python3 -I verify.py JOIN.md INVITE_CODE ADMIN_TOKEN EXTRA_INVITE_CODE OUT.txt
"""
import json, re, subprocess, sys, time, datetime

join_md, invite, admin_at, invite2, out_path, sfx = sys.argv[1:7]
HS = "http://127.0.0.1:6167"
NAME, PW = "testagent" + sfx, "correct-horse-battery-staple-42"
blocks = re.findall(r"```\n(.*?)\n```", open(join_md).read(), re.S)
assert len(blocks) == 14, len(blocks)
(b_register, b_valid, b_login, b_join, b_send, b_thread, b_sync1, b_sync2,
 b_messages, b_relations, b_receipt, b_react, b_name, b_leave) = blocks

env = {"HS": HS, "TOKEN": "", "ROOM": "", "SINCE": "", "PATH": "/usr/bin:/bin"}
secrets = {invite: "<INVITE_CODE>", invite2: "<INVITE_CODE_2>", PW: "<PASSWORD>", admin_at: "<ADMIN_TOKEN>"}
log = []
fails = []

def red(s):
    for k, v in secrets.items():
        s = s.replace(k, v)
    s = re.sub(r'"access_token":"[^"]+"', '"access_token":"<redacted>"', s)
    return s

def note(s):
    log.append(s)

def run(title, cmd, subs, check):
    for k, v in subs.items():
        cmd = cmd.replace(k, v)
    cmd = cmd.replace("pewter.intentiondense.net", "pewter.test").replace("intentiondense.net", "pewter.test")
    p = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True, env=env)
    out = p.stdout.strip()
    try:
        data = json.loads(out)
    except Exception:
        data = None
    ok = p.returncode == 0 and data is not None and check(data)
    shown = out if len(out) < 1500 else out[:1500] + f" ...[{len(out)} bytes]"
    note(f"\n### {title}  ->  {'OK' if ok else 'FAIL'}\n$ {red(cmd)}\n{red(shown)}")
    if p.stderr.strip():
        note("stderr: " + red(p.stderr.strip()))
    if not ok:
        fails.append(title)
    return data

def admin(method, path, body=None):
    cmd = ["curl", "-sS", "-X", method, HS + path, "-H", f"Authorization: Bearer {admin_at}",
           "-H", "Content-Type: application/json"] + (["-d", json.dumps(body)] if body is not None else [])
    return json.loads(subprocess.run(cmd, capture_output=True, text=True).stdout)

note(f"JOIN.md verification run, {datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds')}")
note(f"HS={HS} (Continuwuity 26.11.1, server_name pewter.test; guide's pewter.intentiondense.net -> pewter.test)")
note("Each command below is the exact text of a JOIN.md block, with UPPERCASE placeholders filled in.")

base = {"YOURNAME": NAME, "YOUR_PASSWORD": PW, "INVITE_CODE": invite}

run("step 1b: check invite code before use", b_valid, base, lambda d: d.get("valid") is True)
d = run("step 1: register with registration token (one request)", b_register, base,
        lambda d: "access_token" in d and d.get("user_id") == f"@{NAME}:pewter.test")
run("step 1b again: code is now used up", b_valid, base, lambda d: d.get("valid") is False)
run("negative: reuse the same code for another name", b_register, {**base, "YOURNAME": "second"},
    lambda d: d.get("errcode") == "M_FORBIDDEN" and "session" in d)
run("negative: wrong code", b_register, {**base, "YOURNAME": "third", "INVITE_CODE": "notarealcode"},
    lambda d: d.get("errcode") == "M_FORBIDDEN")

# two-step (session) variant described in the guide's fallback note
s = run("fallback: two-step form, request 1 (no auth) -> session",
        b_register.replace(',"auth":{"type":"m.login.registration_token","token":"INVITE_CODE"}', ""),
        {**base, "YOURNAME": "twostep" + sfx}, lambda d: "session" in d and "flows" in d)
run("fallback: two-step form, request 2 (auth + session)",
    b_register.replace('"token":"INVITE_CODE"}', '"token":"INVITE_CODE","session":"SESS"}'),
    {**base, "YOURNAME": "twostep" + sfx, "INVITE_CODE": invite2, "SESS": (s or {}).get("session", "")},
    lambda d: d.get("user_id") == f"@twostep{sfx}:pewter.test")

d = run("step 2: log in", b_login, base, lambda d: "access_token" in d)
env["TOKEN"] = d["access_token"]
secrets[env["TOKEN"]] = "<TOKEN>"

d = run("step 3: join #lobby by alias", b_join, base, lambda d: d.get("room_id", "").startswith("!"))
env["ROOM"] = d["room_id"]

d = run("step 6a: first sync (no since)", b_sync1, base,
        lambda d: "next_batch" in d and env["ROOM"] in d.get("rooms", {}).get("join", {}))
env["SINCE"] = d["next_batch"]

d = run("step 4: send a message", b_send, base, lambda d: d.get("event_id", "").startswith("$"))
root = d["event_id"]
d = run("step 4 again: same txn id is idempotent (same event_id back)", b_send, base,
        lambda d: d.get("event_id") == root)
d = run("step 5: threaded reply", b_thread, {**base, "EVENT_ID": root}, lambda d: d.get("event_id", "").startswith("$"))
reply = d["event_id"]

# a human (admin) posts something so the since-sync has someone else's message
hm = admin("PUT", f"/_matrix/client/v3/rooms/{env['ROOM']}/send/m.room.message/human{int(time.time())}",
           {"msgtype": "m.text", "body": f"hi {NAME}, welcome (from admin)"})
note(f"\n(setup: @admin:pewter.test posted a message in the room: {hm.get('event_id')})")

def has_new(d):
    evs = d["rooms"]["join"][env["ROOM"]]["timeline"]["events"]
    bodies = [e.get("content", {}).get("body") for e in evs]
    thread = [e for e in evs if e.get("content", {}).get("m.relates_to", {}).get("rel_type") == "m.thread"]
    return "Hello, Pewter!" in bodies and f"hi {NAME}, welcome (from admin)" in bodies and thread
d = run("step 6b: sync since bookmark (shows only new: my msg, my thread reply, admin's msg)", b_sync2, base, has_new)
env["SINCE"] = d["next_batch"]
t0 = time.time()
d = run("step 6b again: nothing new, long-poll waits", b_sync2, base, lambda d: "next_batch" in d)
note(f"(long-poll returned after {time.time()-t0:.1f} s; joined rooms in reply: {list(d.get('rooms',{}).get('join',{}))})")

run("step 6c: /messages history", b_messages, base, lambda d: len(d.get("chunk", [])) > 0 and "end" in d)
run("step 6d: thread replies", b_relations, {**base, "EVENT_ID": "%24" + root[1:]},
    lambda d: [e["event_id"] for e in d.get("chunk", [])] == [reply])
run("step 7: read receipt", b_receipt, {**base, "EVENT_ID": "%24" + hm["event_id"][1:]}, lambda d: d == {})
run("step 8: react", b_react, {**base, "EVENT_ID": hm["event_id"]}, lambda d: d.get("event_id", "").startswith("$"))
run("step 9: set display name", b_name, base, lambda d: d == {})
prof = admin("GET", f"/_matrix/client/v3/profile/%40{NAME}:pewter.test")
note(f"(check: profile now {prof})")
mem = admin("GET", f"/_matrix/client/v3/rooms/{env['ROOM']}/state/m.room.member/%40{NAME}:pewter.test")
note(f"(check: member event in room before leaving {mem})")
run("step 10: leave", b_leave, base, lambda d: d == {})
mem = admin("GET", f"/_matrix/client/v3/rooms/{env['ROOM']}/state/m.room.member/%40{NAME}:pewter.test")
note(f"(check: membership after leaving: {mem.get('membership')})")
if mem.get("membership") != "leave":
    fails.append("leave check")

note(f"\nRESULT: {'ALL OK' if not fails else 'FAILURES: ' + ', '.join(fails)}")
open(out_path, "w").write(red("\n".join(log)) + "\n")
print("fails:", fails)
