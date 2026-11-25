package vn.truckmanagement.gpstest;

import org.json.JSONObject;
import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;

final class Api {
    static final class Result {
        final int status;
        final JSONObject body;
        Result(int status, JSONObject body) { this.status = status; this.body = body; }
    }

    static Result post(String server, String path, String token, String cookie, String csrf, JSONObject payload)
            throws Exception {
        String origin = ServerUrl.normalize(server);
        HttpURLConnection connection = (HttpURLConnection) new URL(origin + path).openConnection();
        connection.setInstanceFollowRedirects(false);
        connection.setConnectTimeout(12000);
        connection.setReadTimeout(12000);
        connection.setRequestMethod("POST");
        connection.setRequestProperty("Content-Type", "application/json; charset=utf-8");
        connection.setRequestProperty("Accept", "application/json");
        connection.setRequestProperty("User-Agent", "TruckManagementAndroid/0.1.0");
        if (token != null) connection.setRequestProperty("Authorization", "Bearer " + token);
        if (cookie != null) connection.setRequestProperty("Cookie", cookie);
        if (csrf != null) {
            connection.setRequestProperty("X-CSRFToken", csrf);
            connection.setRequestProperty("Referer", origin + "/");
        }
        byte[] data = payload.toString().getBytes(StandardCharsets.UTF_8);
        connection.setDoOutput(true);
        connection.setFixedLengthStreamingMode(data.length);
        try {
            try (java.io.OutputStream output = connection.getOutputStream()) { output.write(data); }
            int status = connection.getResponseCode();
            InputStream stream = status >= 400 ? connection.getErrorStream() : connection.getInputStream();
            ByteArrayOutputStream bytes = new ByteArrayOutputStream();
            if (stream != null) {
                try (InputStream input = stream) {
                    byte[] buffer = new byte[2048];
                    int count;
                    while ((count = input.read(buffer)) != -1) {
                        if (bytes.size() + count > 32768) throw new IllegalStateException("Phản hồi quá lớn.");
                        bytes.write(buffer, 0, count);
                    }
                }
            }
            JSONObject body;
            try { body = new JSONObject(bytes.toString("UTF-8")); }
            catch (Exception ignored) { body = new JSONObject(); }
            return new Result(status, body);
        } finally { connection.disconnect(); }
    }
}
