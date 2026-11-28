package com.wayhome.child

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent

/** Restart location sharing after the phone restarts or the app is updated. */
class BootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        Store.init(context)
        if (Store.paired && TrackingService.hasFineLocation(context)) TrackingService.start(context)
    }
}
