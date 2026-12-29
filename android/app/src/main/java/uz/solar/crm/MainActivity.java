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

/** Приложение-оболочка: открывает веб-панель Solar CRM. v1.1: HTTPS, полоска загрузки, запасной адрес. */
public class MainActivity extends Activity {
    private WebView web;
    private ProgressBar bar;
    private String home = BuildConfig.SERVER_URL;
    private boolean triedFallback = false;
    private GeolocationPermissions.Callback geoCallback;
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

        if (savedInstanceState != null) web.restoreState(savedInstanceState);
        else web.loadUrl(home);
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
