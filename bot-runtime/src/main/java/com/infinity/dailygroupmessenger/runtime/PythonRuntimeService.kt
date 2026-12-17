package com.infinity.dailygroupmessenger.runtime

import android.app.Service
import android.content.Intent
import android.os.IBinder
import android.os.ParcelFileDescriptor
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import com.infinity.dailygroupmessenger.runtimeapi.IBotHostBridge
import com.infinity.dailygroupmessenger.runtimeapi.IBotRuntimeEvents
import com.infinity.dailygroupmessenger.runtimeapi.IBotRuntimeService
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import java.util.concurrent.ConcurrentHashMap
import java.io.File
import java.io.FileOutputStream
import java.nio.file.Files
import java.util.zip.ZipInputStream

/**
 * CPython runs in this companion APK's Android UID, separate from the scheduler app's UID.
 * This package deliberately declares no Android permissions. The only access back to the host is
 * the per-run Binder capability passed to [startBot].
 *
 * Subclasses ([PythonRuntimeService0] … [PythonRuntimeService3]) run the same code in their own
 * private Android process so each hosted bot gets a dedicated CPython interpreter.
 */
open class PythonRuntimeService : Service() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val runs = ConcurrentHashMap<String, IBotRuntimeEvents>()
    private val deleteWhenStopped = ConcurrentHashMap.newKeySet<String>()
    private val stopRequested = ConcurrentHashMap.newKeySet<String>()

    private val binder = object : IBotRuntimeService.Stub() {
        override fun startBot(
            botId: String,
            botName: String,
            scriptSource: String,
            envJson: String,
            workspaceArchive: ParcelFileDescriptor,
            hostBridge: IBotHostBridge,
            events: IBotRuntimeEvents
        ) {
            try {
                require(botId.length <= 128 && BOT_ID.matches(botId)) { "Invalid bot id" }
                require(botName.length <= MAX_BOT_NAME_CHARS) { "Bot name is too long" }
                require(scriptSource.toByteArray(Charsets.UTF_8).size <= MAX_SCRIPT_BYTES) {
                    "Python script exceeds the ${MAX_SCRIPT_BYTES / 1024} KiB runtime limit"
                }
                require(envJson.toByteArray(Charsets.UTF_8).size <= MAX_ENV_BYTES) {
                    "Bot environment exceeds the ${MAX_ENV_BYTES / 1024} KiB runtime limit"
                }
                check(runs.isEmpty() || runs.containsKey(botId)) {
                    "Runtime slot already occupied by another bot"
                }
                check(runs.putIfAbsent(botId, events) == null) { "Bot $botId already has a Python run" }
            } catch (t: Throwable) {
                runCatching { workspaceArchive.close() }
                throw t
            }
            scope.launch {
                var error: String? = null
                var workspace: File? = null
                try {
                    val prepared = prepareWorkspace(botId, scriptSource, workspaceArchive)
                    workspace = prepared
                    ensurePythonStarted()
                    if (stopRequested.contains(botId)) {
                        // Stop arrived while the workspace/interpreter was still being prepared:
                        // honour it instead of starting the script.
                        runCatching { events.onLog("INFO", "Stopped before the script started.") }
                    } else {
                        Python.getInstance().getModule("bot_host").callAttr(
                            "run_bot",
                            botId,
                            File(prepared, "script.py").absolutePath,
                            envJson,
                            prepared.absolutePath,
                            File(prepared, "data").absolutePath,
                            File(prepared, "extra").absolutePath,
                            RuntimeLogSink(events),
                            scriptSource,
                            hostBridge
                        )
                    }
                } catch (t: Throwable) {
                    error = t.message ?: t.javaClass.simpleName
                    runCatching { events.onLog("ERROR", error.orEmpty().take(MAX_ERROR_CHARS)) }
                } finally {
                    if (stopRequested.remove(botId)) confirmThreadsGone(botId, events)
                    runs.remove(botId, events)
                    if (deleteWhenStopped.remove(botId)) (workspace ?: workspaceDir(botId)).deleteRecursively()
                    runCatching { events.onFinished(error?.take(MAX_ERROR_CHARS)) }
                    if (runs.isEmpty() && deleteWhenStopped.isEmpty()) stopSelf()
                }
            }
        }

        override fun runtimeApiVersion(): Int = RUNTIME_API_VERSION

        override fun stopBot(botId: String) {
            if (!runs.containsKey(botId)) return
            stopRequested += botId
            scope.launch {
                // No fixed retry budget: keep signalling until Python has registered the run (cold
                // start can take longer than any timeout) or the run is gone.
                while (runs.containsKey(botId)) {
                    val signalled = runCatching {
                        Python.isStarted() && Python.getInstance().getModule("bot_host")
                            .callAttr("stop_bot", botId).toString() == "True"
                    }.getOrDefault(false)
                    if (signalled) return@launch
                    delay(STOP_SIGNAL_INTERVAL_MS)
                }
            }
        }

    }

    override fun onBind(intent: Intent?): IBinder = binder

    override fun onCreate() {
        super.onCreate()
        val filesRoot = filesDir.canonicalFile
        val requestedRoot = File(filesRoot, "bots")
        if (Files.isSymbolicLink(requestedRoot.toPath())) requestedRoot.delete()
        requestedRoot.mkdirs()
        val botsRoot = requestedRoot.canonicalFile
        if (botsRoot.parentFile != filesRoot) return
        botsRoot.listFiles()
            ?.filter { File(it, ".delete_pending").exists() }
            ?.forEach { it.deleteRecursively() }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_DELETE_BOT) {
            val botId = intent.getStringExtra(EXTRA_BOT_ID)
            if (!botId.isNullOrBlank() && BOT_ID.matches(botId)) {
                if (runs.containsKey(botId)) {
                    deleteWhenStopped += botId
                    File(workspaceDir(botId), ".delete_pending").writeText("1")
                    runCatching { binder.stopBot(botId) }
                } else {
                    workspaceDir(botId).deleteRecursively()
                }
            }
            if (runs.isEmpty()) stopSelf(startId)
        }
        return START_NOT_STICKY
    }

    override fun onDestroy() {
        if (Python.isStarted()) {
            runs.keys.toList().forEach { botId ->
                runCatching { Python.getInstance().getModule("bot_host").callAttr("stop_bot", botId) }
            }
        }
        val pythonWasStarted = Python.isStarted()
        scope.cancel()
        super.onDestroy()
        // A slot process hosts one CPython interpreter whose module cache, builtins and monkey
        // patches survive a bot. Ending the process guarantees the next bot starts on a clean one.
        if (pythonWasStarted) android.os.Process.killProcess(android.os.Process.myPid())
    }

    private fun ensurePythonStarted() {
        // Bots start on parallel IO threads; Python.start() must run exactly once.
        synchronized(PYTHON_START_LOCK) {
            if (!Python.isStarted()) Python.start(AndroidPlatform(applicationContext))
        }
    }

    /**
     * After a stop request, wait until every thread of the bot (not just its run thread) is gone, so
     * the host's STOPPED state is honest. Logs a warning when threads survive the timeout.
     */
    private suspend fun confirmThreadsGone(botId: String, events: IBotRuntimeEvents) {
        if (!Python.isStarted()) return
        val deadline = System.nanoTime() + THREAD_CONFIRM_MS * 1_000_000L
        while (true) {
            val live = runCatching {
                Python.getInstance().getModule("bot_host").callAttr("live_thread_count", botId).toInt()
            }.getOrDefault(0)
            if (live == 0) return
            if (System.nanoTime() >= deadline) {
                val message = "$live thread(s) of this bot are still running after stop"
                runCatching { events.onLog("WARN", message) }
                return
            }
            delay(THREAD_CONFIRM_POLL_MS)
        }
    }

    private fun prepareWorkspace(botId: String, scriptSource: String, archive: ParcelFileDescriptor): File {
        val root = workspaceDir(botId)
        val data = File(root, "data")
        val extra = File(root, "extra")
        removeUnsafeLink(data)
        removeUnsafeLink(extra)
        data.mkdirs()
        extra.deleteRecursively()
        extra.mkdirs()
        val migratedMarker = File(root, ".data_imported")
        val importData = !migratedMarker.exists()
        extractWorkspaceArchive(archive, data, extra, importData)
        if (importData) migratedMarker.writeText("1")
        File(root, "script.py").writeText(scriptSource, Charsets.UTF_8)
        return root
    }

    private fun removeUnsafeLink(directory: File) {
        if (Files.isSymbolicLink(directory.toPath())) {
            require(directory.delete()) { "Could not replace unsafe ${directory.name} directory link" }
        }
    }

    private fun extractWorkspaceArchive(
        archive: ParcelFileDescriptor,
        data: File,
        extra: File,
        importData: Boolean
    ) {
        var totalBytes = 0L
        var entries = 0
        ZipInputStream(ParcelFileDescriptor.AutoCloseInputStream(archive)).use { zip ->
            while (true) {
                val entry = zip.nextEntry ?: break
                entries++
                require(entries <= MAX_ARCHIVE_ENTRIES) { "Bot workspace archive has too many files" }
                val output = archiveEntryTarget(entry.name, data, extra, importData)
                totalBytes += copyArchiveEntry(zip, entry.isDirectory, output)
                require(totalBytes <= MAX_ARCHIVE_BYTES) { ARCHIVE_TOO_LARGE_MESSAGE }
                zip.closeEntry()
            }
        }
    }

    private fun archiveEntryTarget(entryName: String, data: File, extra: File, importData: Boolean): File? {
        val normalized = entryName.replace('\\', '/')
        require(!normalized.startsWith('/') && normalized.split('/').none { it == ".." }) {
            "Unsafe workspace archive path"
        }
        val isData = normalized.startsWith("data/")
        val isExtra = normalized.startsWith("extra/")
        require(isData || isExtra) { "Workspace archive contains an unexpected path" }
        if (isData && !importData) return null
        val base = if (isData) data else extra
        val relative = normalized.substringAfter('/')
        if (relative.isEmpty()) return null
        val output = File(base, relative).canonicalFile
        require(output.toPath().startsWith(base.canonicalFile.toPath())) {
            "Workspace archive path escapes its directory"
        }
        return output
    }

    private fun copyArchiveEntry(zip: ZipInputStream, directory: Boolean, output: File?): Long {
        if (output == null) return drainArchiveEntry(zip)
        if (directory) {
            output.mkdirs()
            return 0L
        }
        output.parentFile?.mkdirs()
        var totalBytes = 0L
        FileOutputStream(output).use { out ->
            val buffer = ByteArray(8 * 1024)
            while (true) {
                val count = zip.read(buffer)
                if (count < 0) break
                totalBytes += count
                require(totalBytes <= MAX_ARCHIVE_BYTES) { ARCHIVE_TOO_LARGE_MESSAGE }
                out.write(buffer, 0, count)
            }
        }
        return totalBytes
    }

    private fun drainArchiveEntry(zip: ZipInputStream): Long {
        var totalBytes = 0L
        while (zip.read() >= 0) {
            totalBytes++
            require(totalBytes <= MAX_ARCHIVE_BYTES) { ARCHIVE_TOO_LARGE_MESSAGE }
        }
        return totalBytes
    }

    private fun workspaceDir(botId: String): File {
        validateBotId(botId)
        val filesRoot = filesDir.canonicalFile
        val requestedRoot = File(filesRoot, "bots")
        if (Files.isSymbolicLink(requestedRoot.toPath())) {
            require(requestedRoot.delete()) { "Could not replace unsafe bot root link" }
        }
        requestedRoot.mkdirs()
        val botsRoot = requestedRoot.canonicalFile
        require(botsRoot.parentFile == filesRoot) { "Bot root escapes the runtime data directory" }
        val requested = File(botsRoot, botId)
        if (Files.isSymbolicLink(requested.toPath())) {
            require(requested.delete()) { "Could not replace unsafe bot workspace link" }
        }
        requested.mkdirs()
        val canonical = requested.canonicalFile
        require(canonical.parentFile == botsRoot) { "Bot workspace escapes the runtime data directory" }
        return canonical
    }

    private fun validateBotId(botId: String) {
        require(BOT_ID.matches(botId)) { "Invalid bot id" }
    }

    private class RuntimeLogSink(private val events: IBotRuntimeEvents) : PythonLogSink {
        private var started = false
        override fun log(level: String, text: String) {
            if (!started && text.startsWith("Python engine started")) {
                started = true
                runCatching { events.onStarted() }
            }
            runCatching { events.onLog(level, text.take(MAX_LOG_CHARS)) }
        }
    }

    private companion object {
        const val MAX_SCRIPT_BYTES = 512 * 1024
        const val MAX_ENV_BYTES = 128 * 1024
        const val MAX_BOT_NAME_CHARS = 512
        const val MAX_ERROR_CHARS = 16 * 1024
        const val MAX_LOG_CHARS = 16 * 1024
        const val MAX_ARCHIVE_BYTES = 32L * 1024 * 1024
        const val ARCHIVE_TOO_LARGE_MESSAGE = "Bot workspace archive exceeds 32 MiB"
        const val MAX_ARCHIVE_ENTRIES = 4_096
        const val RUNTIME_API_VERSION = 1
        const val STOP_SIGNAL_INTERVAL_MS = 100L
        const val THREAD_CONFIRM_MS = 7_000L
        const val THREAD_CONFIRM_POLL_MS = 100L
        val PYTHON_START_LOCK = Any()
        const val ACTION_DELETE_BOT = "com.infinity.dailygroupmessenger.botruntime.DELETE_BOT"
        const val EXTRA_BOT_ID = "bot_id"
        val BOT_ID = Regex("[A-Za-z0-9_-]{1,128}")
    }
}
