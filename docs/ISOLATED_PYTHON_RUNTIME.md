# Isolated Python runtime

Imported scripts run in `:bot-runtime`, a separate Android package with its own UID and no declared
permissions. The scheduler app keeps Telegram sessions, scheduler settings, other account data, and
bot configuration in its own package. A script receives only its own source, environment (including
its configured bot token), `data/` and `extra/` workspace, plus a narrow Binder callback for logging
and HTTP requests.

The companion package does not have `INTERNET`. Python scripts must use
`bot_runtime.http_request(method, url, headers=None, body=None, timeout=15.0)` for HTTPS. Requests
are sent by the scheduler app, limited to 512 KiB per request/response, use a timeout of at most 60
seconds, and do not follow redirects automatically. Raw sockets and direct `urllib`/`requests`
networking in the companion will fail. The HTTP callback is shared by scripts running in the runtime
process; run only scripts you trust together.

`BOT_DATA_DIR` and `BOT_EXTRA_DIR` are paths in the companion package's private workspace. Existing
file and SQLite code can keep using those paths. On the first successful start, the companion imports
the bot's legacy data files and helper modules. After that, the companion copy is authoritative. The
old host-side data copy is removed after startup. Deleting a bot removes its companion workspace.
Uninstalling the companion app also removes those workspaces.

Scripts share one CPython 3.13 process and the companion app's UID. This protects the scheduler app's
files and Android permissions; it does not isolate bots from one another. A script running alongside
other bots can inspect their in-memory Python state and companion workspaces, including configured
tokens. Do not run mutually untrusted scripts together.

## Build and install

Build both APKs:

```powershell
.\gradlew :app:assembleDebug :bot-runtime:assembleDebug
```

Install the runtime companion and the scheduler app with the same signing key:

```powershell
adb install -r bot-runtime/build/outputs/apk/debug/bot-runtime-debug.apk
adb install -r app/build/outputs/apk/debug/app-debug.apk
```

Release builds use the same `RELEASE_STORE_FILE`, `RELEASE_STORE_PASSWORD`, `RELEASE_KEY_ALIAS`, and
`RELEASE_KEY_PASSWORD` settings for both APKs. Install/update both together. The scheduler reports a
clear start error if the companion is missing or signed with a different key.

## Script APIs

```python
import os
import sqlite3
import bot_runtime

db = sqlite3.connect(os.path.join(os.environ["BOT_DATA_DIR"], "state.sqlite3"))
db.execute("CREATE TABLE IF NOT EXISTS state (value TEXT)")
db.commit()
db.close()

response = bot_runtime.http_request(
    "POST",
    "https://example.com/api",
    headers={"Content-Type": "application/json"},
    body='{"ok": true}',
)
print(response["status"], response["body"])
```

`bot_runtime.should_stop()` remains the cooperative stop signal. Normal `print()` and logging output
continues to appear in the app's bot log.
