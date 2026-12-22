plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.plugin.compose")
}

// Verziu dáva vydanie: -PappVersion=1.2.3
val appVersion = (findProperty("appVersion") as String?) ?: "1.0.0"
val parts = Regex("(\\d{1,4})\\.(\\d{1,2})\\.(\\d{1,2})").matchEntire(appVersion)?.groupValues?.drop(1)?.map { it.toInt() }
    ?: throw GradleException("appVersion musí byť v tvare 1.2.3, druhé a tretie číslo najviac 99")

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
    buildTypes {
        release {
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"))
            signingConfig = signingConfigs["debug"]          // na skúšanie; na zverejnenie treba vlastný kľúč
        }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    buildFeatures { compose = true }
}

dependencies {
    implementation(project(":engine"))
    implementation(platform("androidx.compose:compose-bom:2026.09.00"))
    implementation("androidx.compose.foundation:foundation")
    implementation("androidx.activity:activity-compose:1.13.1")
}
