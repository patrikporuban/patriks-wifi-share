plugins { id("org.jetbrains.kotlin.jvm") }

java {
    sourceCompatibility = JavaVersion.VERSION_17
    targetCompatibility = JavaVersion.VERSION_17
}
kotlin { compilerOptions { jvmTarget = org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17 } }

dependencies { testImplementation("junit:junit:4.13.2") }

tasks.test {
    useJUnit()
    maxHeapSize = "384m"
    systemProperty("vectors", rootDir.parentFile.resolve("tests/vectors.json").path)
}

// Samostatné spustenie enginu na PC proti iným implementáciám: gradlew :engine:peerJar
tasks.register<Jar>("peerJar") {
    archiveClassifier = "peer"
    from(sourceSets.test.get().output, sourceSets.main.get().output)
    from({ configurations.runtimeClasspath.get().map { if (it.isDirectory) it else zipTree(it) } })
    exclude("META-INF/versions/**", "META-INF/*.kotlin_module")
    manifest { attributes("Main-Class" to "app.wifishare.engine.PeerCliKt") }
}
