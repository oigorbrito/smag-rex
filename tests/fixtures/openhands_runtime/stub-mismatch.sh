#!/bin/sh
case "$2" in *importlib.metadata*) echo '{"openhands-sdk":"1.0.0","openhands-tools":"1.49.2","openhands-workspace":"1.49.2","openhands-agent-server":"1.49.2"}' ;; *) echo '{"ok": true, "errors": {}}' ;; esac
