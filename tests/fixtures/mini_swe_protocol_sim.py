"""Protocol simulator for the mini-SWE host. Behaviour selected by env SIM_MODE."""
import json, os, sys, time

MODE = os.environ.get("SIM_MODE", "ready")

def send(msg):
    sys.stdout.write(json.dumps(msg) + "\n")
    sys.stdout.flush()

def read():
    line = sys.stdin.readline()
    return json.loads(line) if line else None

send({"type": "READY", "version": "sim-0", "model": "sim-model", "mode": "restricted",
      "allowedCommands": ["ls"], "hasOpenAIKey": "OPENAI_API_KEY" in os.environ})

if MODE == "orphan-action":
    send({"type": "ACTION_REQUEST", "id": "o1", "action": {"command": "ls"}, "cwd": "/x", "timeoutMs": 50})
    reply = read()
    sys.stderr.write("GOT " + json.dumps(reply, sort_keys=True) + "\n"); sys.stderr.flush()
    send({"type": "RESULT", "status": "DONE", "exitStatus": "ok"})
    sys.exit(0)

while True:
    msg = read()
    if msg is None:
        break
    if msg.get("type") != "RUN":
        send({"type": "RUN_ERROR", "error": "expected RUN"})
        continue
    if MODE == "run-error":
        send({"type": "RUN_ERROR", "error": "boom"})
    elif MODE == "hang":
        while True:
            time.sleep(1)
    elif MODE == "text":
        sys.stdout.write("not json here\n"); sys.stdout.flush()
        send({"type": "RESULT", "status": "SUBMITTED", "exitStatus": "ok", "submission": "p", "sessionId": msg.get("sessionId"), "usage": {"tokens": 3}, "cost": 0.01})
    elif MODE == "result-exit":
        send({"type": "RESULT", "status": "SUBMITTED", "exitStatus": "ok", "submission": "last", "sessionId": msg.get("sessionId")})
        sys.stdout.flush()
        os._exit(0)
    elif MODE == "env-report":
        send({"type": "RESULT", "status": "SUBMITTED", "exitStatus": "ok", "submission": json.dumps({"hasOpenAIKey": "OPENAI_API_KEY" in os.environ}, sort_keys=True), "sessionId": msg.get("sessionId")})
    elif MODE == "stderr":
        sys.stderr.write("warn line\n"); sys.stderr.flush()
        send({"type": "RESULT", "status": "SUBMITTED", "exitStatus": "ok", "submission": "p", "sessionId": msg.get("sessionId")})
    elif MODE in ("action", "action-fail"):
        send({"type": "EVENT", "event": {"type": "AGENT_STEP", "step": 1}})
        send({"type": "ACTION_REQUEST", "id": "a1", "action": {"command": "ls"}, "cwd": "/work", "timeoutMs": 100})
        reply = read()
        status = "FAILED" if reply.get("error") else "SUBMITTED"
        send({"type": "RESULT", "status": status, "exitStatus": "ok", "submission": json.dumps(reply, sort_keys=True), "sessionId": msg.get("sessionId")})
    else:
        send({"type": "RESULT", "status": "SUBMITTED", "exitStatus": "ok", "submission": "patch", "sessionId": msg.get("sessionId"), "usage": {"tokens": 5}, "cost": 0.02})
