package app.wifishare

import android.content.Context
import android.net.ConnectivityManager
import android.net.LinkProperties
import android.net.Network
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import android.net.nsd.NsdManager
import android.net.nsd.NsdServiceInfo
import android.net.wifi.WifiInfo
import android.net.wifi.WifiManager
import android.os.Build
import app.wifishare.engine.Label
import app.wifishare.engine.Nearby
import app.wifishare.engine.Paths
import java.net.Inet4Address
import java.util.concurrent.Executor

/** Pripojená Wi-Fi. [name] pozná appka len s povolením na polohu. */
data class Wifi(val network: Network, val ip: Inet4Address, val prefix: Int, val name: String?)

/** Sleduje Wi-Fi siete. Mobilné dáta ani VPN sem nikdy neprídu. */
class WifiWatch(ctx: Context, private val changed: (List<Wifi>) -> Unit) {
    private val cm = ctx.getSystemService(ConnectivityManager::class.java)
    private val wm = ctx.applicationContext.getSystemService(WifiManager::class.java)
    private val links = LinkedHashMap<Network, LinkProperties>()
    private val names = HashMap<Network, String?>()
    private var callback: ConnectivityManager.NetworkCallback? = null

    @Synchronized fun start(withNames: Boolean) {
        stop()
        val cb = if (withNames && Build.VERSION.SDK_INT >= 31) object : Watch(FLAG_INCLUDE_LOCATION_INFO, true) {} else object : Watch(withNames) {}
        callback = cb
        cm.registerNetworkCallback(NetworkRequest.Builder().addTransportType(NetworkCapabilities.TRANSPORT_WIFI).build(), cb)
    }

    @Synchronized fun stop() {
        callback?.let { try { cm.unregisterNetworkCallback(it) } catch (_: IllegalArgumentException) {} }
        callback = null
        links.clear(); names.clear()
    }

    private open inner class Watch : ConnectivityManager.NetworkCallback {
        private val withNames: Boolean
        constructor(names: Boolean) : super() { withNames = names }
        @androidx.annotation.RequiresApi(31)
        constructor(flags: Int, names: Boolean) : super(flags) { withNames = names }

        private fun update(f: () -> Unit) {
            val now = synchronized(this@WifiWatch) {
                if (callback !== this) return
                f()
                links.mapNotNull { (n, l) ->
                    val a = l.linkAddresses.firstOrNull { it.address is Inet4Address && !it.address.isLinkLocalAddress } ?: return@mapNotNull null
                    Wifi(n, a.address as Inet4Address, a.prefixLength, names[n])
                }
            }
            changed(now)
        }

        override fun onLinkPropertiesChanged(network: Network, link: LinkProperties) = update { links[network] = link }
        override fun onLost(network: Network) = update { links.remove(network); names.remove(network) }
        override fun onCapabilitiesChanged(network: Network, caps: NetworkCapabilities) {
            if (!withNames) return
            @Suppress("DEPRECATION")
            val raw = if (Build.VERSION.SDK_INT >= 31) (caps.transportInfo as? WifiInfo)?.ssid else wm.connectionInfo?.ssid
            val name = raw?.takeIf { it != WifiManager.UNKNOWN_SSID }?.removeSurrounding("\"")?.ifEmpty { null }
            update { if (name != null) names[network] = name }
        }
    }
}

/** Ohlásenie a hľadanie v sieti, výhradne cez systémový NsdManager (mDNS). */
class Discovery(ctx: Context, private val worker: Executor, private val found: (List<Nearby>) -> Unit) {
    private val nsd = ctx.getSystemService(NsdManager::class.java)
    private var registered: NsdManager.RegistrationListener? = null
    private var browsing: Browser? = null

    fun publish(net: Wifi, name: String, id: String, port: Int) {
        withdraw()
        val info = NsdServiceInfo().apply {
            serviceName = Label.of(name)
            serviceType = TYPE
            this.port = port
            setAttribute("v", "1")
            setAttribute("id", id)
            setAttribute("kind", "android")
            Label.hint(serviceName)?.let { setAttribute("n", it) }
            if (Build.VERSION.SDK_INT >= 33) network = net.network
        }
        val l = object : NsdManager.RegistrationListener {
            override fun onRegistrationFailed(i: NsdServiceInfo?, e: Int) {}
            override fun onUnregistrationFailed(i: NsdServiceInfo?, e: Int) {}
            override fun onServiceRegistered(i: NsdServiceInfo?) {}
            override fun onServiceUnregistered(i: NsdServiceInfo?) {}
        }
        try { nsd.registerService(info, NsdManager.PROTOCOL_DNS_SD, l); registered = l } catch (_: RuntimeException) {}
    }

    fun withdraw() { registered?.let { try { nsd.unregisterService(it) } catch (_: RuntimeException) {} }; registered = null }

    fun browse(net: Wifi) {
        if (browsing?.net == net) return
        quiet()
        browsing = Browser(net).also { it.start() }
    }

    fun quiet() { browsing?.stop(); browsing = null; found(emptyList()) }

    private inner class Browser(val net: Wifi) : NsdManager.DiscoveryListener {
        private val known = LinkedHashMap<String, Nearby>()
        private val callbacks = HashMap<String, Any>()
        private val waiting = ArrayDeque<NsdServiceInfo>()
        private var resolving = false
        private var live = true

        fun start() = try {
            if (Build.VERSION.SDK_INT >= 33) nsd.discoverServices(TYPE, NsdManager.PROTOCOL_DNS_SD, net.network, worker, this)
            else nsd.discoverServices(TYPE, NsdManager.PROTOCOL_DNS_SD, this)
        } catch (_: RuntimeException) { live = false }

        fun stop() {
            if (!live) return
            live = false
            if (Build.VERSION.SDK_INT >= 34) callbacks.values.forEach { try { nsd.unregisterServiceInfoCallback(it as NsdManager.ServiceInfoCallback) } catch (_: RuntimeException) {} }
            try { nsd.stopServiceDiscovery(this) } catch (_: RuntimeException) {}
        }

        private fun tell() { if (live) found(known.values.distinctBy { it.id }) }

        private fun add(key: String, i: NsdServiceInfo, addresses: List<java.net.InetAddress>) = worker.execute {
            val txt = i.attributes
            fun t(k: String) = txt[k]?.let { String(it) } ?: ""
            val ip = addresses.firstOrNull { it is Inet4Address && inside(it) }?.hostAddress
            val id = t("id")
            if (t("v") == "1" && ip != null && i.port in 1..65535 && Regex("[0-9a-f]{16}").matches(id)) {
                known[key] = Nearby(id, Paths.cleanName(Label.shown(i.serviceName, t("n"))), if (t("kind") == "android") "android" else "windows", ip, i.port)
            } else known.remove(key)
            tell()
        }

        /** Odpoveď s adresou mimo siete nemá čo robiť v zozname. */
        private fun inside(a: java.net.InetAddress): Boolean {
            val x = a.address; val y = net.ip.address
            return (0 until net.prefix).all { x[it / 8].toInt() shr (7 - it % 8) and 1 == y[it / 8].toInt() shr (7 - it % 8) and 1 }
        }

        override fun onServiceFound(i: NsdServiceInfo) = worker.execute {
            if (!live) return@execute
            val key = i.serviceName
            if (Build.VERSION.SDK_INT >= 34) {
                if (key in callbacks) return@execute
                val cb = object : NsdManager.ServiceInfoCallback {
                    override fun onServiceInfoCallbackRegistrationFailed(e: Int) { callbacks.remove(key) }
                    override fun onServiceUpdated(s: NsdServiceInfo) { add(key, s, s.hostAddresses) }
                    override fun onServiceLost() {}
                    override fun onServiceInfoCallbackUnregistered() {}
                }
                callbacks[key] = cb
                try { nsd.registerServiceInfoCallback(i, worker, cb) } catch (_: RuntimeException) { callbacks.remove(key) }
            } else { waiting.add(i); resolveNext() }
        }

        /** Pred Androidom 14 sa dá zisťovať len jedna adresa naraz. */
        @Suppress("DEPRECATION")
        private fun resolveNext() {
            if (resolving) return
            val i = waiting.removeFirstOrNull() ?: return
            resolving = true
            fun next() = worker.execute { resolving = false; if (live) resolveNext() }
            nsd.resolveService(i, object : NsdManager.ResolveListener {
                override fun onResolveFailed(s: NsdServiceInfo?, e: Int) { next() }
                override fun onServiceResolved(s: NsdServiceInfo) { add(i.serviceName, s, listOfNotNull(s.host)); next() }
            })
        }

        override fun onServiceLost(i: NsdServiceInfo) = worker.execute {
            known.remove(i.serviceName)
            if (Build.VERSION.SDK_INT >= 34) callbacks.remove(i.serviceName)?.let { try { nsd.unregisterServiceInfoCallback(it as NsdManager.ServiceInfoCallback) } catch (_: RuntimeException) {} }
            tell()
        }
        override fun onDiscoveryStarted(t: String?) {}
        override fun onDiscoveryStopped(t: String?) {}
        override fun onStartDiscoveryFailed(t: String?, e: Int) { worker.execute { if (browsing === this) browsing = null; live = false } }
        override fun onStopDiscoveryFailed(t: String?, e: Int) {}
    }

    companion object {
        private const val TYPE = "_wifishare._tcp"
    }
}
