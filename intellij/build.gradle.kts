plugins {
    id("java")
    id("org.jetbrains.intellij.platform") version "2.20.1"
}

group = "dev.witness"
version = "0.2.0"

repositories {
    mavenCentral()
    intellijPlatform {
        defaultRepositories()
    }
}

dependencies {
    intellijPlatform {
        intellijIdea("2026.3.1")
    }
}

// IntelliJ 2026.3 plugins target Java 25. Any newer JDK can compile for it, so use whichever is installed
// (override with -PwitnessJdk=25 to build with exactly Java 25).
java {
    toolchain {
        languageVersion = JavaLanguageVersion.of((project.findProperty("witnessJdk") as String?)?.toInt() ?: 26)
    }
}

tasks.withType<JavaCompile>().configureEach {
    options.release.set(25)
    options.encoding = "UTF-8"
}

intellijPlatform {
    buildSearchableOptions = false
    pluginConfiguration {
        ideaVersion {
            sinceBuild = "263"
        }
    }
}

tasks.named<JavaExec>("runIde") {
    // Opens the demo project straight away; override with -PwitnessProject=/path/to/project
    val target = (project.findProperty("witnessProject") as String?)
        ?: layout.projectDirectory.dir("../demo/order-service-head").asFile.absolutePath
    // Open the first changed file of the demo so the Witness labels are visible straight away.
    val firstFile = File(target, "src/main/java/com/acme/orders/payment/PaymentService.java")
    args(listOfNotNull(target, firstFile.takeIf { it.isFile }?.absolutePath))
    jvmArgs("-Didea.trust.all.projects=true",
        "-Dwitness.cli=" + layout.projectDirectory.file("../tools/witness-review").asFile.absolutePath)
    // Keep the demo uncluttered: turn off IntelliJ's bundled "Air" agent panel in the sandbox only.
    doFirst {
        val config = (this as JavaExec).allJvmArgs.firstOrNull { it.startsWith("-Didea.config.path=") }?.substringAfter("=")
        if (config != null) {
            val disabled = File(config, "disabled_plugins.txt")
            disabled.parentFile.mkdirs()
            if (!disabled.isFile || "com.intellij.air" !in disabled.readText()) {
                disabled.appendText("com.intellij.air\n")
            }
        }
    }
}
