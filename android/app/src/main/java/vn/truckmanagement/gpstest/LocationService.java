package vn.truckmanagement.gpstest;

import android.Manifest;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.content.pm.ServiceInfo;
import android.location.Location;
import android.location.LocationListener;
import android.location.LocationManager;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import org.json.JSONObject;
import java.time.Instant;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

public final class LocationService extends Service implements LocationListener {
    static final String STOP = "vn.truckmanagement.gpstest.STOP";
    static volatile boolean running;
    private static final int NOTIFICATION_ID = 301;
    private final Handler handler = new Handler(Looper.getMainLooper());
    private final ExecutorService network = Executors.newSingleThreadExecutor();
    private LocationManager manager;
    private TrackingStore store;
    private String server;
    private String token;
    private Location latest;
    private boolean inFlight;
    private boolean stopping;
    private long lastQueuedAt;
    private final Runnable heartbeat = new Runnable() {
        @Override public void run() {
            if (!stopping) { sendLatest(); handler.postDelayed(this, 30000); }
        }
    };

    @Override public void onCreate() {
        super.onCreate();
        store = new TrackingStore(this);
        manager = (LocationManager) getSystemService(LOCATION_SERVICE);
        NotificationManager notifications = getSystemService(NotificationManager.class);
        notifications.createNotificationChannel(new NotificationChannel("gps", "Chia sẻ vị trí chuyến đi",
                NotificationManager.IMPORTANCE_LOW));
    }

    private Notification notification(String text) {
        int flags = PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE;
        PendingIntent open = PendingIntent.getActivity(this, 0, new Intent(this, MainActivity.class), flags);
        PendingIntent stop = PendingIntent.getService(this, 1,
                new Intent(this, LocationService.class).setAction(STOP), flags);
        return new Notification.Builder(this, "gps").setSmallIcon(R.drawable.ic_location)
                .setContentTitle("QL Xe Tải: đang chia sẻ GPS").setContentText(text)
                .setContentIntent(open).setOngoing(true).setOnlyAlertOnce(true)
                .addAction(new Notification.Action.Builder(null, "Dừng GPS", stop).build()).build();
    }

    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent != null && STOP.equals(intent.getAction())) {
            endTracking();
            return START_NOT_STICKY;
        }
        if (running) return START_NOT_STICKY;
        server = store.server(); token = store.token();
        if (token == null || checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION)
                != PackageManager.PERMISSION_GRANTED) {
            stopSelf(); return START_NOT_STICKY;
        }
        if (Build.VERSION.SDK_INT >= 29) {
            startForeground(NOTIFICATION_ID, notification("Đang tìm vị trí. Bấm Dừng GPS khi kết thúc."),
                    ServiceInfo.FOREGROUND_SERVICE_TYPE_LOCATION);
        } else startForeground(NOTIFICATION_ID, notification("Đang tìm vị trí."));
        running = true;
        handler.postDelayed(this::endTracking, 24L * 60 * 60 * 1000);
        try {
            // No boot receiver or invisible auto-start. User starts this service while the app is visible.
            if (manager.isProviderEnabled(LocationManager.GPS_PROVIDER)) {
                manager.requestLocationUpdates(LocationManager.GPS_PROVIDER, 15000, 10, this);
            }
            if (manager.isProviderEnabled(LocationManager.NETWORK_PROVIDER)) {
                manager.requestLocationUpdates(LocationManager.NETWORK_PROVIDER, 30000, 30, this);
            }
            handler.post(heartbeat);
        } catch (SecurityException exception) { endTracking(); }
        return START_NOT_STICKY;
    }

    @Override public void onLocationChanged(Location location) {
        if (stopping || !location.hasAccuracy()) return;
        if (latest == null || location.getTime() > latest.getTime()) latest = new Location(location);
        if (System.currentTimeMillis() - lastQueuedAt >= 30000) sendLatest();
    }

    private void sendLatest() {
        if (latest == null || inFlight || stopping) return;
        if (System.currentTimeMillis() - latest.getTime() > 1800000) return;
        Location point = new Location(latest);
        inFlight = true;
        lastQueuedAt = System.currentTimeMillis();
        network.execute(() -> {
            int status = 0;
            try {
                JSONObject payload = new JSONObject().put("latitude", point.getLatitude())
                        .put("longitude", point.getLongitude()).put("accuracy", point.getAccuracy())
                        .put("captured_at", Instant.ofEpochMilli(point.getTime()).toString());
                status = Api.post(server, "/api/mobile/location", token, null, null, payload).status;
            } catch (Exception ignored) { /* Keep only the latest point in memory and retry, never log GPS/token. */ }
            int response = status;
            handler.post(() -> {
                inFlight = false;
                if (stopping) return;
                if (response == 401 || response == 403) { endTracking(); return; }
                String text = response == 200 ? "Đã gửi vị trí. Cập nhật khoảng mỗi 30 giây."
                        : "Chưa gửi được vị trí; sẽ thử lại khi có kết nối.";
                getSystemService(NotificationManager.class).notify(NOTIFICATION_ID, notification(text));
            });
        });
    }

    private void endTracking() {
        if (stopping) return;
        stopping = true;
        String oldServer = server == null ? store.server() : server;
        String oldToken = token == null ? store.token() : token;
        store.clear();
        if (oldToken != null) network.execute(() -> {
            try { Api.post(oldServer, "/api/mobile/stop", oldToken, null, null, new JSONObject()); }
            catch (Exception ignored) { /* Admin shows stale points; token also expires server-side. */ }
        });
        stopSelf();
    }

    @Override public void onProviderDisabled(String provider) {
        getSystemService(NotificationManager.class).notify(NOTIFICATION_ID,
                notification("Kiểm tra GPS trên điện thoại; vị trí có thể ngừng cập nhật."));
    }
    @Override public void onProviderEnabled(String provider) { }
    @Override public void onStatusChanged(String provider, int status, Bundle extras) { }
    @Override public IBinder onBind(Intent intent) { return null; }

    @Override public void onDestroy() {
        stopping = true;
        running = false;
        handler.removeCallbacksAndMessages(null);
        if (manager != null) manager.removeUpdates(this);
        stopForeground(STOP_FOREGROUND_REMOVE);
        network.shutdown();
        super.onDestroy();
    }
}
