package uz.solar.crm;

import android.app.Activity;
import android.content.Intent;
import android.graphics.Color;
import android.net.Uri;
import android.os.Bundle;
import android.view.Gravity;
import android.view.View;
import android.webkit.CookieManager;
import android.webkit.GeolocationPermissions;
import android.content.pm.PackageManager;
import android.Manifest;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;
import android.widget.ProgressBar;
import android.app.AlertDialog;
import android.app.DownloadManager;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.IntentFilter;
import android.os.Build;
import android.os.Environment;
import android.provider.Settings;
import android.webkit.JavascriptInterface;
import android.widget.Toast;
import org.json.JSONObject;
import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.net.HttpURLConnection;
import java.net.URL;

/** Приложение-оболочка: открывает веб-панель Solar CRM. v1.1: HTTPS, полоска загрузки, запасной адрес. */
public class MainActivity extends Activity {
    private WebView web;
    private ProgressBar bar;
    private String home = BuildConfig.SERVER_URL;
    private boolean triedFallback = false;
    private GeolocationPermissions.Callback geoCallback;
    private static final String RELEASES_API = "https://api.github.com/repos/dadamirzayev-source/solar-crm/releases/latest";
    private static final String APK_URL = "https://github.com/dadamirzayev-source/solar-crm/releases/latest/download/SolarCRM.apk";
    private long downloadId = -1;
    private String geoOrigin;

    private String offlinePage() {
        return "<html><body style='background:#0b1220;font-family:sans-serif;text-align:center;padding:80px 20px;color:#e5e7eb'>"
            + "<div style='font-size:56px'>☀</div><h2>Нет связи с сервером</h2>"
            + "<p style='color:#8b98ad'>Проверьте интернет и попробуйте снова.</p>"
            + "<a href='" + BuildConfig.SERVER_URL + "' style='display:inline-block;margin-top:16px;padding:12px 24px;"
            + "background:#f59e0b;color:#111;border-radius:12px;text-decoration:none;font-weight:bold'>Повторить</a>"
            + "</body></html>";
    }

    private boolean isOwn(String url) {
        return url.startsWith(BuildConfig.SERVER_URL) || url.startsWith(BuildConfig.FALLBACK_URL);
    }

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        getWindow().setStatusBarColor(Color.parseColor("#0b1220"));
        getWindow().setNavigationBarColor(Color.parseColor("#111827"));

        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(Color.parseColor("#0b1220"));
        web = new WebView(this);
        web.setBackgroundColor(Color.parseColor("#0b1220"));   // без белой вспышки при переходах
        root.addView(web, new FrameLayout.LayoutParams(-1, -1));

        bar = new ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal);
        bar.setMax(100);
        bar.setProgressTintList(android.content.res.ColorStateList.valueOf(Color.parseColor("#f59e0b")));
        bar.setProgressBackgroundTintList(android.content.res.ColorStateList.valueOf(Color.TRANSPARENT));
        FrameLayout.LayoutParams lp = new FrameLayout.LayoutParams(-1, (int) (4 * getResources().getDisplayMetrics().density));
        lp.gravity = Gravity.TOP;
        root.addView(bar, lp);
        setContentView(root);

        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setCacheMode(WebSettings.LOAD_DEFAULT);
        s.setGeolocationEnabled(true);
        CookieManager.getInstance().setAcceptCookie(true);

        web.setWebChromeClient(new android.webkit.WebChromeClient() {
            @Override
            public void onGeolocationPermissionsShowPrompt(String origin, GeolocationPermissions.Callback callback) {
                // кнопка «Я на объекте» в панели — спрашиваем разрешение Android один раз
                if (checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION) == PackageManager.PERMISSION_GRANTED) {
                    callback.invoke(origin, true, false);
                } else {
                    geoCallback = callback;
                    geoOrigin = origin;
                    requestPermissions(new String[]{Manifest.permission.ACCESS_FINE_LOCATION,
                            Manifest.permission.ACCESS_COARSE_LOCATION}, 1);
                }
            }

            @Override
            public void onProgressChanged(WebView view, int p) {
                bar.setProgress(p);
                bar.setVisibility(p < 100 ? View.VISIBLE : View.GONE);
            }
        });

        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest req) {
                Uri uri = req.getUrl();
                if (isOwn(uri.toString())) return false;
                try { startActivity(new Intent(Intent.ACTION_VIEW, uri)); } catch (Exception ignored) { }
                return true;
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest req, WebResourceError err) {
                if (!req.isForMainFrame()) return;
                if (!triedFallback && req.getUrl().toString().startsWith(BuildConfig.SERVER_URL)) {
                    triedFallback = true;                       // HTTPS недоступен — пробуем старый адрес
                    home = BuildConfig.FALLBACK_URL;
                    view.loadUrl(home);
                } else {
                    view.loadDataWithBaseURL(null, offlinePage(), "text/html", "utf-8", null);
                }
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                CookieManager.getInstance().flush();
            }
        });

        web.addJavascriptInterface(new Bridge(), "SolarApp");   // кнопка «Проверить обновления» в панели

        if (savedInstanceState != null) web.restoreState(savedInstanceState);
        else web.loadUrl(home);

        // автоматическая проверка не чаще раза в 6 часов
        long last = getPreferences(MODE_PRIVATE).getLong("lastCheck", 0);
        if (System.currentTimeMillis() - last > 6 * 3600 * 1000L) checkUpdate(false);
    }

    /** Методы, доступные из панели (JavaScript). */
    private class Bridge {
        @JavascriptInterface public String version() { return BuildConfig.VERSION_NAME; }
        @JavascriptInterface public void checkUpdate() { runOnUiThread(() -> MainActivity.this.checkUpdate(true)); }
    }

    /** Смотрим последнюю версию на GitHub; номер версии = номер в теге apk-N. */
    private void checkUpdate(boolean manual) {
        new Thread(() -> {
            int latest = -1;
            try {
                HttpURLConnection c = (HttpURLConnection) new URL(RELEASES_API).openConnection();
                c.setConnectTimeout(8000);
                c.setReadTimeout(8000);
                c.setRequestProperty("Accept", "application/vnd.github+json");
                StringBuilder sb = new StringBuilder();
                try (BufferedReader r = new BufferedReader(new InputStreamReader(c.getInputStream()))) {
                    String line;
                    while ((line = r.readLine()) != null) sb.append(line);
                }
                String tag = new JSONObject(sb.toString()).getString("tag_name");   // например apk-12
                latest = Integer.parseInt(tag.replaceAll("\\D", ""));
                getPreferences(MODE_PRIVATE).edit().putLong("lastCheck", System.currentTimeMillis()).apply();
            } catch (Exception ignored) { }
            final int lv = latest;
            runOnUiThread(() -> {
                if (lv > BuildConfig.VERSION_CODE) {
                    new AlertDialog.Builder(this)
                        .setTitle("☀ Доступно обновление")
                        .setMessage("Новая версия 1." + lv + " (у вас " + BuildConfig.VERSION_NAME + ").\nДанные и вход сохранятся.")
                        .setPositiveButton("Обновить", (d, w) -> startDownload())
                        .setNegativeButton("Позже", null)
                        .show();
                } else if (manual) {
                    Toast.makeText(this, lv < 0 ? "Не удалось проверить. Проверьте интернет."
                            : "У вас последняя версия " + BuildConfig.VERSION_NAME, Toast.LENGTH_LONG).show();
                }
            });
        }).start();
    }

    private void startDownload() {
        // Android требует один раз разрешить установку из этого приложения
        if (Build.VERSION.SDK_INT >= 26 && !getPackageManager().canRequestPackageInstalls()) {
            Toast.makeText(this, "Разрешите «Установку неизвестных приложений» для Solar и нажмите «Обновить» ещё раз",
                    Toast.LENGTH_LONG).show();
            startActivity(new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:" + getPackageName())));
            return;
        }
        DownloadManager dm = (DownloadManager) getSystemService(DOWNLOAD_SERVICE);
        DownloadManager.Request req = new DownloadManager.Request(Uri.parse(APK_URL))
            .setTitle("Solar — обновление")
            .setMimeType("application/vnd.android.package-archive")
            .setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE)
            .setDestinationInExternalFilesDir(this, Environment.DIRECTORY_DOWNLOADS, "SolarCRM-" + System.currentTimeMillis() + ".apk");
        downloadId = dm.enqueue(req);
        Toast.makeText(this, "Скачиваю обновление…", Toast.LENGTH_SHORT).show();
        BroadcastReceiver done = new BroadcastReceiver() {
            @Override
            public void onReceive(Context ctx, Intent intent) {
                if (intent.getLongExtra(DownloadManager.EXTRA_DOWNLOAD_ID, -1) != downloadId) return;
                try { unregisterReceiver(this); } catch (Exception ignored) { }
                Uri apk = dm.getUriForDownloadedFile(downloadId);
                if (apk == null) {
                    Toast.makeText(ctx, "Не удалось скачать обновление", Toast.LENGTH_LONG).show();
                    return;
                }
                Intent install = new Intent(Intent.ACTION_VIEW)
                    .setDataAndType(apk, "application/vnd.android.package-archive")
                    .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_ACTIVITY_NEW_TASK);
                startActivity(install);
            }
        };
        IntentFilter f = new IntentFilter(DownloadManager.ACTION_DOWNLOAD_COMPLETE);
        if (Build.VERSION.SDK_INT >= 33) registerReceiver(done, f, Context.RECEIVER_EXPORTED);
        else registerReceiver(done, f);
    }

    @Override
    public void onRequestPermissionsResult(int code, String[] perms, int[] results) {
        super.onRequestPermissionsResult(code, perms, results);
        if (geoCallback != null) {
            boolean ok = results.length > 0 && results[0] == PackageManager.PERMISSION_GRANTED;
            geoCallback.invoke(geoOrigin, ok, false);
            geoCallback = null;
        }
    }

    @Override
    protected void onSaveInstanceState(Bundle outState) {
        super.onSaveInstanceState(outState);
        web.saveState(outState);
    }

    @Override
    public void onBackPressed() {
        if (web.canGoBack()) web.goBack();
        else super.onBackPressed();
    }
}
