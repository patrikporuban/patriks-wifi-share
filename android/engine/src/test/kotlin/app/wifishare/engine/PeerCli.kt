package app.wifishare.engine

import java.io.File
import java.net.InetAddress
import java.security.KeyFactory
import java.security.KeyPairGenerator
import java.security.spec.ECGenParameterSpec
import java.security.spec.PKCS8EncodedKeySpec

fun newIdentity(): Identity {
    val k = KeyPairGenerator.getInstance("EC").apply { initialize(ECGenParameterSpec("secp256r1")) }.generateKeyPair()
    return Identity(k.private, Crypto.selfSigned(k.private, k.public))
}

class MemoryStore(var list: List<Paired> = emptyList()) : Store {
    override fun load() = list
    override fun save(list: List<Paired>) { this.list = list }
}

class FolderStore(private val home: File) : Store {
    private val f = File(home, "paired.txt")
    override fun load() = if (!f.exists()) emptyList() else f.readLines().map { l -> l.split('\t').let { Paired(it[0], it[1], it[2], it[3], it[4].toLong(), it[5].ifEmpty { null }, it[6].toInt()) } }
    override fun save(list: List<Paired>) = f.writeText(list.joinToString("\n") { "${it.fp}\t${it.cert}\t${it.name}\t${it.kind}\t${it.pairedAt}\t${it.addr ?: ""}\t${it.port}" })
    fun identity(): Identity {
        val k = File(home, "key.der")
        val c = File(home, "cert.der")
        if (!k.exists()) { home.mkdirs(); val i = newIdentity(); k.writeBytes(i.key.encoded); c.writeBytes(i.cert.encoded) }
        return Identity(KeyFactory.getInstance("EC").generatePrivate(PKCS8EncodedKeySpec(k.readBytes())), Crypto.parseCert(c.readBytes())!!)
    }
}

/**
 * Skúšobný protivník na PC. Párovanie potvrdzuje sám, preto patrí len do testov.
 * serve <home> <ip> <port> <sekundy> <režim=priečinok…> | pair <home> <ip> <port> | list <home> <path>
 * note <home> <text> | thumb <home> <path> <súbor> [max] | find <home> <path> <text> | qr <home> <text kódu> [vlastná ip]
 * backup <home> <zdieľanie> <telefón> <mesiac> <súbor…>
 * rpc <home> <meno> | get <home> <dest> <path…> | put <home> <dir> <file…>
 */
fun main(a: Array<String>) {
    if (a[0] == "rpc") return rpc(File(a[1]), a[2])
    val home = File(a[1])
    val store = FolderStore(home)
    lateinit var node: Node
    val own = InetAddress.getByName(if (a[0] == "qr") a.getOrElse(3) { "127.0.0.1" } else "127.0.0.1")
    node = Node(store.identity(), store, "Kotlin", "android", thumbs = ::pictureOf, lan = { own to 24 }) { e ->
        when (e) {
            is Event.PairRequest -> { println("code ${node.pairView()?.code}"); node.answer(true, node.pairView()?.code ?: "") }
            is Event.PairedWith -> println("paired ${e.name}")
            is Event.Activity -> println("${e.kind} ${e.file ?: ""}")
            is Event.Note -> println("note ${e.name}: ${e.text}")
            is Event.LookChanged -> println("look ${e.look}")
            else -> {}
        }
    }
    when (a[0]) {
        "serve" -> {
            node.start(InetAddress.getByName(a[2]), 24, a[3].toInt(), a.drop(5).map { val (m, p) = it.split("=", limit = 2); Share(p, File(p).name, Mode.of(m)!!, FileFs(File(p))) })
            println("serving ${node.fp} ${node.port}")
            Thread.sleep(a[4].toLong() * 1000)
        }
        "pair", "qr" -> {
            if (a[0] == "qr") node.pairQr(a[2]) else node.pair(a[2], a[3].toInt())
            val end = System.currentTimeMillis() + 20_000
            var said = false
            while (System.currentTimeMillis() < end) {
                Thread.sleep(50)
                val v = node.pairView() ?: break
                if (v.stage == PairStage.COMPARE && !said) { said = true; println("code ${v.code}"); node.answer(true, node.pairView()?.code ?: "") }
                if (v.stage == PairStage.FAILED) { println("failed ${v.error}"); break }
            }
        }
        "list" -> node.list(node.paired()[0].fp, a.getOrElse(2) { "" }).forEach { println("${it.name}\t${it.dir}\t${it.size}\t${it.mtime}\t${it.mode}") }
        "note" -> node.note(node.paired()[0].fp, a[2])
        "thumb" -> File(a[3]).writeBytes(node.thumb(node.paired()[0].fp, a[2], a.getOrElse(4) { "256" }.toInt()))
        "find" -> node.find(node.paired()[0].fp, a[2], a[3]).let { r -> r.items.forEach { println("${it.name}\t${it.dir}\t${it.size}\t${it.mtime}\t${it.mode}") }; println("cut ${r.cut}") }
        "backup" -> {
            val items = a.drop(5).map { File(it) }.map { f -> BackupItem(0, f.name, f.length(), f.lastModified() / 1000, listOf(a[4])) { FileFs(f.parentFile).open(listOf(f.name)) } }
            try {
                node.backup(node.paired()[0].fp, a[2], a[3]).use { it.send(items, object : Backup.Watch {
                    override fun saved(i: BackupItem, sent: Boolean) = println("${if (sent) "sent" else "there"} ${i.name}")
                    override fun failed(i: BackupItem, code: String) = println("failed ${i.name} $code")
                }) }
                println("ok")
            } catch (e: FastError) { println("error ${e.code}") }
        }
        else -> {
            val fp = node.paired()[0].fp
            val t0 = System.nanoTime()
            val id = if (a[0] == "get") node.download(fp, a.drop(3), FileFs(File(a[2]).apply { mkdirs() }))
            else node.upload(fp, a[2]) { a.drop(3).flatMap { val f = File(it).absoluteFile; FsSource.tree(FileFs(f.parentFile), listOf(f.name)) } }
            while (true) {
                Thread.sleep(50)
                val v = node.transfers().first { it.id == id }
                if (v.state == TState.RUNNING) continue
                val s = (System.nanoTime() - t0) / 1e9
                println("${v.state} ${v.filesDone}/${v.files} ${v.bytesDone}/${v.bytes} skipped=${v.skipped} ${v.errors} ${"%.2f".format(s)} s ${"%.1f".format(v.bytes / s / 1e6)} MB/s")
                break
            }
        }
    }
    node.close()
}
