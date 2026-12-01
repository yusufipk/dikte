# Dikte for Android

A floating bubble that stays over every app. Tap it, talk, tap again: what you said is written out, cleaned up with the same prompt as the desktop app, and copied to the clipboard. Hold the bubble to cancel a recording, or to hide it when idle; the notification or the Quick Settings tile brings it back.

It uses OpenRouter, OpenAI, Groq or your own OpenAI-compatible server with your own key, or runs on the phone itself with a downloaded whisper.cpp model and, for the cleanup, Gemini Nano or a downloaded Qwen model. Settings > Models > Show QR code on the desktop (or `dikte phone`) shows your settings as a QR code for the app's Scan QR button.

## Build

Needs JDK 17 and the Android SDK (platform 35, build tools 35.0.1, NDK 28.2.13676358, CMake 3.31.6).

```sh
cd android
./gradlew assembleDebug
adb install app/build/outputs/apk/debug/app-debug.apk
```

The cleanup prompts in `app/src/main/assets/prompts` are copies of `dikte/config.py`; after changing one there, run `python3 android/sync-prompts.py` from the repository root. `tests/test_android_prompts.py` fails until you do.
