package vn.truckmanagement.gpstest;

import java.net.URI;
import java.util.Locale;

/** Only HTTPS origins; paths, credentials and query fragments are never server settings. */
public final class ServerUrl {
    private ServerUrl() {}

    public static String normalize(String input) {
        try {
            URI uri = new URI(input.trim());
            String path = uri.getPath();
            if (!"https".equalsIgnoreCase(uri.getScheme()) || uri.getHost() == null
                    || uri.getRawUserInfo() != null || uri.getRawQuery() != null
                    || uri.getRawFragment() != null || (path != null && !path.isEmpty() && !"/".equals(path))
                    || uri.getPort() == 0 || uri.getPort() > 65535) {
                throw new IllegalArgumentException();
            }
            return new URI("https", null, uri.getHost().toLowerCase(Locale.ROOT),
                    uri.getPort() == 443 ? -1 : uri.getPort(), null, null, null).toString();
        } catch (Exception exception) {
            throw new IllegalArgumentException("Nhập địa chỉ HTTPS của web, ví dụ https://quanly.example.vn");
        }
    }

    public static boolean sameOrigin(String server, String candidate) {
        try {
            URI uri = new URI(candidate);
            if (uri.getRawUserInfo() != null) return false;
            URI base = new URI(server);
            int port = uri.getPort() == -1 ? 443 : uri.getPort();
            int basePort = base.getPort() == -1 ? 443 : base.getPort();
            return "https".equalsIgnoreCase(uri.getScheme()) && base.getHost().equalsIgnoreCase(uri.getHost())
                    && port == basePort;
        } catch (Exception exception) {
            return false;
        }
    }
}
