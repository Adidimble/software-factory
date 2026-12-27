```json
{
  "name": "android",
  "summary": "Native Android app in Java, framework widgets only. Pure logic in a plain-Java module.",
  "triggers": ["android", "phone", "mobile", "apk", "sms", "notification"],
  "test_cmd": "python '{minifactory}/toolchains/android_verify.py'",
  "acceptance_dir": "core/src/test/java/acceptance",
  "acceptance_file": "core/src/test/java/acceptance/CoreAcceptanceTest.java and app/src/test/java/acceptance/AppAcceptanceTest.java",
  "source_dir": "core/src/main/java",
  "detect_files": ["app/src/main/AndroidManifest.xml"],
  "gitignore": [".gradle/", "build/", "local.properties", "*.apk", ".idea/", "*.iml"]
}
```

## Shape

Two modules. **core** is plain Java with no `android.*` import: every rule,
parser and calculation lives there, because it can be tested exhaustively.
**app** is the thin Android shell: screens, storage, receivers.

```
settings.gradle            includes ':core', ':app'
build.gradle               plugin versions only
gradle.properties
core/build.gradle
core/src/main/java/<pkg>/core/*.java
core/src/test/java/acceptance/CoreAcceptanceTest.java   (JUnit 4)
app/build.gradle
app/src/main/AndroidManifest.xml      no package= attribute
app/src/main/java/<pkg>/*.java
app/src/main/res/{layout,values,drawable}/...
app/src/test/java/acceptance/AppAcceptanceTest.java     (JUnit 4 + Robolectric)
.github/workflows/android.yml
.gitignore
README.md                  what it does, how to install the APK on a phone
```

`<pkg>` is `dev.minifactory.<projectname>`, all lowercase.

## Exact file contents - copy these

`settings.gradle`
```groovy
pluginManagement { repositories { google(); mavenCentral(); gradlePluginPortal() } }
dependencyResolutionManagement { repositories { google(); mavenCentral() } }
rootProject.name = '<projectname>'
include ':core', ':app'
```
`build.gradle`
```groovy
plugins { id 'com.android.application' version '8.13.2' apply false }
```
`gradle.properties`
```
org.gradle.jvmargs=-Xmx2g -Dfile.encoding=UTF-8
android.useAndroidX=true
```
`core/build.gradle`
```groovy
plugins { id 'java-library' }
java { sourceCompatibility = JavaVersion.VERSION_17; targetCompatibility = JavaVersion.VERSION_17 }
tasks.withType(JavaCompile).configureEach { options.encoding = 'UTF-8' }
dependencies { testImplementation 'junit:junit:4.13.2' }
```
`app/build.gradle`
```groovy
plugins { id 'com.android.application' }
android {
    namespace '<pkg>'
    compileSdk 35
    defaultConfig { applicationId '<pkg>'; minSdk 26; targetSdk 35; versionCode 1; versionName '1.0' }
    compileOptions { sourceCompatibility JavaVersion.VERSION_17; targetCompatibility JavaVersion.VERSION_17 }
    testOptions { unitTests { includeAndroidResources = true } }
}
dependencies {
    implementation project(':core')
    testImplementation 'junit:junit:4.13.2'
    testImplementation 'org.robolectric:robolectric:4.16.1'
}
```
`.github/workflows/android.yml`
```yaml
name: android
on:
  push: { branches: [main] }
  pull_request:
permissions: { contents: read }
jobs:
  build:
    runs-on: ubuntu-latest
    timeout-minutes: 25
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-java@v4
        with: { distribution: temurin, java-version: '17' }
      - uses: gradle/actions/setup-gradle@v4
        with: { gradle-version: '8.14.3' }
      - run: gradle --no-daemon :core:test :app:testDebugUnitTest :app:assembleDebug
      - uses: actions/upload-artifact@v4
        with: { name: app-debug-apk, path: app/build/outputs/apk/debug/app-debug.apk }
```

## Hard constraints

- **No AndroidX, no Material library, no Kotlin.** Only `android.*` framework
  classes (`Activity`, `ListView`, `SQLiteOpenHelper`, `AlertDialog`). Any other
  import does not compile. This is what keeps the app small.
- Theme: a style whose parent is `android:style/Theme.DeviceDefault.DayNight`
  (API 29+; use `Theme.DeviceDefault.Light` in `values/` and the DayNight one in
  `values-v29/`). targetSdk 35 draws edge to edge, so the root view needs
  `android:fitsSystemWindows="true"` or its header sits under the status bar.
- Runtime permissions are requested with `Activity.requestPermissions`, and the
  app must stay fully usable when they are refused.
- A manifest receiver for `android.provider.Telephony.SMS_RECEIVED` is exported
  and must require `android.permission.BROADCAST_SMS`, so that no other app can
  forge a message.
- An app must declare `<uses-feature android:name="android.hardware.telephony"
  android:required="false"/>` if it requests SMS permissions.
- Resource references must exist: the launcher icon is a vector or shape
  drawable you create in `res/drawable`, never `@mipmap/...`.
- The launcher Activity has an explicit `android:exported="true"`.

## How tests import the code

Core: `import <pkg>.core.*;`, plain JUnit 4 in package `acceptance`.

App: JUnit 4 with Robolectric, which runs real Activities in the JVM:

```java
package acceptance;
@RunWith(RobolectricTestRunner.class)
public class AppAcceptanceTest {
    @Test public void AC_1_adding_an_expense_lists_it() {
        MainActivity a = Robolectric.buildActivity(MainActivity.class).setup().get();
        ((EditText) a.findViewById(R.id.amount_input)).setText("250");
        a.findViewById(R.id.save_button).performClick();
        ShadowLooper.idleMainLooper();
        assertEquals(1, ((ListView) a.findViewById(R.id.expense_list)).getAdapter().getCount());
    }
}
```

Write both files. Test the logic in core in depth. In the app, test the few
user journeys that matter, only through Activities, view ids and storage methods
named in the public surface. Each Robolectric test starts with an empty database.
Do not use Mockito, Espresso or androidx.test - they are not available.

## Public surface

For the app module, the public surface must name every class, constructor,
method **and view id** that a test touches, for example
`app: MainActivity (launcher)`, `app: R.id.amount_input (EditText)`. Give full
Java signatures with types and packages for core.

## Stubs

Java stubs throw `UnsupportedOperationException`. The scaffold must **compile**:
every class, method, layout and view id in the public surface has to exist.
`MainActivity.onCreate` may call `setContentView` and nothing more.
`run_tests` prints `COMPILE ERROR` when something does not build. A suite that
does not compile has not failed, it has not run - fix that before reporting.

## Conventions

- Money is `long` minor units (paise, cents). Never `double`.
- Time is epoch milliseconds plus an explicit `java.time.ZoneId`.
- SQLite with `?` arguments, always.
- User-visible text lives in `strings.xml`.
