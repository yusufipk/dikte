plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("org.jetbrains.kotlin.plugin.compose")
    // JVM screenshots of the UI: ./gradlew recordRoborazziDebug
    id("io.github.takahirom.roborazzi") version "1.32.2"
}

android {
    namespace = "io.github.yusufipk.dikte"
    compileSdk = 35
    buildToolsVersion = "35.0.1"
    // The native modules' NDK, which the app needs too: packaging strips their
    // debug symbols with it, and without it they go in at ten times the size.
    ndkVersion = "28.2.13676358"

    defaultConfig {
        applicationId = "io.github.yusufipk.dikte"
        minSdk = 26
        targetSdk = 35
        // CI passes the desktop release's version, and a number that only
        // goes up, so a newer download installs over an older one.
        versionCode = System.getenv("DIKTE_VERSION_CODE")?.toIntOrNull() ?: 1
        versionName = System.getenv("DIKTE_VERSION_NAME") ?: "0.1.0"
    }

    // The release key lives outside the tree; CI writes it from a secret. A
    // build without it still assembles, but the APK it makes is unsigned.
    val keystore = System.getenv("DIKTE_KEYSTORE")?.let { file(it) }?.takeIf { it.exists() }
    signingConfigs {
        if (keystore != null) {
            create("release") {
                storeFile = keystore
                storePassword = System.getenv("DIKTE_KEYSTORE_PASSWORD")
                keyAlias = System.getenv("DIKTE_KEY_ALIAS")
                keyPassword = System.getenv("DIKTE_KEY_PASSWORD")
            }
        }
    }

    buildTypes {
        release {
            if (keystore != null) signingConfig = signingConfigs.getByName("release")
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
        }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    buildFeatures {
        compose = true
    }
    testOptions {
        unitTests {
            isIncludeAndroidResources = true
            all { it.maxHeapSize = "1g" }
        }
    }
}

dependencies {
    val composeBom = platform("androidx.compose:compose-bom:2024.12.01")
    implementation(composeBom)
    implementation("androidx.compose.material3:material3")
    implementation("androidx.compose.material:material-icons-extended")
    implementation("androidx.compose.ui:ui")
    implementation("androidx.activity:activity-compose:1.9.3")
    implementation("androidx.core:core-ktx:1.15.0")
    implementation("androidx.lifecycle:lifecycle-runtime-ktx:2.8.7")
    implementation("androidx.lifecycle:lifecycle-runtime-compose:2.8.7")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.9.0")
    implementation("com.google.android.gms:play-services-code-scanner:16.1.0")
    implementation(project(":whisper"))
    implementation(project(":llama"))
    // Gemini Nano through Android's AICore. Beta 5 needs Kotlin 2.3 too but adds
    // nothing used here; beta 4 is the first with system instructions that
    // works on Gemini Nano 4 phones.
    implementation("com.google.mlkit:genai-prompt:1.0.0-beta4")
    testImplementation("junit:junit:4.13.2")
    testImplementation("org.json:json:20240303")
    testImplementation("org.robolectric:robolectric:4.14.1")
    testImplementation("io.github.takahirom.roborazzi:roborazzi:1.32.2")
    testImplementation("io.github.takahirom.roborazzi:roborazzi-compose:1.32.2")
    testImplementation("androidx.compose.ui:ui-test-junit4")
    testImplementation("androidx.test.ext:junit:1.2.1")
    // The test activity that createComposeRule() starts.
    debugImplementation("androidx.compose.ui:ui-test-manifest")
}

kotlin {
    compilerOptions {
        jvmTarget.set(org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17)
    }
}
