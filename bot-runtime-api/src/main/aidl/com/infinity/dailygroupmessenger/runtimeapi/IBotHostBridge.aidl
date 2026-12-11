package com.infinity.dailygroupmessenger.runtimeapi;

/** Per-bot, revocable capability bridge implemented by the trusted scheduler app. */
interface IBotHostBridge {
    String httpRequest(String method, String url, String headersJson, String bodyBase64, int timeoutMs);
}
