package vn.truckmanagement.gpstest;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.location.LocationManager;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.provider.Settings;
import android.view.ViewGroup;
import android.view.WindowInsets;
import android.webkit.CookieManager;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.TextView;
import org.json.JSONObject;
import org.json.JSONTokener;
import java.net.URI;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

public final class MainActivity extends Activity {
    private static final int LOCATION_PERMISSION = 41;
    private static final int FILE_PICKER = 42;
    private WebView web;
    private TextView status;
    private Button start;
    private String server;
    private boolean starting;
    private volatile boolean destroyed;
    private int trackingAttempt;
    private boolean resumed;
    private ValueCallback<Uri[]> fileCallback;
    private final Handler handler = new Handler(Looper.getMainLooper());
    private final ExecutorService network = Executors.newSingleThreadExecutor();
    private final Runnable refresh = new Runnable() {
        @Override public void run() {
            if (!starting && LocationService.running) status.setText("Đang chia sẻ GPS • Có thể dừng bất cứ lúc nào");
            else if (!starting) status.setText("GPS đang tắt • Bật khi bắt đầu chuyến / thử nghiệm");
            start.setEnabled(!starting && !LocationService.running);
            handler.postDelayed(this, 1500);
        }
    };

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        server = getPreferences(MODE_PRIVATE).getString("server", "");
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(Color.WHITE);
        root.setOnApplyWindowInsetsListener((view, insets) -> {
            if (Build.VERSION.SDK_INT >= 30) {
                android.graphics.Insets bars = insets.getInsets(WindowInsets.Type.systemBars());
                view.setPadding(bars.left, bars.top, bars.right, bars.bottom);
            } else view.setPadding(insets.getSystemWindowInsetLeft(), insets.getSystemWindowInsetTop(),
                    insets.getSystemWindowInsetRight(), insets.getSystemWindowInsetBottom());
            return insets;
        });
        status = new TextView(this);
        status.setTextSize(13);
        status.setPadding(14, 10, 14, 4);
        root.addView(status);
        LinearLayout toolbar = new LinearLayout(this);
        start = button("Bật GPS", toolbar);
        Button stop = button("Dừng GPS", toolbar);
        Button settings = button("Máy chủ", toolbar);
        root.addView(toolbar);
        web = new WebView(this);
        root.addView(web, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1));
        setContentView(root);
        configureWebView();
        start.setOnClickListener(view -> confirmTracking());
        stop.setOnClickListener(view -> stopTracking());
        settings.setOnClickListener(view -> configureServer());
        if (server.isEmpty()) configureServer();
        else web.loadUrl(server + "/");
        handler.post(refresh);
    }

    private Button button(String label, LinearLayout parent) {
        Button button = new Button(this);
        button.setText(label);
        button.setTextSize(12);
        parent.addView(button, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
        return button;
    }

    private void configureWebView() {
        WebSettings settings = web.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(false);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        settings.setGeolocationEnabled(false); // Native opt-in service owns location, never arbitrary website JS.
        settings.setUserAgentString(settings.getUserAgentString() + " TruckManagementAndroid/0.1.0");
        CookieManager.getInstance().setAcceptThirdPartyCookies(web, false);
        web.setWebViewClient(new WebViewClient() {
            @Override public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                String url = request.getUrl().toString();
                if (!request.isForMainFrame()) return false;
                if (ServerUrl.sameOrigin(server, url)) {
                    try {
                        if ("/logout".equals(new URI(url).getPath())) stopTracking();
                    } catch (Exception ignored) { }
                    return false;
                }
                openExternal(url);
                return true;
            }
            @Override public void onPageStarted(WebView view, String url, android.graphics.Bitmap icon) {
                if (!ServerUrl.sameOrigin(server, url)) {
                    view.stopLoading();
                    return;
                }
                try {
                    if ("/login".equals(new URI(url).getPath())) stopTracking();
                } catch (Exception ignored) { }
            }
        });
        web.setWebChromeClient(new WebChromeClient() {
            @Override public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback,
                                                       FileChooserParams parameters) {
                if (fileCallback != null) fileCallback.onReceiveValue(null);
                fileCallback = callback;
                Intent pick = new Intent(Intent.ACTION_OPEN_DOCUMENT).setType("image/*")
                        .addCategory(Intent.CATEGORY_OPENABLE)
                        .putExtra(Intent.EXTRA_ALLOW_MULTIPLE, parameters.getMode() == FileChooserParams.MODE_OPEN_MULTIPLE);
                try { startActivityForResult(pick, FILE_PICKER); }
                catch (Exception exception) { fileCallback.onReceiveValue(null); fileCallback = null; }
                return true;
            }
        });
        web.setDownloadListener((url, userAgent, disposition, mimeType, length) -> openExternal(url));
    }

    private void openExternal(String url) {
        Uri uri = Uri.parse(url);
        String scheme = uri.getScheme();
        if (!("https".equalsIgnoreCase(scheme) || "tel".equalsIgnoreCase(scheme)
                || "mailto".equalsIgnoreCase(scheme))) return;
        try { startActivity(new Intent(Intent.ACTION_VIEW, uri)); }
        catch (Exception exception) { message("Không mở được liên kết này."); }
    }

    private void configureServer() {
        if (starting || LocationService.running) {
            message("Dừng GPS trước khi đổi máy chủ."); return;
        }
        EditText input = new EditText(this);
        input.setSingleLine(true);
        input.setInputType(android.text.InputType.TYPE_CLASS_TEXT | android.text.InputType.TYPE_TEXT_VARIATION_URI);
        input.setHint("https://dia-chi-web-cua-ban");
        input.setText(server);
        AlertDialog dialog = new AlertDialog.Builder(this).setTitle("Máy chủ QL Xe Tải")
                .setMessage("Nhập địa chỉ HTTPS của hệ thống dùng để thử nghiệm.")
                .setView(input).setPositiveButton("Kết nối", null).setNegativeButton("Hủy", null).create();
        dialog.setOnShowListener(ignored -> dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(view -> {
            try {
                String next = ServerUrl.normalize(input.getText().toString());
                stopTracking();
                web.stopLoading();
                web.clearHistory();
                web.clearCache(true);
                server = next;
                getPreferences(MODE_PRIVATE).edit().putString("server", server).apply();
                web.loadUrl(server + "/");
                dialog.dismiss();
            } catch (IllegalArgumentException exception) { input.setError(exception.getMessage()); }
        }));
        dialog.show();
    }

    private void confirmTracking() {
        if (starting || LocationService.running) return;
        if (!ServerUrl.sameOrigin(server, web.getUrl())) { message("Kết nối và đăng nhập vào web trước."); return; }
        new AlertDialog.Builder(this).setTitle("Chia sẻ vị trí điện thoại?")
                .setMessage("Khi bật, vị trí và thời điểm GPS được gửi đến máy chủ để admin xem, "
                        + "kể cả khi tắt màn hình hoặc chuyển app. Bản thử lưu vị trí gần nhất, "
                        + "phiên tối đa 24 giờ. Chỉ bật trong chuyến đi hoặc khi thử nghiệm. "
                        + "Bạn có thể dừng bằng nút Dừng GPS hoặc trong thông báo.")
                .setNegativeButton("Hủy", null).setPositiveButton("Đồng ý và bật", (dialog, which) -> requestGps()).show();
    }

    private void requestGps() {
        if (checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(Build.VERSION.SDK_INT >= 33
                    ? new String[]{Manifest.permission.ACCESS_COARSE_LOCATION, Manifest.permission.ACCESS_FINE_LOCATION,
                                   Manifest.permission.POST_NOTIFICATIONS}
                    : new String[]{Manifest.permission.ACCESS_COARSE_LOCATION, Manifest.permission.ACCESS_FINE_LOCATION},
                    LOCATION_PERMISSION);
            return;
        }
        if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
                != PackageManager.PERMISSION_GRANTED) {
            // Notification permission is useful but not required by Android to run this user-started service.
            requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, LOCATION_PERMISSION);
            return;
        }
        beginSession();
    }

    @Override public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] results) {
        super.onRequestPermissionsResult(requestCode, permissions, results);
        if (requestCode != LOCATION_PERMISSION) return;
        if (checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION) != PackageManager.PERMISSION_GRANTED) {
            message("Chưa bật GPS. Cấp quyền vị trí chính xác trong Cài đặt ứng dụng để thử định vị."); return;
        }
        beginSession();
    }

    private void beginSession() {
        LocationManager locations = (LocationManager) getSystemService(LOCATION_SERVICE);
        if (!locations.isProviderEnabled(LocationManager.GPS_PROVIDER)) {
            message("Bật vị trí/GPS trong cài đặt điện thoại rồi bấm Bật GPS lại.");
            startActivity(new Intent(Settings.ACTION_LOCATION_SOURCE_SETTINGS)); return;
        }
        final String origin = server;
        final int attempt = ++trackingAttempt;
        if (!ServerUrl.sameOrigin(origin, web.getUrl())) { message("Vui lòng đăng nhập trước."); return; }
        starting = true;
        start.setEnabled(false);
        status.setText("Đang xác thực phiên định vị…");
        web.evaluateJavascript("(function(){var m=document.querySelector('meta[name=\"csrf-token\"]');return m?m.content:null;})()", value -> {
            try {
                Object csrf = new JSONTokener(value).nextValue();
                if (!(csrf instanceof String) || attempt != trackingAttempt
                        || !ServerUrl.sameOrigin(origin, web.getUrl()))
                    throw new IllegalStateException("Tải lại trang và đăng nhập trước khi bật GPS.");
                String cookies = CookieManager.getInstance().getCookie(origin);
                network.execute(() -> {
                    String token = null;
                    try {
                        Api.Result result = Api.post(origin, "/api/mobile/session", null, cookies, (String) csrf, new JSONObject());
                        if (result.status != 200) throw new IllegalStateException(result.body.optString("error",
                                "Không bật được GPS. Hãy tải lại trang, đăng nhập và kiểm tra máy chủ đã cập nhật."));
                        token = result.body.getString("token");
                        String sessionToken = token;
                        if (destroyed) { revoke(origin, sessionToken); return; }
                        handler.post(() -> {
                            starting = false;
                            if (destroyed || !resumed || attempt != trackingAttempt
                                    || !origin.equals(server) || !ServerUrl.sameOrigin(origin, web.getUrl())) {
                                network.execute(() -> revoke(origin, sessionToken)); return;
                            }
                            try {
                                new TrackingStore(this).save(origin, sessionToken);
                                startForegroundService(new Intent(this, LocationService.class));
                                status.setText("Đã bật GPS. Đang tìm vị trí…");
                            } catch (Exception exception) {
                                new TrackingStore(this).clear();
                                network.execute(() -> revoke(origin, sessionToken));
                                message("Không khởi động được GPS. Hãy mở lại app và thử lại.");
                            }
                        });
                    } catch (Exception exception) {
                        if (token != null) revoke(origin, token);
                        handler.post(() -> { starting = false; if (!destroyed) message(exception.getMessage()); });
                    }
                });
            } catch (Exception exception) { starting = false; message(exception.getMessage()); }
        });
    }

    private void revoke(String origin, String token) {
        try { Api.post(origin, "/api/mobile/stop", token, null, null, new JSONObject()); }
        catch (Exception ignored) { }
    }

    private void stopTracking() {
        trackingAttempt++;
        starting = false;
        if (LocationService.running) {
            startService(new Intent(this, LocationService.class).setAction(LocationService.STOP));
        } else {
            TrackingStore store = new TrackingStore(this);
            String oldToken = store.token(); String oldServer = store.server();
            store.clear();
            if (oldToken != null) network.execute(() -> revoke(oldServer, oldToken));
        }
        status.setText("Đã yêu cầu dừng GPS.");
    }

    private void message(String text) {
        if (!destroyed) new AlertDialog.Builder(this).setTitle("QL Xe Tải GPS")
                .setMessage(text == null ? "Không kết nối được máy chủ. Kiểm tra mạng và thử lại." : text)
                .setPositiveButton("Đã hiểu", null).show();
    }

    @Override protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == FILE_PICKER && fileCallback != null) {
            fileCallback.onReceiveValue(WebChromeClient.FileChooserParams.parseResult(resultCode, data));
            fileCallback = null;
        }
    }

    @Override public void onBackPressed() {
        if (web.canGoBack()) web.goBack(); else super.onBackPressed();
    }

    @Override protected void onResume() {
        super.onResume();
        resumed = true;
    }

    @Override protected void onPause() {
        resumed = false;
        if (starting) { trackingAttempt++; starting = false; }
        CookieManager.getInstance().flush();
        super.onPause();
    }

    @Override protected void onDestroy() {
        destroyed = true;
        handler.removeCallbacksAndMessages(null);
        if (fileCallback != null) fileCallback.onReceiveValue(null);
        web.destroy();
        network.shutdown();
        super.onDestroy();
    }
}
