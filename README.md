# TG Bot Hosting Runtime

An Android companion APK which executes imported CPython bots in a separate package UID from its host application. The scheduler app retains its private data and Android permissions; bot code receives only its bot configuration, workspace, and a narrow Binder callback.

## Security model

This separates bot scripts from the host app's private files and Android permissions. Each running bot gets its own CPython interpreter in one of four private companion processes (`:bot0` to `:bot3`), so a crash, hang or memory blow-up in one bot does not take down the others. At most **four Python bots run at once**.

The processes **share one UID**, so this is fault isolation, not security isolation: a hostile script can still read other bots' workspace files. Run only scripts you trust together. Per-bot sandboxing would need a separate UID per bot.

The companion declares no Android permissions, disables cleartext traffic, and exposes its Binder services only behind the host app's signature permission. HTTPS requests and Telegram Bot API calls (`bot_runtime.telegram`) are brokered by the host, so the bot token stays in the scheduler app. Requests are bounded and do not follow redirects.

## Build

Requires JDK 17, Android SDK platform 35, and Python 3.13 for Chaquopy:

```shell
./gradlew :bot-runtime:assembleDebug :bot-runtime:assembleRelease
```

The companion APK is at `bot-runtime/build/outputs/apk/`. Its `versionName` comes from the `VERSION` file and its `versionCode` is derived from it (`major*10000 + minor*100 + patch`). Install it together with a host APK signed by the same key. Release signing reads `RELEASE_STORE_FILE`, `RELEASE_STORE_PASSWORD`, `RELEASE_KEY_ALIAS`, and `RELEASE_KEY_PASSWORD`.

## Host integration

The `bot-runtime-api` Android library contains the AIDL interfaces used by the host. Declare the signature permission `com.infinity.dailygroupmessenger.permission.BOT_RUNTIME`, query package `com.infinity.dailygroupmessenger.botruntime`, and bind to one of the slot services `com.infinity.dailygroupmessenger.runtime.PythonRuntimeService0` to `PythonRuntimeService3` (the host leases a free slot per bot and binds that component explicitly). `IBotRuntimeService.runtimeApiVersion()` reports the companion's API version; hosts should treat a missing method as version 0. The runtime setup and bot-facing APIs are documented in [ISOLATED_PYTHON_RUNTIME.md](docs/ISOLATED_PYTHON_RUNTIME.md).
