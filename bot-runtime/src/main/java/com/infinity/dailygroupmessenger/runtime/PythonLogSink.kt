package com.infinity.dailygroupmessenger.runtime

/** Callback used by the embedded Python host module to forward output through Binder. */
fun interface PythonLogSink {
    fun log(level: String, text: String)
}
