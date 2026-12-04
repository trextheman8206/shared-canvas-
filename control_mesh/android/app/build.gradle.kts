plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "dev.sharedcanvas.phone"
    compileSdk = 34
    defaultConfig {
        applicationId = "dev.sharedcanvas.phone"
        minSdk = 26
        targetSdk = 34
        versionCode = 8
        versionName = "8"
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }
    buildFeatures { buildConfig = true }
    // The part that lends this phone's power is a program, and Android only runs programs kept this way.
    packaging { jniLibs { useLegacyPackaging = true } }
}

dependencies {
    implementation("com.squareup.okhttp3:okhttp:4.12.0")
    implementation("com.google.android.gms:play-services-code-scanner:16.1.0")
}
