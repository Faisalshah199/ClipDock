# ClipDock R8 / ProGuard Rules — Lean release build without breaking WebView bridge or native engines
-keepclassmembers class com.clipdock.studio.MainActivity$AndroidStudioBridge {
    @android.webkit.JavascriptInterface <methods>;
}
-keepattributes *Annotation*,Signature,InnerClasses,EnclosingMethod

# Keep youtubedl-android, ffmpeg, aria2c, and Jackson model mappers intact
-keep class com.yausername.** { *; }
-keep class com.fasterxml.jackson.** { *; }
-dontwarn com.fasterxml.jackson.**
-dontwarn org.apache.commons.io.**
