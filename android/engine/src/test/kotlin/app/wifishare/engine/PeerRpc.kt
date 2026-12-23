package app.wifishare.engine

import java.io.File
import java.net.InetAddress
import java.util.Base64
import java.util.concurrent.CopyOnWriteArrayList

/** Rovnaké rozhranie ako fast.FastNode, riadky JSON [metóda, argumenty], aby tests/conformance.py skúšal aj tento engine. */
fun rpc(home: File, name: String) {
    val store = FolderStore(home)
    val events = CopyOnWriteArrayList<List<Any?>>()
    lateinit var node: Node
    node = Node(store.identity(), store, name, "android", thumbs = ::pictureOf, lan = { InetAddress.getByName("127.0.0.1") to 8 }) { e ->
        events.add(when (e) {
            is Event.LookChanged -> listOf("look", e.look.json())
            is Event.PairRequest -> listOf("pair_request", e.name)
            is Event.PairingChanged -> listOf("pairing", null)
            is Event.PairedWith -> listOf("paired", e.name)
            is Event.Unpaired -> listOf("unpaired", e.name)
            is Event.Activity -> listOf("activity", mapOf("kind" to e.kind, "text" to "${e.who} ${e.file ?: ""}"))
            is Event.Note -> listOf("note", mapOf("fp" to e.fp, "name" to e.name, "text" to e.text))
            is Event.TransferDone -> listOf("transfer_done", e.view.id)
        })
    }
    fun texts(l: Any?) = (l as List<*>).map { it as String }

    @Suppress("UNCHECKED_CAST")
    fun shares(l: Any?) = (l as List<Obj>).filter { it.bool("enabled") == true }
        .map { Share(it.text("path")!!, it.text("name")!!, Mode.of(it.text("mode"))!!, FileFs(File(it.text("path")!!))) }

    fun row(i: Item) = mapOf("name" to i.name, "dir" to i.dir, "size" to i.size, "mtime" to i.mtime, "mode" to i.mode?.id)
    /** Tvar, v akom výsledky vracia fast.FastNode. */
    fun hit(i: Item) = row(i).filter { (k, v) -> v != null && !(i.dir && (k == "size" || k == "mtime" && v == 0L)) }
    fun way(up: Boolean) = if (up) "up" else "down"

    fun get(k: Any?): Any? = when (k) {
        "look" -> node.look.json()
        "fp" -> node.fp
        "port" -> node.port
        "name" -> node.name
        "share_look" -> node.shareLook
        "running" -> node.port != null
        else -> null
    }

    @Suppress("UNCHECKED_CAST")
    fun call(fn: String, a: List<Any?>): Any? {
        fun s(i: Int) = a[i] as String
        when (fn) {
            "start" -> {
                node.start(InetAddress.getByName(s(0)), 8, (a[2] as Long).toInt(), shares(a[3]))
                return listOf(node.fp, node.port, node.port != null, null)
            }
            "@mem" -> return Runtime.getRuntime().let { (it.totalMemory() - it.freeMemory()) shr 20 }
            "@threads" -> return Thread.activeCount()
            "@events" -> return events.toList()
            "@get" -> return get(a[0])
            "nearby" -> return emptyList<Any>()
            "paired" -> return node.paired().map { mapOf("fp" to it.fp, "name" to it.name, "kind" to it.kind, "online" to node.recent(it.fp), "addr" to it.addr, "paired_at" to it.pairedAt, "can" to node.can(it.fp).toList()) }
            "clients" -> return node.clients().map {
                mapOf("fp" to it.fp, "name" to it.name, "kind" to it.kind, "file" to it.file, "share" to it.share,
                    "direction" to (if (it.file == null) null else way(it.up)), "percent" to it.percent, "active" to it.active)
            }
            "pairing" -> return node.pairView()?.let {
                mapOf("name" to it.name, "kind" to it.kind, "incoming" to it.incoming, "state" to it.stage.name.lowercase(), "code" to it.code, "error" to it.error)
            }
            "list" -> return node.list(s(0), s(1)).map(::row)
            "find" -> return node.find(s(0), s(1), s(2)).let { mapOf("items" to it.items.map(::hit), "cut" to it.cut) }
            "thumb" -> return Base64.getEncoder().encodeToString(node.thumb(s(0), s(1), (a.getOrNull(2) as Long? ?: 256).toInt()))
            "note" -> node.note(s(0), s(1))
            "pairQr" -> node.pairQr(s(0))
            "download" -> return node.download(s(0), texts(a[1]), FileFs(File(s(2)).apply { mkdirs() }))
            "upload" -> return node.upload(s(0), s(2)) { texts(a[1]).flatMap { val f = File(it); FsSource.tree(FileFs(f.parentFile), listOf(f.name)) } }
            "transfers" -> return node.transfers().map {
                mapOf("id" to it.id, "fp" to it.fp, "direction" to way(it.up), "state" to it.state.name.lowercase(), "name" to it.name,
                    "files" to it.files, "files_done" to it.filesDone, "bytes" to it.bytes, "bytes_done" to it.bytesDone, "rate" to it.rate,
                    "skipped" to it.skipped, "errors" to it.errors.map { e -> e.toList() })
            }
            "set_shares" -> node.setShares(shares(a[0]))
            "stop" -> node.stop()
            "set_name" -> node.name = s(0)
            "@set" -> if (a[0] == "share_look") node.shareLook = a[1] as Boolean
            "set_look" -> node.changeLook(Look.parse((a[0] as Obj) + ("at" to 0L), node.look, 0)!!)
            "pair" -> node.pair(s(0), (a.getOrNull(1) as Long? ?: 2122).toInt())
            "answer" -> node.answer(a[0] as Boolean, node.pairView()?.code ?: "")
            "dismiss" -> node.dismiss()
            "unpair" -> node.unpair(s(0))
            "mkdir" -> node.mkdir(s(0), s(1))
            "delete" -> node.delete(s(0), s(1))
            "rename" -> node.rename(s(0), s(1), s(2))
            "cancel" -> node.cancel(s(0))
            "retry" -> node.retry(s(0))
            "clear" -> node.clear(s(0))
            else -> throw IllegalArgumentException(fn)
        }
        return null
    }

    val out = System.out.bufferedWriter(Charsets.UTF_8)
    for (line in System.`in`.bufferedReader(Charsets.UTF_8).lineSequence()) {
        val (fn, args) = Json.parse(line) as List<*>
        val ans = try { mapOf("r" to call(fn as String, args as List<Any?>)) } catch (e: Exception) {
            e.printStackTrace()
            mapOf("e" to ((e as? FastError)?.code ?: e.toString()), "t" to e.javaClass.simpleName)
        }
        out.write(Json.write(ans) + "\n")
        out.flush()
        if (fn == "stop") break
    }
    node.close()
}
