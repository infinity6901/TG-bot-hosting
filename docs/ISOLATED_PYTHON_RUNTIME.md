# Isolated Python runtime

Imported scripts run in `:bot-runtime`, a separate Android package with its own UID and no declared
permissions. The scheduler app keeps Telegram sessions, scheduler settings, other account data, and
bot configuration in its own package. A script receives only its own source, environment variables
from its `.env` (the bot token is not included), `data/` and `extra/` workspace, plus a narrow Binder
callback for logging, HTTP requests and Telegram Bot API calls.

The companion package does not have `INTERNET`. Python scripts must use
`bot_runtime.http_request(method, url, headers=None, body=None, timeout=15.0)` for HTTPS. Requests
are sent by the scheduler app, limited to 192 KiB per request/response (Binder transactions share a buffer of about 1 MiB and bodies cross it as base64 text), use a timeout of at most 60
seconds, and do not follow redirects automatically. Raw sockets and direct `urllib`/`requests`
networking in the companion will fail. To call Telegram use `bot_runtime.telegram(method, **params)`:
the scheduler resolves the bot token, so it never enters the companion.

`BOT_DATA_DIR` and `BOT_EXTRA_DIR` are paths in the companion package's private workspace. Existing
file and SQLite code can keep using those paths. On the first successful start, the companion imports
the bot's legacy data files and helper modules. After that, the companion copy is authoritative. The
old host-side data copy is removed after startup. Deleting a bot removes its companion workspace.
Uninstalling the companion app also removes those workspaces.

Each running bot gets its own CPython 3.13 interpreter in one of four companion processes (`:bot0` to
`:bot3`), so at most four Python bots run at once; a fifth fails to start with a clear error. This is
fault isolation: a crashing or hung bot does not affect the others. The processes share the companion
app's UID, so a script can still read other bots' workspace files and `.env` values. Do not run
mutually untrusted scripts together.

When a bot finishes, its slot process is ended, so the next bot starts on a fresh interpreter and never sees module caches, monkey patches or globals left by the previous one. Like a normal Python program, a bot keeps running while it has non-daemon threads; daemon threads are stopped when the main script returns.

`bot_runtime.write_data` checks a 32 MiB budget per bot against the bytes actually present in the data directory (rewriting one file does not accumulate). Plain `open()` bypasses
that accounting, so it is not a hard quota; the workspace archive imported at start is separately
capped at 32 MiB.

## Build and install

Build the companion APK in this repository and the scheduler (host) APK in the TG-Scheduler repository:

```powershell
.\gradlew :bot-runtime:assembleDebug      # this repository
# in the TG-Scheduler checkout:
.\gradlew :app:assembleDebug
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
