# Shared Canvas for Android

Lets the AI open apps, tap and type on this phone for its owner. The phone asks first, in a notification, and a yes lasts 10 minutes.

Build: `gradle assembleDebug` with `JAVA_HOME` (JDK 17) and `ANDROID_HOME` set. The result is `app/build/outputs/apk/debug/app-debug.apk`. Copy it to `control_mesh/device/SharedCanvas.apk`, and the server offers it at `/device/android.apk`.
