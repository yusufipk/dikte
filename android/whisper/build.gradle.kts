plugins {
    id("com.android.library")
    id("org.jetbrains.kotlin.android")
}

// whisper.cpp as a library of its own. The llama module vendors another copy
// of ggml; each module links its copy statically into its own .so and exports
// only its JNI functions, so the two never clash.
android {
    namespace = "io.github.yusufipk.dikte.whisper"
    compileSdk = 35
    buildToolsVersion = "35.0.1"
    // r28 aligns native libraries for 16 KB pages, which Android 15 phones can use.
    ndkVersion = "28.2.13676358"

    defaultConfig {
        minSdk = 26
        // Phones only: an x86_64 build for emulators would double the native
        // build time for something no user runs.
        ndk { abiFilters += "arm64-v8a" }
        externalNativeBuild {
            cmake {
                // Optimised in debug builds too: an unoptimised ggml takes
                // minutes for what should take seconds.
                arguments += "-DCMAKE_BUILD_TYPE=Release"
            }
        }
    }
    externalNativeBuild {
        cmake {
            path = file("src/main/cpp/CMakeLists.txt")
            version = "3.31.6"
        }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}

kotlin {
    compilerOptions {
        jvmTarget.set(org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17)
    }
}
