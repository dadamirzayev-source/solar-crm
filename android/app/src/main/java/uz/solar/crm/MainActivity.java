package uz.solar.crm;

import android.app.Activity;
import android.content.Intent;
import android.graphics.Color;
import android.net.Uri;
import android.os.Bundle;
import android.webkit.CookieManager;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

/** Приложение-оболочка: открывает веб-панель Solar CRM. */
public class MainActivity extends Activity {
    private WebView web;
    private static final String HOME = BuildConfig.SERVER_URL;

    private static final String OFFLINE_PAGE =
        "<html><body style='font-family:sans-serif;text-align:center;padding:60px 20px;color:#1d2433'>"
        + "<div style='font-size:56px'>☀</div><h2>Нет связи с сервером</h2>"
        + "<p>Проверьте интернет и попробуйте снова.</p>"
        + "<a href='" + HOME + "' style='display:inline-block;margin-top:16px;padding:12px 24px;"
        + "background:#f59e0b;color:#111;border-radius:8px;text-decoration:none;font-weight:bold'>Повторить</a>"
        + "</body></html>";

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        getWindow().setStatusBarColor(Color.parseColor("#111827"));
        web = new WebView(this);
        setContentView(web);

        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        CookieManager.getInstance().setAcceptCookie(true);

        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest req) {
                Uri uri = req.getUrl();
                String url = uri.toString();
                if (url.startsWith(HOME)) return false;          // своя панель — внутри приложения
                try {                                             // tel:, t.me и прочее — во внешнем приложении
                    startActivity(new Intent(Intent.ACTION_VIEW, uri));
                } catch (Exception ignored) { }
                return true;
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest req, WebResourceError err) {
                if (req.isForMainFrame()) {
                    view.loadDataWithBaseURL(null, OFFLINE_PAGE, "text/html", "utf-8", null);
                }
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                CookieManager.getInstance().flush();              // сохранить вход между запусками
            }
        });

        if (savedInstanceState != null) web.restoreState(savedInstanceState);
        else web.loadUrl(HOME);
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
