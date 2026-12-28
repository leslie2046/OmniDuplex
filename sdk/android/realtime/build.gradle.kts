plugins {
    id("com.android.library")
}

android {
    namespace = "cc.omniduplex.realtime"
    compileSdk = 35
    buildToolsVersion = "35.0.0"

    defaultConfig {
        minSdk = 21
    }

    // Compile the real non-UI Java integration example without putting it in the release AAR.
    sourceSets.getByName("test").java.srcDir("../examples")

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_1_8
        targetCompatibility = JavaVersion.VERSION_1_8
    }
}

dependencies {
    // OkHttp may be used by SDK consumers via the public transport constructor.
    api("com.squareup.okhttp3:okhttp:4.12.0")
    testImplementation("junit:junit:4.13.2")
    // The Android stub org.json throws on JVM; test against the real implementation.
    testImplementation("org.json:json:20240303")
    testImplementation("com.squareup.okhttp3:mockwebserver:4.12.0")
}
