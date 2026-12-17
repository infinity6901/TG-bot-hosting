plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("com.chaquo.python")
}

val runtimeStoreFile = System.getenv("RELEASE_STORE_FILE")?.takeIf { it.isNotBlank() }
val runtimeHasReleaseSigning = runtimeStoreFile != null &&
    !System.getenv("RELEASE_STORE_PASSWORD").isNullOrBlank() &&
    !System.getenv("RELEASE_KEY_ALIAS").isNullOrBlank() &&
    !System.getenv("RELEASE_KEY_PASSWORD").isNullOrBlank()
val botPythonVersion = providers.gradleProperty("botPythonVersion").get()
val coroutinesAndroidVersion = providers.gradleProperty("coroutinesAndroidVersion").get()
val runtimeVersionName = rootProject.file("VERSION").takeIf { it.exists() }
    ?.readText()?.trim()?.ifBlank { null } ?: "0.0.0"
val runtimeVersionCode = runtimeVersionName.split('.')
    .map { part -> part.takeWhile { it.isDigit() }.toIntOrNull() ?: 0 }
    .let { p -> p.getOrElse(0) { 0 } * 10_000 + p.getOrElse(1) { 0 } * 100 + p.getOrElse(2) { 0 } }
    .coerceAtLeast(1)
if (!runtimeHasReleaseSigning) {
    logger.warn(
        "bot-runtime: no RELEASE_* signing variables set; release builds are signed with the DEBUG key " +
            "and can NOT be updated over, or paired with a host signed by, a real release key."
    )
}

android {
    namespace = "com.infinity.dailygroupmessenger.botruntime"
    compileSdk = 35

    defaultConfig {
        applicationId = "com.infinity.dailygroupmessenger.botruntime"
        minSdk = 26
        versionCode = runtimeVersionCode
        versionName = runtimeVersionName
        targetSdk = 35
        ndk { abiFilters += listOf("arm64-v8a", "x86_64") }
    }

    signingConfigs {
        if (runtimeHasReleaseSigning) {
            create("release") {
                storeFile = file(runtimeStoreFile!!)
                storePassword = System.getenv("RELEASE_STORE_PASSWORD")
                keyAlias = System.getenv("RELEASE_KEY_ALIAS")
                keyPassword = System.getenv("RELEASE_KEY_PASSWORD")
            }
        }
    }

    buildTypes {
        debug {
            if (runtimeHasReleaseSigning) signingConfig = signingConfigs.getByName("release")
        }
        release {
            isMinifyEnabled = true
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro"
            )
            signingConfig = if (runtimeHasReleaseSigning) {
                signingConfigs.getByName("release")
            } else {
                signingConfigs.getByName("debug")
            }
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }
}

chaquopy {
    defaultConfig {
        version = botPythonVersion
        System.getenv("CHAQUOPY_BUILD_PYTHON")?.takeIf { it.isNotBlank() }?.let { buildPython(it) }
        pyc { src = false }
    }
}

dependencies {
    implementation(project(":bot-runtime-api"))
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:$coroutinesAndroidVersion")
}
