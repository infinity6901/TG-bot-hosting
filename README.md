# TG Bot Hosting Runtime

An Android companion APK which executes imported CPython bots in a separate package UID from its host application. The scheduler app retains its private data and Android permissions; bot code receives only its bot configuration, workspace, and a narrow Binder callback.

## Security model

This separates bot scripts from the host app's private files and Android permissions. Bots **share one CPython process, companion UID, workspace visibility, and network callback**. A running bot can inspect other bots' runtime memory and workspace data. Run only mutually trusted scripts together. This project does not provide per-bot sandboxing.

The companion declares no Android permissions, disables cleartext traffic, and exposes its Binder service only behind the host app's signature permission. HTTPS requests are brokered by the host, bounded, and do not follow redirects.

## Build

Requires JDK 17, Android SDK platform 35, and Python 3.13 for Chaquopy:

```shell
./gradlew :bot-runtime:assembleDebug :bot-runtime:assembleRelease
```

The companion APK is at `bot-runtime/build/outputs/apk/`. Install it together with a host APK signed by the same key. Release signing reads `RELEASE_STORE_FILE`, `RELEASE_STORE_PASSWORD`, `RELEASE_KEY_ALIAS`, and `RELEASE_KEY_PASSWORD`.

## Host integration

The `bot-runtime-api` Android library contains the AIDL interfaces used by the host. Declare the signature permission `com.infinity.dailygroupmessenger.permission.BOT_RUNTIME`, query package `com.infinity.dailygroupmessenger.botruntime`, and bind to `com.infinity.dailygroupmessenger.runtime.PythonRuntimeService`. The runtime setup and bot-facing APIs are documented in [ISOLATED_PYTHON_RUNTIME.md](docs/ISOLATED_PYTHON_RUNTIME.md).
