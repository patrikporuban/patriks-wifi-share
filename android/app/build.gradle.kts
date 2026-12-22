plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.plugin.compose")
}

// Verziu dáva vydanie: -PappVersion=1.2.3
val appVersion = (findProperty("appVersion") as String?) ?: "1.0.0"
val parts = Regex("(\\d{1,4})\\.(\\d{1,2})\\.(\\d{1,2})").matchEntire(appVersion)?.groupValues?.drop(1)?.map { it.toInt() }
    ?: throw GradleException("appVersion musí byť v tvare 1.2.3, druhé a tretie číslo najviac 99")

// Vydania podpisuje vlastný kľúč, cestu a heslo dostane zostavenie cez premenné prostredia.
// Bez neho sa použije skúšobný kľúč, takú appku však vydaná verzia neaktualizuje.
val keystore: String? = System.getenv("WFS_KEYSTORE")

android {
    namespace = "app.wifishare"
    compileSdk = 37
    defaultConfig {
        applicationId = "app.wifishare"
        minSdk = 29
        targetSdk = 37
        versionCode = parts[0] * 10000 + parts[1] * 100 + parts[2]
        versionName = appVersion
    }
    signingConfigs {
        if (keystore != null) create("vydanie") {
            storeFile = file(keystore)
            storePassword = System.getenv("WFS_KEY_PASSWORD")
            keyAlias = "wifishare"
            keyPassword = System.getenv("WFS_KEY_PASSWORD")
        }
    }
    buildTypes {
        release {
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"))
            signingConfig = signingConfigs[if (keystore != null) "vydanie" else "debug"]
        }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    buildFeatures { compose = true }
}

// 3D scéna je spoločná s Windows, berie sa priamo odtiaľ.
abstract class CopyScene : DefaultTask() {
    @get:InputFile abstract val from: RegularFileProperty
    @get:OutputDirectory abstract val into: DirectoryProperty
    @TaskAction fun copy() { from.get().asFile.copyTo(into.file("space.js").get().asFile, true) }
}
androidComponents.onVariants { v ->
    val task = tasks.register<CopyScene>("copyScene" + v.name.replaceFirstChar { it.uppercase() }) { from.set(rootProject.file("../wifishare/ui/space.js")) }
    v.sources.assets?.addGeneratedSourceDirectory(task) { it.into }
}

dependencies {
    implementation(project(":engine"))
    implementation(platform("androidx.compose:compose-bom:2026.09.00"))
    implementation("androidx.compose.foundation:foundation")
    implementation("androidx.activity:activity-compose:1.13.1")
}
