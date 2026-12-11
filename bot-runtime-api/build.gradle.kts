plugins {
    id("com.android.library")
}

android {
    namespace = "com.infinity.dailygroupmessenger.runtimeapi"
    compileSdk = 35

    defaultConfig { minSdk = 26 }

    buildFeatures { aidl = true }
}
