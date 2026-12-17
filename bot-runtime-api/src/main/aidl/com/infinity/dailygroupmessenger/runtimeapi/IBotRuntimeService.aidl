package com.infinity.dailygroupmessenger.runtimeapi;

import android.os.ParcelFileDescriptor;
import com.infinity.dailygroupmessenger.runtimeapi.IBotHostBridge;
import com.infinity.dailygroupmessenger.runtimeapi.IBotRuntimeEvents;

/** Remote Python execution API. Script source and capabilities are bot-scoped. */
interface IBotRuntimeService {
    void startBot(String botId, String botName, String scriptSource, String envJson,
                  in ParcelFileDescriptor workspaceArchive,
                  IBotHostBridge hostBridge, IBotRuntimeEvents events);
    void stopBot(String botId);
    /** Added after the first release: hosts should treat a missing method as version 0. */
    int runtimeApiVersion();
}
