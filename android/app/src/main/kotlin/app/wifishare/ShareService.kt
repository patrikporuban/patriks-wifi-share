package app.wifishare

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.graphics.drawable.Icon
import android.net.Uri
import android.os.Build
import android.os.IBinder
import app.wifishare.engine.TState

/** Drží zdieľanie a prenosy nažive, keď appka nie je na obrazovke. Bez nich hneď skončí. */
class ShareService : Service() {
    override fun onBind(i: Intent?): IBinder? = null

    override fun onStartCommand(i: Intent?, flags: Int, id: Int): Int {
        when (i?.action) {
            "stop" -> { Core.setArmed(false); Core.act { n -> n.transfers().forEach { n.cancel(it.id) } }; if (Core.ui.backup.manual) Backups.stop() }
            "allow" -> { cancelAsk(this); Core.allowHere(true, i.getLongExtra("net", 0)) }
            "deny" -> { cancelAsk(this); Core.allowHere(false, i.getLongExtra("net", 0)) }
        }
        val n = build(this, Core.ui)
        try {
            if (Build.VERSION.SDK_INT >= 30) startForeground(1, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE) else startForeground(1, n)
            running = true
            service = this
        } catch (_: RuntimeException) { stopSelf() }            // spustenie z pozadia systém nedovolil
        return START_NOT_STICKY
    }

    override fun onDestroy() { running = false; service = null; super.onDestroy() }

    companion object {
        @Volatile var running = false; private set
        private var service: ShareService? = null
        private var shown = ""
        private var startedAt = 0L
        private var shownAt = 0L

        /** Po zmene jazyka: názvy kanálov v nastaveniach Androidu. */
        fun renamed(c: Context) { manager(c) }

        private fun manager(c: Context): NotificationManager = c.getSystemService(NotificationManager::class.java).apply {
            createNotificationChannel(NotificationChannel("share", tr("Zdieľanie"), NotificationManager.IMPORTANCE_LOW).apply { setShowBadge(false) })
            createNotificationChannel(NotificationChannel("text", tr("Prijaté texty"), NotificationManager.IMPORTANCE_HIGH).apply { setSound(null, null) })
            createNotificationChannel(NotificationChannel("backup", tr("Zálohovanie fotiek"), NotificationManager.IMPORTANCE_DEFAULT).apply { setSound(null, null) })
            createNotificationChannel(NotificationChannel("ask", tr("Otázky"), NotificationManager.IMPORTANCE_HIGH).apply { setSound(null, null) })
        }

        private fun open(c: Context) = PendingIntent.getActivity(c, 0, Intent(c, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK), PendingIntent.FLAG_IMMUTABLE)
        private fun send(c: Context, action: String, code: Int, net: Long = 0) =
            PendingIntent.getForegroundService(c, code, Intent(c, ShareService::class.java).setAction(action).putExtra("net", net), PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)

        private fun button(c: Context, text: String, p: PendingIntent, locked: Boolean = false) =
            Notification.Action.Builder(Icon.createWithResource(c, R.drawable.ic_note), text, p).apply { if (locked && Build.VERSION.SDK_INT >= 31) setAuthenticationRequired(true) }.build()

        fun start(c: Context, uris: List<Uri> = emptyList()) {
            startedAt = System.currentTimeMillis()
            val i = Intent(c, ShareService::class.java)
            if (uris.isNotEmpty()) { i.clipData = clip(uris); i.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION) }
            try { c.startForegroundService(i) } catch (_: RuntimeException) {}
        }

        private fun words(u: Ui): Pair<String, String> {
            val t = u.transfers.filter { it.state == TState.RUNNING }
            val title = when (u.status) {
                Status.ON -> if (u.netName != null) tr("Zdieľam v sieti {0}", u.netName) else tr("Zdieľam v tejto Wi-Fi")
                Status.OFFLINE -> tr("Čakám na Wi-Fi")
                Status.NEW, Status.DENIED -> tr("Tu nezdieľam")
                Status.ERROR -> tr("Zdieľanie sa nedá spustiť")
                else -> if (t.isEmpty() && u.backup.manual) tr("Zálohujem fotky") else tr("Prenášam súbory")
            }
            val busy = u.devices.firstOrNull { it.active }
            val text = when {
                busy != null -> "${busy.name}: ${busy.sub}"
                t.isNotEmpty() -> t[0].name
                u.backup.manual -> (if (u.armed) tr("Zálohujem fotky, ") else "") + tr("{0} z {1}", u.backup.at, u.backup.total)
                u.status == Status.ON -> u.devices.filter { it.online }.joinToString { it.name }.ifEmpty { tr("Zatiaľ nikto") }
                else -> ""
            }
            return APP to if (text.isEmpty()) title else "$title. $text"
        }

        private fun build(c: Context, u: Ui): Notification {
            manager(c)
            val (title, text) = words(u)
            return Notification.Builder(c, "share").setSmallIcon(R.drawable.ic_note).setContentTitle(title).setContentText(text)
                .setContentIntent(open(c)).setOngoing(true).setOnlyAlertOnce(true).setShowWhen(false).setCategory(Notification.CATEGORY_SERVICE)
                .setColor(0xff4169e1.toInt()).addAction(button(c, if (u.armed) tr("Vypnúť") else tr("Zrušiť"), send(c, "stop", 1)))
                .apply { if (Build.VERSION.SDK_INT >= 31) setForegroundServiceBehavior(Notification.FOREGROUND_SERVICE_IMMEDIATE) }.build()
        }

        fun update(c: Context, u: Ui) {
            val s = service ?: return
            val work = u.backup.manual || u.transfers.any { it.state == TState.RUNNING }
            if (!u.armed && !work) {
                if (System.currentTimeMillis() - startedAt < 1500) return        // prenos sa ešte len rozbieha
                running = false; service = null; shown = ""
                s.stopForeground(STOP_FOREGROUND_REMOVE)
                s.stopSelf()
                return
            }
            val w = words(u).toString() + u.armed
            val now = System.currentTimeMillis()
            if (w == shown || now - shownAt < 1000) return               // systém častejšie zmeny zahadzuje
            shown = w
            shownAt = now
            manager(c).notify(1, build(c, u))
        }

        fun askNetwork(c: Context, name: String?, net: Long) {
            manager(c).notify(2, Notification.Builder(c, "ask").setSmallIcon(R.drawable.ic_note).setContentTitle(tr("Nová sieť"))
                .setContentText(if (name != null) tr("Chceš zdieľať aj v sieti {0}?", name) else tr("Chceš zdieľať aj v tejto Wi-Fi?"))
                .setContentIntent(open(c)).setAutoCancel(true).setColor(0xff4169e1.toInt())
                .addAction(button(c, tr("Zdieľať tu"), send(c, "allow", 2, net), locked = true)).addAction(button(c, tr("Tu nie"), send(c, "deny", 3, net))).build())
        }
        fun cancelAsk(c: Context) = manager(c).cancel(2)

        /** Kód sa v notifikácii neukazuje, porovnáva sa až v appke. */
        fun askPair(c: Context, name: String) {
            manager(c).notify(3, Notification.Builder(c, "ask").setSmallIcon(R.drawable.ic_note).setContentTitle(tr("{0} sa chce prepojiť", name))
                .setContentText(tr("Otvor {0} a porovnaj kód", APP)).setContentIntent(open(c)).setAutoCancel(true).setTimeoutAfter(60_000).setColor(0xff4169e1.toInt()).build())
        }
        fun cancelPair(c: Context) = manager(c).cancel(3)

        /** Samotný text tu nie je, môže byť súkromný a notifikáciu vidno aj na zamknutej obrazovke. */
        fun tellNote(c: Context, name: String) {
            manager(c).notify(4, Notification.Builder(c, "text").setSmallIcon(R.drawable.ic_note).setContentTitle(tr("{0} ti posiela text", name))
                .setContentText(tr("Otvor {0} a uvidíš ho", APP)).setContentIntent(open(c)).setAutoCancel(true).setColor(0xff4169e1.toInt()).build())
        }
        fun cancelNote(c: Context) = manager(c).cancel(4)

        /** Záloha stojí a bez zásahu sa nepohne. */
        fun tellBackup(c: Context, text: String) {
            manager(c).notify(5, Notification.Builder(c, "backup").setSmallIcon(R.drawable.ic_note).setContentTitle(tr("Zálohovanie fotiek")).setContentText(text)
                .setStyle(Notification.BigTextStyle().bigText(text)).setContentIntent(open(c)).setAutoCancel(true).setColor(0xff4169e1.toInt()).build())
        }
        fun cancelBackup(c: Context) = manager(c).cancel(5)
    }
}
