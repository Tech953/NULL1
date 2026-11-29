package com.tech953.trackport

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import androidx.core.app.NotificationCompat

class DownloadKeepAliveService : Service() {
    private var wakeLock: PowerManager.WakeLock? = null
    private var isRunning = false
    private var status = DEFAULT_STATUS

    override fun onCreate() {
        super.onCreate()
        createNotificationChannel()
        val powerManager = getSystemService(Context.POWER_SERVICE) as PowerManager
        wakeLock = powerManager.newWakeLock(
            PowerManager.PARTIAL_WAKE_LOCK,
            "$packageName:trackport-export",
        ).apply {
            setReferenceCounted(false)
        }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_UPDATE -> {
                if (isRunning) {
                    status = safeStatus(intent.getStringExtra(EXTRA_STATUS))
                    getSystemService(NotificationManager::class.java)
                        .notify(NOTIFICATION_ID, buildNotification())
                }
            }

            else -> {
                status = safeStatus(intent?.getStringExtra(EXTRA_STATUS))
                startForeground(NOTIFICATION_ID, buildNotification())
                isRunning = true
                wakeLock?.let { lock ->
                    if (!lock.isHeld) lock.acquire(WAKE_LOCK_TIMEOUT_MS)
                }
            }
        }
        return START_NOT_STICKY
    }

    override fun onTimeout(startId: Int, fgsType: Int) {
        stopWork()
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onDestroy() {
        releaseWakeLock()
        super.onDestroy()
    }

    private fun stopWork() {
        isRunning = false
        releaseWakeLock()
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf()
    }

    private fun releaseWakeLock() {
        wakeLock?.let { lock ->
            if (lock.isHeld) lock.release()
        }
    }

    private fun createNotificationChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val channel = NotificationChannel(
                CHANNEL_ID,
                "Background exports",
                NotificationManager.IMPORTANCE_LOW,
            ).apply {
                description = "Shows when Trackport is downloading or preparing exports."
            }
            getSystemService(NotificationManager::class.java).createNotificationChannel(channel)
        }
    }

    private fun buildNotification(): Notification {
        val openApp = Intent(this, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
        }
        val pendingIntent = PendingIntent.getActivity(
            this,
            0,
            openApp,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setSmallIcon(android.R.drawable.stat_sys_download)
            .setContentTitle("Trackport is working")
            .setContentText(status)
            .setContentIntent(pendingIntent)
            .setCategory(NotificationCompat.CATEGORY_PROGRESS)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setProgress(0, 0, true)
            .build()
    }

    private fun safeStatus(value: String?): String {
        return value.orEmpty()
            .replace(Regex("[\\r\\n\\u0000-\\u001f\\u007f]"), " ")
            .trim()
            .take(96)
            .ifBlank { DEFAULT_STATUS }
    }

    companion object {
        private const val ACTION_START = "com.tech953.trackport.action.START_BACKGROUND_WORK"
        private const val ACTION_UPDATE = "com.tech953.trackport.action.UPDATE_BACKGROUND_WORK"
        private const val EXTRA_STATUS = "status"
        private const val CHANNEL_ID = "trackport-background-exports"
        private const val NOTIFICATION_ID = 9521
        private const val DEFAULT_STATUS = "Preparing your export"
        private const val WAKE_LOCK_TIMEOUT_MS = 6L * 60L * 60L * 1000L

        fun start(context: Context, status: String): Boolean {
            val intent = Intent(context, DownloadKeepAliveService::class.java)
                .setAction(ACTION_START)
                .putExtra(EXTRA_STATUS, status)
            return try {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                    context.startForegroundService(intent)
                } else {
                    context.startService(intent)
                }
                true
            } catch (_: Exception) {
                false
            }
        }

        fun update(context: Context, status: String) {
            val intent = Intent(context, DownloadKeepAliveService::class.java)
                .setAction(ACTION_UPDATE)
                .putExtra(EXTRA_STATUS, status)
            runCatching { context.startService(intent) }
        }

        fun stop(context: Context) {
            context.stopService(Intent(context, DownloadKeepAliveService::class.java))
        }
    }
}
