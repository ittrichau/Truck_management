package vn.truckmanagement.gpstest;

/** Run with javac/java, no emulator or external test dependencies. */
public final class ServerUrlTest {
    private static void check(boolean condition) {
        if (!condition) throw new AssertionError("HTTPS origin policy failed");
    }
    public static void main(String[] args) {
        check(ServerUrl.normalize(" https://EXAMPLE.vn:443/ ").equals("https://example.vn"));
        check(ServerUrl.normalize("https://example.vn:8443").equals("https://example.vn:8443"));
        for (String value : new String[]{"http://example.vn", "javascript:alert(1)", "file:///tmp/a",
                "https://u:p@example.vn", "https://example.vn/path", "https://example.vn?q=1",
                "https://example.vn#x", "https://example.vn:0", "https://example.vn:70000", "https://"}) {
            try { ServerUrl.normalize(value); throw new AssertionError("Accepted invalid server: " + value); }
            catch (IllegalArgumentException expected) { }
        }
        check(ServerUrl.sameOrigin("https://example.vn", "https://example.vn:443/login"));
        check(!ServerUrl.sameOrigin("https://example.vn", "https://example.vn.evil.test/"));
        check(!ServerUrl.sameOrigin("https://example.vn", "https://example.vn@evil.test/"));
        check(!ServerUrl.sameOrigin("https://example.vn", "https://evil@example.vn/"));
        check(!ServerUrl.sameOrigin("https://example.vn", "https://example.vn:8443/"));
        check(!ServerUrl.sameOrigin("https://example.vn", "http://example.vn/"));
        check(!ServerUrl.sameOrigin("https://example.vn", "data:text/html,test"));
        System.out.println("ServerUrl: HTTPS normalization and origin isolation passed");
    }
}
