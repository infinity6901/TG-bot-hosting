package com.infinity.dailygroupmessenger.runtimeapi;

/** Events emitted by the companion runtime for the bot run which owns this callback. */
interface IBotRuntimeEvents {
    void onLog(String level, String text);
    void onStarted();
    void onFinished(String errorMessage);
}
