package com.infinity.dailygroupmessenger.runtimeapi;

/** Per-bot, revocable capability bridge implemented by the trusted scheduler app. */
interface IBotHostBridge {
    String httpRequest(String method, String url, String headersJson, String bodyBase64, int timeoutMs);
    /**
     * Calls the Telegram Bot API for this bot. The host resolves the bot's token, so the token
     * never travels into the runtime companion. ``paramsJson`` is the request body for
     * ``POST``/``PUT``/``DELETE``, otherwise ignored.
     */
    String telegramCall(String method, String paramsJson);
}
