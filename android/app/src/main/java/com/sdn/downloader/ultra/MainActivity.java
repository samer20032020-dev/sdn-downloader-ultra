package com.sdn.downloader.ultra;

import android.Manifest;
import android.app.Activity;
import android.app.DownloadManager;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.ContentResolver;
import android.content.ContentUris;
import android.content.ContentValues;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.database.Cursor;
import android.media.MediaScannerConnection;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.os.Handler;
import android.os.Looper;
import android.provider.MediaStore;
import android.app.Dialog;
import android.graphics.Color;
import android.graphics.Typeface;
import android.provider.Settings;
import android.text.InputType;
import android.util.Log;
import android.view.Gravity;
import android.view.inputmethod.EditorInfo;
import android.webkit.CookieManager;
import android.webkit.JavascriptInterface;
import android.webkit.MimeTypeMap;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.view.View;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;

import androidx.core.app.NotificationCompat;
import androidx.core.content.FileProvider;
import androidx.core.view.WindowCompat;
import androidx.core.view.WindowInsetsControllerCompat;
import androidx.documentfile.provider.DocumentFile;

import com.getcapacitor.BridgeActivity;
import com.yausername.ffmpeg.FFmpeg;
import com.yausername.youtubedl_android.YoutubeDL;
import com.yausername.youtubedl_android.YoutubeDLException;
import com.yausername.youtubedl_android.YoutubeDLRequest;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.InetSocketAddress;
import java.net.Proxy;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.ScheduledFuture;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

import kotlin.Unit;
import kotlin.jvm.functions.Function3;

public class MainActivity extends BridgeActivity {
    private static final String TAG = "SDN";
    private static final int REQUEST_CODE_PICK_FOLDER = 9999;
    private static final int REQUEST_CODE_PICK_COOKIE = 9998;
    private static final int REQUEST_CODE_PERMISSIONS = 9997;
    private static final int REQUEST_CODE_PICK_BATCH = 9996;
    private static final long YTDLP_UPDATE_INTERVAL_MS = 24L * 60L * 60L * 1000L;
    private static final Pattern URL_PATTERN = Pattern.compile("https?://\\S+");
    private static final String PREFS_TREE_URI = "sdn_tree_uri";
    private static final String PREFS_SCHEDULED_TASKS = "sdn_scheduled_tasks_v1";
    private static final String PREFS_PENDING_UPDATE_INSTALL = "sdn_pending_update_install";
    private static final String PUBLIC_FOLDER_NAME = "SDN Downloader";
    private static final String EXTRA_INSTALL_UPDATE_PENDING = "sdn_install_pending_update";
    private static final String UPDATE_READY_CHANNEL_ID = "sdn_update_ready";
    private static final int UPDATE_READY_NOTIFICATION_ID = 4421;
    private static final Set<String> TRUSTED_UPDATE_HOSTS = new HashSet<>(java.util.Arrays.asList(
        "github.com",
        "www.github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
        "github-releases.githubusercontent.com"
    ));
    private static final String ANDROID_CHROME_UA =
        "Mozilla/5.0 (Linux; Android 13; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/134.0.0.0 Mobile Safari/537.36";

    private static final long INFO_JSON_CACHE_TTL_MS = 4L * 60L * 1000L;

    private static final class CachedInfoEntry {
        final File file;
        final long savedAtMs;
        final String cookiesKey;
        final String proxyKey;

        CachedInfoEntry(File file, long savedAtMs, String cookiesKey, String proxyKey) {
            this.file = file;
            this.savedAtMs = savedAtMs;
            this.cookiesKey = cookiesKey;
            this.proxyKey = proxyKey;
        }
    }

    private final Map<String, JSONObject> resolvedSourceCache = new ConcurrentHashMap<>();
    private final Map<String, CachedInfoEntry> infoJsonCache = new ConcurrentHashMap<>();
    private static final Map<String, String> activeProcessIds = new ConcurrentHashMap<>();
    private static final Set<String> cancelledTasks = Collections.newSetFromMap(new ConcurrentHashMap<>());
    private static final Set<String> enqueuedTasks = Collections.newSetFromMap(new ConcurrentHashMap<>());
    private final Map<String, ScheduledFuture<?>> scheduledFutures = new ConcurrentHashMap<>();

    private static final ExecutorService MEDIA_EXECUTOR = Executors.newFixedThreadPool(3);
    private final ExecutorService fetchExecutor = Executors.newFixedThreadPool(6);
    private static final ExecutorService UPDATE_EXECUTOR = Executors.newSingleThreadExecutor();
    private final ScheduledExecutorService schedulerExecutor = Executors.newScheduledThreadPool(1);
    private static final AtomicBoolean updateBusy = new AtomicBoolean(false);
    private static final AtomicInteger ACTIVE_DOWNLOAD_COUNT = new AtomicInteger(0);
    private static final AtomicInteger RUN_SEQ = new AtomicInteger(0);
    private volatile boolean appInForeground = false;
    private volatile boolean mediaEngineReady = false;
    private volatile boolean ffmpegReady = false;
    private volatile long lastNotifyAt = 0L;
    private String pendingSharedUrl = null;
    private boolean bridgeAttached = false;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        applySystemBarsTheme(true);
        handleIntent(getIntent());
        setupAndroidBridge();
        fetchExecutor.execute(() -> {
            if (initializeMediaEngine()) ensureFfmpegReady();
        });
        schedulerExecutor.schedule(() -> {
            if (!fetchExecutor.isShutdown()) fetchExecutor.execute(this::maybeUpdateYoutubeDL);
        }, 10, TimeUnit.SECONDS);
        restoreScheduledDownloads();
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        handleIntent(intent);
    }

    @Override
    public void onResume() {
        super.onResume();
        appInForeground = true;
        setupAndroidBridge();
        if (getPreferences(Context.MODE_PRIVATE).getBoolean(PREFS_PENDING_UPDATE_INSTALL, false)
            && (Build.VERSION.SDK_INT < 26 || getPackageManager().canRequestPackageInstalls())) {
            File pendingApk = getUpdateApkFile(getApplicationContext());
            getPreferences(Context.MODE_PRIVATE).edit().putBoolean(PREFS_PENDING_UPDATE_INSTALL, false).apply();
            if (pendingApk.isFile() && pendingApk.length() > 100_000L) {
                installApkFile(pendingApk);
            }
        }
    }

    @Override
    public void onPause() {
        appInForeground = false;
        super.onPause();
    }

    @Override
    public void onDestroy() {
        fetchExecutor.shutdownNow();
        if (ACTIVE_DOWNLOAD_COUNT.get() == 0 && scheduledFutures.isEmpty()) {
            schedulerExecutor.shutdownNow();
        }
        super.onDestroy();
    }

    private synchronized boolean initializeMediaEngine() {
        if (mediaEngineReady) return true;
        try {
            YoutubeDL.getInstance().init(this);
            mediaEngineReady = true;
            Log.i(TAG, "yt-dlp initialized");
            return true;
        } catch (YoutubeDLException exception) {
            Log.e(TAG, "Failed to initialize Android media engine", exception);
            return false;
        }
    }

    private synchronized void ensureFfmpegReady() {
        if (ffmpegReady) return;
        try {
            FFmpeg.getInstance().init(this);
            ffmpegReady = true;
            Log.i(TAG, "FFmpeg initialized");
        } catch (Exception exception) {
            Log.w(TAG, "FFmpeg init failed", exception);
        }
    }

    private void maybeUpdateYoutubeDL() {
        try {
            long lastChecked = getPreferences(Context.MODE_PRIVATE).getLong("yt_dlp_checked_at", 0L);
            long now = System.currentTimeMillis();
            if (now - lastChecked < YTDLP_UPDATE_INTERVAL_MS) {
                return;
            }
            getPreferences(Context.MODE_PRIVATE).edit().putLong("yt_dlp_checked_at", now).apply();
            YoutubeDL.getInstance().updateYoutubeDL(this, YoutubeDL.UpdateChannel._STABLE);
            Log.i(TAG, "yt-dlp update check completed");
        } catch (Exception exception) {
            Log.w(TAG, "yt-dlp update check skipped", exception);
        }
    }

    private void applySystemBarsTheme(boolean isDark) {
        runOnUiThread(() -> {
            try {
                if (getWindow() == null) return;
                int bgColor = isDark ? Color.parseColor("#07090E") : Color.parseColor("#F2F4F8");
                getWindow().setStatusBarColor(bgColor);
                getWindow().setNavigationBarColor(bgColor);
                View decor = getWindow().getDecorView();
                WindowInsetsControllerCompat controller = WindowCompat.getInsetsController(getWindow(), decor);
                if (controller != null) {
                    controller.setAppearanceLightStatusBars(!isDark);
                    controller.setAppearanceLightNavigationBars(!isDark);
                }
                if (bridge != null && bridge.getWebView() != null) {
                    bridge.getWebView().setBackgroundColor(bgColor);
                }
            } catch (Exception e) {
                Log.d(TAG, "applySystemBarsTheme skipped", e);
            }
        });
    }

    private void setupAndroidBridge() {
        runOnUiThread(() -> {
            if (!bridgeAttached && bridge != null && bridge.getWebView() != null) {
                bridge.getWebView().setBackgroundColor(Color.parseColor("#07090E"));
                bridge.getWebView().getSettings().setAllowFileAccess(false);
                bridge.getWebView().getSettings().setAllowContentAccess(true);
                bridge.getWebView().addJavascriptInterface(new AndroidBridge(), "androidInterface");
                bridgeAttached = true;
            }
        });
    }

    public class AndroidBridge {
        @JavascriptInterface
        public void setSystemBarsTheme(boolean isDark) {
            applySystemBarsTheme(isDark);
        }

        @JavascriptInterface
        public void pickFolder() {
            runOnUiThread(() -> {
                try {
                    Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT_TREE);
                    intent.addFlags(
                        Intent.FLAG_GRANT_READ_URI_PERMISSION
                            | Intent.FLAG_GRANT_WRITE_URI_PERMISSION
                            | Intent.FLAG_GRANT_PERSISTABLE_URI_PERMISSION
                    );
                    startActivityForResult(intent, REQUEST_CODE_PICK_FOLDER);
                } catch (Exception exception) {
                    Log.w(TAG, "Folder picker failed", exception);
                }
            });
        }

        @JavascriptInterface
        public void pickCookieFile() {
            runOnUiThread(() -> {
                try {
                    Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT);
                    intent.addCategory(Intent.CATEGORY_OPENABLE);
                    intent.setType("*/*");
                    startActivityForResult(intent, REQUEST_CODE_PICK_COOKIE);
                } catch (Exception exception) {
                    Log.w(TAG, "Cookie picker failed", exception);
                }
            });
        }

        @JavascriptInterface
        public String getSharedUrl() {
            String url = pendingSharedUrl;
            pendingSharedUrl = null;
            return url != null ? url : "";
        }

        @JavascriptInterface
        public void pickBatchTxtFile() {
            runOnUiThread(() -> {
                try {
                    Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT);
                    intent.addCategory(Intent.CATEGORY_OPENABLE);
                    intent.setType("text/*");
                    startActivityForResult(intent, REQUEST_CODE_PICK_BATCH);
                } catch (Exception exception) {
                    Log.w(TAG, "Batch txt picker failed", exception);
                }
            });
        }

        @JavascriptInterface
        public String readClipboardUrl() {
            final AtomicReference<String> res = new AtomicReference<>("");
            final CountDownLatch latch = new CountDownLatch(1);
            runOnUiThread(() -> {
                try {
                    ClipboardManager cm = (ClipboardManager) getSystemService(Context.CLIPBOARD_SERVICE);
                    if (cm != null && cm.hasPrimaryClip()) {
                        ClipData clip = cm.getPrimaryClip();
                        if (clip != null && clip.getItemCount() > 0 && clip.getItemAt(0).getText() != null) {
                            String txt = clip.getItemAt(0).getText().toString();
                            String extracted = extractUrl(txt);
                            if (extracted != null) res.set(extracted);
                        }
                    }
                } catch (Exception ignored) {
                } finally {
                    latch.countDown();
                }
            });
            try { latch.await(400, TimeUnit.MILLISECONDS); } catch (InterruptedException ignored) {}
            return res.get();
        }

        @JavascriptInterface
        public boolean openMediaFile(String path) {
            try {
                Uri uri = resolveSafeMediaUri(path);
                if (uri == null) return false;
                Intent intent = new Intent(Intent.ACTION_VIEW);
                String mime = resolveMimeTypeForPath(path);
                intent.setDataAndType(uri, mime);
                intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_ACTIVITY_NEW_TASK);
                startActivity(Intent.createChooser(intent, "فتح الملف عبر"));
                return true;
            } catch (Exception e) {
                Log.w(TAG, "openMediaFile failed", e);
                return false;
            }
        }

        @JavascriptInterface
        public boolean shareMediaFile(String path) {
            try {
                Uri uri = resolveSafeMediaUri(path);
                if (uri == null) return false;
                Intent share = new Intent(Intent.ACTION_SEND);
                share.setType(resolveMimeTypeForPath(path));
                share.putExtra(Intent.EXTRA_STREAM, uri);
                share.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_ACTIVITY_NEW_TASK);
                startActivity(Intent.createChooser(share, "مشاركة الملف"));
                return true;
            } catch (Exception e) {
                Log.w(TAG, "shareMediaFile failed", e);
                return false;
            }
        }

        @JavascriptInterface
        public boolean fetchMediaInfo(String url) {
            return fetchMediaInfoEx(url, "none", "");
        }

        @JavascriptInterface
        public boolean fetchMediaInfoEx(String url, String cookies, String proxy) {
            String norm = normalizeInputUrl(url);
            if (!isValidWebUrl(norm)) return false;
            fetchExecutor.execute(() -> fetchMediaInfoInternal(norm, cookies, proxy));
            return true;
        }

        @JavascriptInterface
        public boolean downloadMedia(String url, String optionJson) {
            String norm = normalizeInputUrl(url);
            if (!isValidWebUrl(norm)) return false;
            requestRuntimePermissions();
            enqueueMediaTask(norm, optionJson, extractTaskId(optionJson));
            return true;
        }

        @JavascriptInterface
        public int downloadMediaBatch(String itemsJson) {
            if (itemsJson == null || itemsJson.trim().isEmpty()) return 0;
            requestRuntimePermissions();
            int count = 0;
            try {
                JSONArray arr = new JSONArray(itemsJson);
                for (int i = 0; i < arr.length(); i++) {
                    JSONObject item = arr.optJSONObject(i);
                    if (item == null) continue;
                    String norm = normalizeInputUrl(item.optString("url", ""));
                    if (!isValidWebUrl(norm)) continue;
                    String optStr = item.has("optionJson") ? item.optString("optionJson", "{}") : "";
                    if (optStr.isEmpty() && item.has("option")) {
                        JSONObject optObj = item.optJSONObject("option");
                        if (optObj != null) optStr = optObj.toString();
                    }
                    if (optStr.isEmpty()) optStr = "{}";
                    enqueueMediaTask(norm, optStr, extractTaskId(optStr));
                    count++;
                }
            } catch (Exception e) {
                Log.w(TAG, "downloadMediaBatch failed", e);
            }
            return count;
        }

        @JavascriptInterface
        public boolean cancelDownloadTask(String taskId) {
            try {
                if (taskId != null && !taskId.isEmpty()) {
                    cancelledTasks.add(taskId);
                    String pid = activeProcessIds.get(taskId);
                    if (pid != null && !pid.isEmpty()) {
                        YoutubeDL.getInstance().destroyProcessById(pid);
                    }
                    return true;
                }
            } catch (Exception ignored) {}
            return false;
        }

        @JavascriptInterface
        public boolean cancelDownload() {
            boolean any = false;
            try {
                for (String tid : enqueuedTasks) {
                    if (tid != null && !tid.isEmpty()) {
                        cancelledTasks.add(tid);
                        any = true;
                    }
                }
                for (Map.Entry<String, String> e : activeProcessIds.entrySet()) {
                    cancelledTasks.add(e.getKey());
                    try {
                        YoutubeDL.getInstance().destroyProcessById(e.getValue());
                        any = true;
                    } catch (Exception ignored) {}
                }
            } catch (Exception exception) {
                Log.w(TAG, "Cancel failed", exception);
            }
            return any;
        }

        @JavascriptInterface
        public boolean scheduleDownload(String taskId, String url, String optionJson, long triggerAtMs) {
            String norm = normalizeInputUrl(url);
            if (!isValidWebUrl(norm)) return false;
            try {
                JSONArray arr = loadScheduledTasksJson();
                JSONArray next = new JSONArray();
                for (int i = 0; i < arr.length(); i++) {
                    JSONObject item = arr.optJSONObject(i);
                    if (item != null && !taskId.equals(item.optString("task_id"))) next.put(item);
                }
                JSONObject entry = new JSONObject();
                entry.put("task_id", taskId);
                entry.put("url", norm);
                entry.put("option_json", optionJson == null ? "{}" : optionJson);
                entry.put("trigger_at_ms", triggerAtMs);
                next.put(entry);
                saveScheduledTasksJson(next);
                scheduleTaskTimer(taskId, norm, optionJson, triggerAtMs);
                return true;
            } catch (Exception e) {
                Log.w(TAG, "scheduleDownload failed", e);
                return false;
            }
        }

        @JavascriptInterface
        public boolean cancelScheduledDownload(String taskId) {
            try {
                ScheduledFuture<?> fut = scheduledFutures.remove(taskId);
                if (fut != null) fut.cancel(false);
                JSONArray arr = loadScheduledTasksJson();
                JSONArray next = new JSONArray();
                for (int i = 0; i < arr.length(); i++) {
                    JSONObject item = arr.optJSONObject(i);
                    if (item != null && !taskId.equals(item.optString("task_id"))) next.put(item);
                }
                saveScheduledTasksJson(next);
                return true;
            } catch (Exception ignored) {
                return false;
            }
        }

        @JavascriptInterface
        public void openInAppBrowser(String startUrl) {
            showYouTubeBrowserDialog(startUrl);
        }

        @JavascriptInterface
        public String listAudioFiles() {
            return buildAudioLibraryJson().toString();
        }

        @JavascriptInterface
        public String listVideoFiles() {
            return buildVideoLibraryJson().toString();
        }

        @JavascriptInterface
        public boolean deleteFile(String path) {
            try {
                if (path == null || path.trim().isEmpty()) return false;
                if (path.startsWith("content://")) {
                    Uri uri = Uri.parse(path);
                    if (!isAllowedMediaUri(uri)) return false;
                    return getContentResolver().delete(uri, null, null) > 0;
                }
                File file = path.startsWith("file://") ? new File(Uri.parse(path).getPath()) : new File(path);
                if (!isAllowedMediaFile(file)) return false;
                boolean deleted = file.isFile() && file.delete();
                if (deleted) {
                    MediaScannerConnection.scanFile(
                        MainActivity.this,
                        new String[]{file.getAbsolutePath()},
                        null,
                        null
                    );
                }
                return deleted;
            } catch (Exception exception) {
                Log.w(TAG, "deleteFile failed", exception);
                return false;
            }
        }

        @JavascriptInterface
        public boolean isYouTubeLoggedIn() {
            File sessionFile = getYouTubeSessionCookieFile();
            if (sessionFile.isFile() && sessionFile.length() > 20) {
                try {
                    byte[] data = new byte[(int) Math.min(sessionFile.length(), 131072L)];
                    try (FileInputStream fis = new FileInputStream(sessionFile)) {
                        int read = fis.read(data);
                        if (read > 0) {
                            String content = new String(data, 0, read, StandardCharsets.UTF_8);
                            if (hasYouTubeAuthCookie(content)) {
                                return true;
                            }
                        }
                    }
                } catch (Exception ignored) {
                }
            }
            try {
                String cookies = CookieManager.getInstance().getCookie("https://www.youtube.com");
                if (cookies != null && hasYouTubeAuthCookie(cookies)) {
                    saveAndroidYouTubeCookies(cookies);
                    return true;
                }
            } catch (Exception ignored) {
            }
            return false;
        }

        @JavascriptInterface
        public boolean logoutYouTube() {
            try {
                File sessionFile = getYouTubeSessionCookieFile();
                if (sessionFile.isFile()) sessionFile.delete();
                File browserFile = getBrowserCookieFile();
                if (browserFile.isFile()) browserFile.delete();
                runOnUiThread(() -> {
                    CookieManager.getInstance().removeAllCookies(null);
                    CookieManager.getInstance().flush();
                });
                return true;
            } catch (Exception e) {
                return false;
            }
        }

        @JavascriptInterface
        public void startYouTubeLogin() {
            showYouTubeLoginDialog();
        }

        @JavascriptInterface
        public void openYouTubeBrowser(String startUrl) {
            showYouTubeBrowserDialog(startUrl);
        }

        @JavascriptInterface
        public void openDownloads() {
            runOnUiThread(() -> {
                try {
                    Intent intent = new Intent(Intent.ACTION_VIEW);
                    intent.setDataAndType(
                        Uri.parse("content://com.android.externalstorage.documents/root/primary"),
                        "resource/folder"
                    );
                    intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                    startActivity(intent);
                } catch (Exception exception) {
                    try {
                        Intent fallback = new Intent(DownloadManager.ACTION_VIEW_DOWNLOADS);
                        fallback.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                        startActivity(fallback);
                    } catch (Exception inner) {
                        Toast.makeText(MainActivity.this, "تعذر فتح مدير الملفات", Toast.LENGTH_SHORT).show();
                    }
                }
            });
        }

        @JavascriptInterface
        public boolean downloadUpdate(String url, String sha256) {
            if (!isTrustedUpdateUrl(url)) return false;
            requestRuntimePermissions();
            if (!updateBusy.compareAndSet(false, true)) {
                return true;
            }
            downloadUpdateInternal(url.trim(), sha256 == null ? "" : sha256.trim());
            return true;
        }

        @JavascriptInterface
        public boolean downloadFile(String url, String fileName, String mimeType, String subDir) {
            String destination = Environment.DIRECTORY_DOWNLOADS;
            if ("Movies".equalsIgnoreCase(subDir)) destination = Environment.DIRECTORY_MOVIES;
            else if ("Music".equalsIgnoreCase(subDir)) destination = Environment.DIRECTORY_MUSIC;
            else if ("DCIM".equalsIgnoreCase(subDir)) destination = Environment.DIRECTORY_DCIM;
            return downloadWithSystemManager(url, fileName, mimeType, destination);
        }
    }

    private boolean downloadWithSystemManager(String url, String fileName, String mimeType, String destination) {
        try {
            if (!isValidWebUrl(url)) return false;
            String safeName = sanitizeFileName(
                fileName == null || fileName.trim().isEmpty() ? "SDN_Media" : fileName
            );
            DownloadManager.Request request = new DownloadManager.Request(Uri.parse(url));
            request.setTitle(safeName);
            request.setDescription("تحميل عبر SDN Downloader Ultra");
            request.setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED);
            request.setDestinationInExternalPublicDir(destination, safeName);
            if (mimeType != null && !mimeType.isEmpty()) request.setMimeType(mimeType);

            DownloadManager manager = (DownloadManager) getSystemService(Context.DOWNLOAD_SERVICE);
            if (manager == null) return false;
            manager.enqueue(request);
            runOnUiThread(
                () -> Toast.makeText(
                    MainActivity.this,
                    "⚡ بدأ التحميل في الخلفية: " + safeName,
                    Toast.LENGTH_SHORT
                ).show()
            );
            return true;
        } catch (Exception exception) {
            Log.e(TAG, "System download failed", exception);
            return false;
        }
    }

    private String normalizeInputUrl(String rawUrl) {
        if (rawUrl == null) return "";
        String cleaned = rawUrl.replaceAll("[\\u200b-\\u200f\\u202a-\\u202e\\ufeff\\u2066-\\u2069]", "").trim();
        if (cleaned.isEmpty()) return "";
        Matcher m = URL_PATTERN.matcher(cleaned);
        if (m.find()) {
            return m.group().replaceAll("[.,;!?'\")>\\]]+$", "");
        }
        if (cleaned.startsWith("//")) return "https:" + cleaned;
        if (!cleaned.matches("^[a-zA-Z][a-zA-Z0-9+.-]*://.*")
            && cleaned.matches("^(?:localhost|(?:[a-zA-Z0-9-]+\\.)+[a-zA-Z]{2,}|\\d{1,3}(?:\\.\\d{1,3}){3})(?::\\d+)?(?:[/?#].*)?$")) {
            return "https://" + cleaned;
        }
        return cleaned;
    }

    private boolean isYouTubeUrl(String url) {
        if (url == null) return false;
        try {
            Uri uri = Uri.parse(url);
            String host = uri.getHost() != null ? uri.getHost().toLowerCase(Locale.ROOT) : "";
            return "youtu.be".equals(host) || "www.youtu.be".equals(host) || host.endsWith("youtube.com");
        } catch (Exception ignored) {
            return false;
        }
    }

    private String cleanMediaUrl(String rawUrl) {
        String url = normalizeInputUrl(rawUrl);
        if (url.isEmpty()) return "";
        try {
            Uri uri = Uri.parse(url);
            String host = uri.getHost() != null ? uri.getHost().toLowerCase(Locale.ROOT) : "";
            boolean isYouTube = "youtu.be".equals(host) || "www.youtu.be".equals(host)
                || host.endsWith("youtube.com");
            if (!isYouTube) return url;

            String playlistId = uri.getQueryParameter("list");
            String videoId = uri.getQueryParameter("v");
            if (videoId == null || videoId.isEmpty()) {
                if ("youtu.be".equals(host) || "www.youtu.be".equals(host)) {
                    String path = uri.getPath();
                    if (path != null) {
                        path = path.replaceAll("^/+", "");
                        int slash = path.indexOf('/');
                        videoId = slash > 0 ? path.substring(0, slash) : path;
                    }
                } else if (uri.getPath() != null && uri.getPath().startsWith("/shorts/")) {
                    String[] parts = uri.getPath().split("/shorts/")[1].split("/");
                    videoId = parts.length > 0 ? parts[0] : "";
                } else if (uri.getPath() != null && uri.getPath().startsWith("/embed/")) {
                    String[] parts = uri.getPath().split("/embed/")[1].split("/");
                    videoId = parts.length > 0 ? parts[0] : "";
                }
            }

            if (playlistId != null && !playlistId.isEmpty()) {
                String upper = playlistId.toUpperCase(Locale.ROOT);
                boolean isUnviewable = upper.startsWith("RD") || upper.startsWith("UL")
                    || upper.startsWith("PU") || "WL".equals(upper) || "LL".equals(upper) || "LM".equals(upper);
                if (isUnviewable) {
                    if (videoId == null || videoId.isEmpty()) {
                        Matcher m = Pattern.compile("^RD(?:MM|AMVM)?([a-zA-Z0-9_-]{11})$", Pattern.CASE_INSENSITIVE).matcher(playlistId);
                        if (m.find()) videoId = m.group(1);
                    }
                    if (videoId != null && !videoId.isEmpty()) {
                        return "https://www.youtube.com/watch?v=" + videoId + "&list=" + playlistId;
                    }
                }
            }
        } catch (Exception ignored) {
        }
        return url;
    }

    private boolean isMajorPlatformAndroid(String url) {
        if (url == null) return false;
        String low = url.toLowerCase(Locale.ROOT);
        return low.matches("^https?://(?:[^/]+\\.)?(?:youtube\\.com|youtu\\.be|tiktok\\.com|instagram\\.com|facebook\\.com|fb\\.watch|twitter\\.com|x\\.com|soundcloud\\.com|vimeo\\.com|twitch\\.tv|reddit\\.com|dailymotion\\.com|snapchat\\.com|pinterest\\.com|threads\\.net|pornhub\\.com|xvideos\\.com|xnxx\\.com|xhamster\\.com|vk\\.com|bilibili\\.com)(?:/.*|\\?.*|$)");
    }

    private boolean isDirectMediaOrFileUrl(String url) {
        if (url == null) return false;
        try {
            String path = Uri.parse(url).getPath();
            if (path == null) return false;
            return path.toLowerCase(Locale.ROOT).matches(".*\\.(mp4|m4v|mov|webm|mkv|avi|flv|mp3|m4a|aac|flac|ogg|opus|wav|m3u8|mpd|zip|rar|7z|pdf|apk|exe|docx?|xlsx?|pptx?|jpg|jpeg|png|webp|gif|avif|bmp|svg)$");
        } catch (Exception ignored) {
            return false;
        }
    }

    private String fullErrorChain(Throwable t) {
        StringBuilder sb = new StringBuilder();
        Throwable cur = t;
        int depth = 0;
        while (cur != null && depth++ < 8) {
            String m = cur.getMessage();
            if (m != null && !m.trim().isEmpty()) {
                if (sb.length() > 0) sb.append(" | ");
                sb.append(m.trim());
            } else {
                if (sb.length() > 0) sb.append(" | ");
                sb.append(cur.getClass().getSimpleName());
            }
            cur = cur.getCause();
        }
        return sb.toString();
    }

    private boolean isIspNetworkBlock(Throwable t, String proxy) {
        if (proxy != null && !proxy.trim().isEmpty()) return false;
        String lower = fullErrorChain(t).toLowerCase(Locale.ROOT);
        return lower.contains("10054")
            || lower.contains("forcibly closed")
            || lower.contains("econnreset")
            || lower.contains("connection reset")
            || lower.contains("unknownhost")
            || lower.contains("unable to resolve host")
            || lower.contains("getaddrinfo failed")
            || lower.contains("handshake operation timed out")
            || lower.contains("sslhandshakeexception")
            || lower.contains("ssl connect error")
            || lower.contains("curl: (28)")
            || lower.contains("curl: (35)")
            || lower.contains("curl: (56)")
            || (lower.contains("handshake") && lower.contains("timed out"));
    }

    private String inferExtFromMime(String ct, String existingExt) {
        String cleanCt = ct == null ? "" : ct.split(";", 2)[0].trim().toLowerCase(Locale.ROOT);
        if (cleanCt.equals("image/jpeg") || cleanCt.equals("image/jpg")) return "jpg";
        if (cleanCt.equals("image/png")) return "png";
        if (cleanCt.equals("image/webp")) return "webp";
        if (cleanCt.equals("image/gif")) return "gif";
        if (cleanCt.equals("image/bmp")) return "bmp";
        if (cleanCt.equals("image/avif")) return "avif";
        if (cleanCt.equals("image/svg+xml")) return "svg";
        if (cleanCt.equals("application/pdf")) return "pdf";
        if (cleanCt.equals("application/zip") || cleanCt.equals("application/x-zip-compressed")) return "zip";
        if (cleanCt.equals("application/vnd.android.package-archive")) return "apk";
        if (cleanCt.startsWith("image/")) {
            String sub = cleanCt.substring(6).split("\\+", 2)[0].trim();
            if (sub.matches("[a-z0-9]{2,5}")) return sub;
        }
        return (existingExt == null || existingExt.isEmpty()) ? "" : existingExt;
    }

    private boolean looksLikeDirectDownloadableStream(String url) {
        if (url == null) return false;
        try {
            String path = Uri.parse(url).getPath();
            if (path == null) return false;
            return path.toLowerCase(Locale.ROOT).matches(".*\\.(mp4|m4v|mov|webm|mkv|avi|flv|mp3|m4a|aac|flac|ogg|opus|wav|zip|rar|7z|pdf|apk)$");
        } catch (Exception ignored) {
            return false;
        }
    }

    private boolean isDirectHttpStreamEligible(String activeUrl, JSONObject option, boolean isAudio, boolean isPlaylist) {
        if (isAudio || isPlaylist || isYouTubeUrl(activeUrl)) return false;
        if (!looksLikeDirectDownloadableStream(activeUrl)) return false;
        if (!option.optString("trim_start", "").trim().isEmpty() || !option.optString("trim_end", "").trim().isEmpty()) return false;
        if (option.optBoolean("sponsorblock", false) || option.optBoolean("split_chapters", false)) return false;
        if (option.optBoolean("download_subtitles", false) || option.optBoolean("embed_thumbnail", false)) return false;
        if (!option.optString("custom_args", "").trim().isEmpty() || !option.optString("filename_template", "").trim().isEmpty()) return false;
        return true;
    }

    private void cacheInfoJson(String sourceUrl, String jsonText, JSONObject parsed, JSONObject probeOptions) {
        try {
            if (parsed.has("entries") || parsed.optBoolean("is_live", false)) return;
            if (!parsed.has("formats") && !parsed.has("url")) return;
            File cacheDir = new File(getCacheDir(), "info_cache");
            if (!cacheDir.exists() && !cacheDir.mkdirs()) return;
            if (infoJsonCache.size() > 20) {
                long now = System.currentTimeMillis();
                for (Map.Entry<String, CachedInfoEntry> e : infoJsonCache.entrySet()) {
                    if (now - e.getValue().savedAtMs > INFO_JSON_CACHE_TTL_MS) {
                        if (e.getValue().file.exists()) e.getValue().file.delete();
                        infoJsonCache.remove(e.getKey());
                    }
                }
            }
            String ck = probeOptions != null ? probeOptions.optString("cookies", "none") : "none";
            String pk = probeOptions != null ? probeOptions.optString("proxy", "") : "";
            String cacheKey = sourceUrl + "|" + ck + "|" + pk;
            String fileName = toHex(MessageDigest.getInstance("SHA-256").digest(cacheKey.getBytes(StandardCharsets.UTF_8))).substring(0, 24) + ".json";
            File infoFile = new File(cacheDir, fileName);
            try (FileOutputStream fos = new FileOutputStream(infoFile)) {
                fos.write(jsonText.getBytes(StandardCharsets.UTF_8));
            }
            infoJsonCache.put(sourceUrl, new CachedInfoEntry(infoFile, System.currentTimeMillis(), ck, pk));
        } catch (Exception ignored) {
        }
    }

    private File getCachedInfoJsonFile(String sourceUrl, JSONObject option, boolean isPlaylist) {
        if (isPlaylist) return null;
        if (!option.optString("po_token", "").trim().isEmpty() || !option.optString("yt_player_client", "").trim().isEmpty()) {
            return null;
        }
        CachedInfoEntry entry = infoJsonCache.get(sourceUrl);
        if (entry == null || !entry.file.isFile()) return null;
        if (System.currentTimeMillis() - entry.savedAtMs > INFO_JSON_CACHE_TTL_MS) {
            infoJsonCache.remove(sourceUrl);
            entry.file.delete();
            return null;
        }
        String ck = option.optString("cookies", "none");
        String pk = option.optString("proxy", "");
        if (!entry.cookiesKey.equals(ck) || !entry.proxyKey.equals(pk)) return null;
        return entry.file;
    }

    private void fetchMediaInfoInternal(String url, String cookies, String proxy) {
        JSONObject response = new JSONObject();
        String targetUrl = cleanMediaUrl(url);
        try {
            if (!initializeMediaEngine()) throw new Exception("تعذر تهيئة محرك الوسائط.");
            JSONObject probeOptions = new JSONObject();
            probeOptions.put("cookies", cookies == null ? "none" : cookies);
            probeOptions.put("proxy", proxy == null ? "" : proxy);

            JSONObject resolvedData = null;
            Exception primaryFailure = null;
            boolean isDirectExt = isDirectMediaOrFileUrl(targetUrl);
            boolean isMajor = isMajorPlatformAndroid(targetUrl);

            if (isDirectExt) {
                resolvedData = probeUniversalAndroid(targetUrl, probeOptions, proxy, null, 0);
                if (resolvedData == null) {
                    try {
                        resolvedData = runYtdlpInfo(targetUrl, probeOptions, null, null, null);
                    } catch (Exception firstErr) {
                        primaryFailure = firstErr;
                    }
                }
            } else if (isMajor) {
                try {
                    resolvedData = runYtdlpInfo(targetUrl, probeOptions, null, null, null);
                } catch (Exception firstErr) {
                    primaryFailure = firstErr;
                }
                if (resolvedData == null && primaryFailure != null && isIspNetworkBlock(primaryFailure, proxy)) {
                    throw primaryFailure;
                }
                if (resolvedData == null && !isYouTubeUrl(targetUrl)) {
                    resolvedData = probeUniversalAndroid(targetUrl, probeOptions, proxy, null, 0);
                    if (resolvedData == null) {
                        resolvedData = sniffMediaViaAndroidWebView(targetUrl);
                    }
                }
            } else {
                final String infoPid = "probe-" + System.nanoTime();
                Future<JSONObject> universalFuture = fetchExecutor.submit(
                    () -> probeUniversalAndroid(targetUrl, probeOptions, proxy, null, 0)
                );
                Future<JSONObject> ytdlpFuture = fetchExecutor.submit(
                    () -> runYtdlpInfo(targetUrl, probeOptions, null, null, infoPid)
                );
                long deadline = System.currentTimeMillis() + 8000L;
                JSONObject fastUniversal = null;
                boolean ytdlpDone = false;
                while (System.currentTimeMillis() < deadline) {
                    if (ytdlpFuture.isDone()) {
                        ytdlpDone = true;
                        try {
                            resolvedData = ytdlpFuture.get();
                        } catch (Exception firstErr) {
                            primaryFailure = firstErr;
                        }
                        if (resolvedData != null) {
                            universalFuture.cancel(true);
                            break;
                        }
                    }
                    if (universalFuture.isDone() && fastUniversal == null) {
                        try {
                            fastUniversal = universalFuture.get();
                        } catch (Exception ignored) {
                        }
                        if (fastUniversal != null) {
                            // Give yt-dlp up to 1.2s in case a dedicated extractor is finishing with multi-quality data
                            try {
                                resolvedData = ytdlpFuture.get(1200, TimeUnit.MILLISECONDS);
                            } catch (TimeoutException te) {
                                try { YoutubeDL.getInstance().destroyProcessById(infoPid); } catch (Exception ignored) {}
                                ytdlpFuture.cancel(true);
                                resolvedData = fastUniversal;
                            } catch (Exception firstErr) {
                                primaryFailure = firstErr;
                                resolvedData = fastUniversal;
                            }
                            break;
                        }
                    }
                    if (ytdlpDone && universalFuture.isDone()) break;
                    Thread.sleep(60);
                }
                if (resolvedData == null) {
                    if (fastUniversal != null) {
                        resolvedData = fastUniversal;
                    } else if (universalFuture.isDone()) {
                        try { resolvedData = universalFuture.get(); } catch (Exception ignored) {}
                    } else {
                        try { resolvedData = universalFuture.get(3000, TimeUnit.MILLISECONDS); } catch (Exception ignored) {}
                    }
                }
                if (resolvedData == null && !ytdlpFuture.isDone()) {
                    try { resolvedData = ytdlpFuture.get(4000, TimeUnit.MILLISECONDS); } catch (Exception firstErr) { primaryFailure = firstErr; }
                }
                if (resolvedData == null) {
                    try { YoutubeDL.getInstance().destroyProcessById(infoPid); } catch (Exception ignored) {}
                    resolvedData = sniffMediaViaAndroidWebView(targetUrl);
                }
            }

            if (resolvedData == null) {
                if (primaryFailure != null) throw primaryFailure;
                throw new Exception("لم تُرجع المنصة معلومات قابلة للقراءة.");
            }
            response.put("data", resolvedData);
            response.put("source_url", targetUrl);
        } catch (Exception exception) {
            Log.e(TAG, "Android media info failed", exception);
            try {
                response.put("error", cleanAndroidError(exception));
                response.put("source_url", targetUrl);
            } catch (Exception ignored) {
            }
        }
        dispatchJsonStringCallback("onAndroidMediaInfo", response);
    }

    private JSONObject runYtdlpInfo(
        String url,
        JSONObject probeOptions,
        String referer,
        String cookieHeader,
        String processId
    ) throws Exception {
        boolean isMajor = isMajorPlatformAndroid(url);
        YoutubeDLRequest request = new YoutubeDLRequest(url);
        request.addOption("--dump-single-json");
        request.addOption("--flat-playlist");
        request.addOption("--skip-download");
        request.addOption("--no-warnings");
        request.addOption("--socket-timeout", isMajor ? "6" : "4");
        request.addOption("--retries", isMajor ? "1" : "0");
        if (!isMajor) {
            request.addOption("--extractor-retries", "0");
            request.addOption("--no-playlist");
        }
        if (url.matches("(?i).*([?&]list=(?:RD|UL|PU)[^&]*).*")) {
            request.addOption("--playlist-end", 50);
        }
        if (referer != null && !referer.isEmpty()) {
            request.addOption("--user-agent", ANDROID_CHROME_UA);
            request.addOption("--referer", referer);
        }
        if (cookieHeader != null && !cookieHeader.isEmpty()) {
            request.addOption("--add-header", "Cookie:" + cookieHeader);
        }
        applyAccessOptions(request, probeOptions, url);
        String output = (processId != null && !processId.isEmpty())
            ? YoutubeDL.getInstance().execute(request, processId, null).getOut()
            : YoutubeDL.getInstance().execute(request).getOut();
        String jsonText = extractJsonObject(output);
        if (jsonText.isEmpty()) return null;
        JSONObject parsed = new JSONObject(jsonText);
        if (referer == null && cookieHeader == null) {
            cacheInfoJson(url, jsonText, parsed, probeOptions);
        }
        return parsed;
    }

    private Proxy buildJavaProxy(String proxyStr) {
        if (proxyStr == null || proxyStr.trim().isEmpty()) return Proxy.NO_PROXY;
        try {
            Uri uri = Uri.parse(proxyStr.trim());
            String host = uri.getHost();
            int port = uri.getPort();
            if (host != null && port > 0) {
                Proxy.Type type = "socks".equalsIgnoreCase(uri.getScheme())
                    || "socks5".equalsIgnoreCase(uri.getScheme())
                    ? Proxy.Type.SOCKS : Proxy.Type.HTTP;
                return new Proxy(type, new InetSocketAddress(host, port));
            }
        } catch (Exception ignored) {
        }
        return Proxy.NO_PROXY;
    }

    private JSONObject fetchHttpResilientAndroid(String startUrl, String proxyStr, String referer) {
        Proxy javaProxy = buildJavaProxy(proxyStr);
        List<String> candidates = new ArrayList<>();
        candidates.add(startUrl);
        try {
            Uri u = Uri.parse(startUrl);
            String host = u.getHost() == null ? "" : u.getHost();
            String altHost = host.toLowerCase(Locale.ROOT).startsWith("www.") ? host.substring(4) : "www." + host;
            String scheme = u.getScheme() == null ? "https" : u.getScheme();
            String path = u.getPath() == null || u.getPath().isEmpty() ? "/" : u.getPath();
            String altPath = path.endsWith("/") && path.length() > 1 ? path.substring(0, path.length() - 1) : path + "/";
            if (!host.isEmpty()) {
                String q = u.getQuery() != null ? "?" + u.getQuery() : "";
                candidates.add(scheme + "://" + altHost + path + q);
                candidates.add(scheme + "://" + host + altPath + q);
            }
        } catch (Exception ignored) {
        }

        for (String initial : candidates) {
            String current = initial;
            String curRef = referer;
            Set<String> visited = new HashSet<>();
            Map<String, String> cookiesMap = new HashMap<>();
            String cookieHost = "";
            boolean looped = false;

            for (int hop = 0; hop < 6; hop++) {
                if (visited.contains(current)) {
                    looped = true;
                    break;
                }
                visited.add(current);
                HttpURLConnection conn = null;
                try {
                    URL urlObj = new URL(current);
                    String thisHost = urlObj.getHost() == null ? "" : urlObj.getHost().toLowerCase(Locale.ROOT);
                    if (!cookieHost.isEmpty() && !cookieHost.equals(thisHost)) {
                        cookiesMap.clear();
                    }
                    cookieHost = thisHost;
                    conn = (HttpURLConnection) (javaProxy == Proxy.NO_PROXY
                        ? urlObj.openConnection() : urlObj.openConnection(javaProxy));
                    conn.setInstanceFollowRedirects(false);
                    conn.setConnectTimeout(3500);
                    conn.setReadTimeout(3500);
                    conn.setRequestProperty("User-Agent", ANDROID_CHROME_UA);
                    conn.setRequestProperty("Accept", "text/html,application/xhtml+xml,application/xml;q=0.9,video/*,audio/*,*/*;q=0.8");
                    conn.setRequestProperty("Accept-Language", "ar,en-US;q=0.9,en;q=0.8");
                    if (curRef != null && !curRef.isEmpty()) conn.setRequestProperty("Referer", curRef);
                    if (!cookiesMap.isEmpty()) {
                        StringBuilder cb = new StringBuilder();
                        for (Map.Entry<String, String> e : cookiesMap.entrySet()) {
                            if (cb.length() > 0) cb.append("; ");
                            cb.append(e.getKey()).append("=").append(e.getValue());
                        }
                        conn.setRequestProperty("Cookie", cb.toString());
                    }

                    int code = conn.getResponseCode();
                    List<String> setCookies = conn.getHeaderFields().get("Set-Cookie");
                    if (setCookies != null) {
                        for (String sc : setCookies) {
                            if (sc == null) continue;
                            String first = sc.split(";", 2)[0];
                            int eq = first.indexOf('=');
                            if (eq > 0) {
                                cookiesMap.put(first.substring(0, eq).trim(), first.substring(eq + 1).trim());
                            }
                        }
                    }

                    if (code >= 300 && code < 400) {
                        String loc = conn.getHeaderField("Location");
                        conn.disconnect();
                        if (loc == null || loc.trim().isEmpty()) break;
                        String next = new URL(urlObj, loc.trim()).toString();
                        if (visited.contains(next)) {
                            looped = true;
                            break;
                        }
                        curRef = current;
                        current = next;
                        continue;
                    }

                    if (code >= 200 && code < 300) {
                        String ct = conn.getContentType() != null ? conn.getContentType() : "";
                        String cd = conn.getHeaderField("Content-Disposition");
                        long cl = conn.getContentLengthLong();
                        String lowerCt = ct.toLowerCase(Locale.ROOT);
                        boolean looksHtml = lowerCt.contains("html") || lowerCt.contains("text/plain") || lowerCt.isEmpty();
                        String pathLower = urlObj.getPath() != null ? urlObj.getPath().toLowerCase(Locale.ROOT) : "";
                        boolean hasMediaExt = pathLower.matches(".*\\.(mp4|mkv|webm|mov|avi|mp3|m4a|aac|flac|ogg|opus|wav|m3u8|mpd|zip|rar|7z|pdf|apk|jpg|jpeg|png)$");

                        String html = "";
                        if (looksHtml && !hasMediaExt && (cd == null || !cd.toLowerCase(Locale.ROOT).contains("attachment"))) {
                            try (InputStream is = conn.getInputStream();
                                 ByteArrayOutputStream baos = new ByteArrayOutputStream()) {
                                byte[] buf = new byte[16384];
                                int read;
                                int total = 0;
                                while ((read = is.read(buf)) != -1 && total < 1536 * 1024) {
                                    baos.write(buf, 0, read);
                                    total += read;
                                }
                                html = baos.toString("UTF-8");
                            }
                        }
                        StringBuilder cookieHdr = new StringBuilder();
                        for (Map.Entry<String, String> e : cookiesMap.entrySet()) {
                            if (cookieHdr.length() > 0) cookieHdr.append("; ");
                            cookieHdr.append(e.getKey()).append("=").append(e.getValue());
                        }
                        JSONObject out = new JSONObject();
                        out.put("final_url", current);
                        out.put("content_type", ct);
                        out.put("content_disposition", cd == null ? "" : cd);
                        out.put("content_length", cl);
                        out.put("html", html);
                        out.put("cookies", cookieHdr.toString());
                        conn.disconnect();
                        return out;
                    }
                    conn.disconnect();
                    if (code == 401 || code == 403) {
                        return null;
                    }
                    break;
                } catch (Exception ignored) {
                    if (conn != null) conn.disconnect();
                    break;
                }
            }
            if (!looped && initial.equals(startUrl)) {
                // Continue trying canonical variants even on non-loop error
            }
        }
        return null;
    }

    private JSONObject probeUniversalAndroid(
        String sourceUrl,
        JSONObject probeOptions,
        String proxy,
        String referer,
        int depth
    ) {
        try {
            JSONObject fetched = fetchHttpResilientAndroid(sourceUrl, proxy, referer);
            if (fetched == null) return null;

            String finalUrl = fetched.optString("final_url", sourceUrl);
            String ct = fetched.optString("content_type", "").toLowerCase(Locale.ROOT);
            String cd = fetched.optString("content_disposition", "").toLowerCase(Locale.ROOT);
            long cl = fetched.optLong("content_length", -1);
            String cookies = fetched.optString("cookies", "");
            String html = fetched.optString("html", "");

            Uri uri = Uri.parse(finalUrl);
            String host = uri.getHost() != null ? uri.getHost() : "Web";
            String lastSeg = uri.getLastPathSegment();
            String ext = "";
            if (lastSeg != null && lastSeg.contains(".")) {
                ext = lastSeg.substring(lastSeg.lastIndexOf('.') + 1).toLowerCase(Locale.ROOT);
            }
            boolean isStream = "m3u8".equals(ext) || "mpd".equals(ext)
                || ct.contains("mpegurl") || ct.contains("dash+xml");
            boolean isMedia = isStream || ct.startsWith("video/") || ct.startsWith("audio/")
                || ext.matches("^(mp4|mkv|webm|mov|avi|m4v|flv|mp3|m4a|aac|ogg|opus|wav|flac)$");
            boolean isDirectFile = !isMedia && (cd.contains("attachment")
                || ct.startsWith("image/")
                || (!ct.isEmpty() && !ct.contains("html") && !ct.contains("text/") && !ct.contains("json"))
                || ext.matches("^(zip|rar|7z|pdf|apk|exe|docx?|xlsx?|pptx?|jpg|jpeg|png|webp|gif|avif|bmp|svg)$"));

            String resolvedExt = inferExtFromMime(ct, ext);
            boolean isImage = isDirectFile && (
                ct.startsWith("image/")
                || resolvedExt.matches("^(jpg|jpeg|png|webp|gif|avif|bmp|svg)$")
            );

            String baseTitle = (lastSeg != null && !lastSeg.isEmpty())
                ? lastSeg.replaceFirst("\\.[^.]+$", "").replaceAll("[_-]+", " ").trim()
                : host;
            if (baseTitle.isEmpty()) baseTitle = host;

            if (isMedia || isDirectFile) {
                String finalExt = !resolvedExt.isEmpty()
                    ? resolvedExt
                    : (isImage ? "jpg" : (ct.startsWith("audio/") ? "mp3" : (isDirectFile ? "bin" : "mp4")));
                JSONObject cacheMeta = new JSONObject();
                cacheMeta.put("target_url", finalUrl);
                cacheMeta.put("referer", referer != null ? referer : finalUrl);
                cacheMeta.put("cookies", cookies);
                cacheMeta.put("is_direct_file", isDirectFile);
                cacheMeta.put("ext", finalExt);
                cacheMeta.put("title", baseTitle);
                resolvedSourceCache.put(sourceUrl, cacheMeta);

                JSONObject card = new JSONObject();
                card.put("title", baseTitle);
                card.put("uploader", host);
                if (isImage) card.put("thumbnail", finalUrl);
                card.put("_sdn_direct_url", finalUrl);
                card.put("_sdn_referer", referer != null ? referer : finalUrl);
                card.put("_sdn_ext", finalExt);
                card.put("_sdn_is_file", isDirectFile);
                card.put("_sdn_is_image", isImage);
                if (cl > 0) card.put("_sdn_size_str", Math.max(1, cl / 1024) + " KB");
                return card;
            }

            if (!finalUrl.equals(sourceUrl)) {
                try {
                    JSONObject redirectedInfo = runYtdlpInfo(finalUrl, probeOptions, sourceUrl, cookies, null);
                    if (redirectedInfo != null) {
                        JSONObject cacheMeta = new JSONObject();
                        cacheMeta.put("target_url", finalUrl);
                        cacheMeta.put("referer", sourceUrl);
                        cacheMeta.put("cookies", cookies);
                        resolvedSourceCache.put(sourceUrl, cacheMeta);
                        return redirectedInfo;
                    }
                } catch (Exception ignored) {
                }
            }

            if (html.isEmpty()) return null;

            String title = baseTitle;
            Matcher tm = Pattern.compile("(?is)<meta[^>]+(?:property|name)=[\"'](?:og:title|twitter:title)[\"'][^>]+content=[\"']([^\"']+)[\"']").matcher(html);
            if (tm.find()) title = tm.group(1).trim();
            else {
                Matcher t2 = Pattern.compile("(?is)<title[^>]*>(.*?)</title>").matcher(html);
                if (t2.find()) title = t2.group(1).replaceAll("\\s+", " ").trim();
            }
            String thumb = "";
            Matcher th = Pattern.compile("(?is)<meta[^>]+(?:property|name)=[\"'](?:og:image|twitter:image)[\"'][^>]+content=[\"']([^\"']+)[\"']").matcher(html);
            if (th.find()) {
                try { thumb = new URL(new URL(finalUrl), th.group(1).trim()).toString(); } catch (Exception ignored) {}
            }

            String kvsLicenseCode = "";
            Matcher km = Pattern.compile("(?i)license_code\\s*[:=]\\s*[\"'](\\$\\d+)[\"']").matcher(html);
            if (km.find()) kvsLicenseCode = km.group(1);

            List<String> mediaCands = new ArrayList<>();
            List<String> iframeCands = new ArrayList<>();
            String unescaped = html
                .replace("\\/", "/")
                .replace("\\u002F", "/")
                .replace("\\u002f", "/")
                .replace("\\u0026", "&")
                .replace("&amp;", "&");
            Pattern[] mediaPats = new Pattern[]{
                Pattern.compile("(?i)<meta[^>]+(?:property|name|itemprop)=[\"'](?:og:video(?::secure_url|:url)?|twitter:player:stream|contentUrl)[\"'][^>]+content=[\"']([^\"']+)[\"']"),
                Pattern.compile("(?i)<(?:video|audio|source)\\b[^>]*?\\b(?:src|data-src|data-url|data-hd|data-sd|data-video|data-file)=[\"']([^\"']+)[\"']"),
                Pattern.compile("(?i)\"(?:contentUrl|embedUrl|playbackUrl|streamUrl|videoUrl|video_url_hd|video_url|mp4_url|hls_url)\"\\s*:\\s*\"((?:https?:|//)[^\"\\\\]+)\""),
                Pattern.compile("(?i)(?:video_alt_url\\d*|video_url_hd|video_url|hls_url|hls|stream_url|videoUrl|mp4|file|src)\\s*[\"']?\\s*[:=]\\s*[\"']((?:function/\\d+/)?(?:https?:|//|/)[^\"'\\s<>]+?(?:\\.(?:m3u8|mpd|mp4|webm|mkv|mov|mp3|m4a)|/get_file/[^\"'\\s<>]+)(?:[/?#&][^\"'\\s<>]*)?)[\"']"),
                Pattern.compile("(?i)((?:https?:)?//[^\\s\"'<>\\\\]+\\.(?:m3u8|mpd)(?:[/?#&][^\\s\"'<>\\\\]*)?)"),
                Pattern.compile("(?i)((?:https?:)?//[^\\s\"'<>\\\\]+\\.(?:mp4|webm|mkv|mov|m4v|mp3|m4a|aac|ogg|wav|flac)(?:[/?#&][^\\s\"'<>\\\\]*)?)"),
            };
            for (Pattern p : mediaPats) {
                Matcher pm = p.matcher(unescaped);
                while (pm.find() && mediaCands.size() < 12) {
                    try {
                        String decodedCand = decodeKvsUrl(pm.group(1).trim(), kvsLicenseCode);
                        String rawCand = decodedCand.replaceFirst("(?i)^function/\\d+/", "");
                        String u = new URL(new URL(finalUrl), rawCand).toString();
                        if (!mediaCands.contains(u) && !u.matches("(?i).*\\.(css|js|svg|png|jpg|jpeg|gif|webp)(?:\\?.*)?$")
                            && !u.toLowerCase(Locale.ROOT).contains("preview_sprite")
                            && !u.toLowerCase(Locale.ROOT).contains("videos_screenshots")) {
                            if (u.toLowerCase(Locale.ROOT).matches(".*(1080|720|_hd|\\.m3u8).*")) {
                                mediaCands.add(0, u);
                            } else {
                                mediaCands.add(u);
                            }
                        }
                    } catch (Exception ignored) {}
                }
            }
            Matcher im = Pattern.compile("(?i)<(?:iframe|embed)\\b[^>]*?\\b(?:src|data-src)=[\"']([^\"']+)[\"']").matcher(unescaped);
            while (im.find() && iframeCands.size() < 3) {
                try {
                    String u = new URL(new URL(finalUrl), im.group(1).trim()).toString();
                    if (!u.contains("doubleclick") && !u.contains("googlesyndication") && !iframeCands.contains(u)) {
                        iframeCands.add(u);
                    }
                } catch (Exception ignored) {}
            }

            if (!mediaCands.isEmpty()) {
                String cand = mediaCands.get(0);
                JSONObject cacheMeta = new JSONObject();
                cacheMeta.put("target_url", cand);
                cacheMeta.put("referer", finalUrl);
                cacheMeta.put("cookies", cookies);
                cacheMeta.put("is_direct_file", false);
                cacheMeta.put("title", title);
                resolvedSourceCache.put(sourceUrl, cacheMeta);
                JSONObject card = new JSONObject();
                card.put("title", title);
                card.put("uploader", host);
                if (!thumb.isEmpty()) card.put("thumbnail", thumb);
                card.put("_sdn_direct_url", cand);
                card.put("_sdn_referer", finalUrl);
                return card;
            }

            if (depth == 0) {
                for (String ifr : iframeCands) {
                    try {
                        JSONObject yInfo = runYtdlpInfo(ifr, probeOptions, finalUrl, cookies, null);
                        if (yInfo != null) {
                            JSONObject cacheMeta = new JSONObject();
                            cacheMeta.put("target_url", ifr);
                            cacheMeta.put("referer", finalUrl);
                            cacheMeta.put("cookies", cookies);
                            resolvedSourceCache.put(sourceUrl, cacheMeta);
                            if (!yInfo.has("title") || yInfo.optString("title").isEmpty()) yInfo.put("title", title);
                            if ((!yInfo.has("thumbnail") || yInfo.optString("thumbnail").isEmpty()) && !thumb.isEmpty()) yInfo.put("thumbnail", thumb);
                            return yInfo;
                        }
                    } catch (Exception ignored) {
                    }
                    JSONObject sub = probeUniversalAndroid(ifr, probeOptions, proxy, finalUrl, 1);
                    if (sub != null) {
                        JSONObject subCache = resolvedSourceCache.get(ifr);
                        if (subCache != null) resolvedSourceCache.put(sourceUrl, subCache);
                        if (!sub.has("title") || sub.optString("title").isEmpty()) sub.put("title", title);
                        if ((!sub.has("thumbnail") || sub.optString("thumbnail").isEmpty()) && !thumb.isEmpty()) sub.put("thumbnail", thumb);
                        return sub;
                    }
                }
            }

            // Fallback: extract webpage hero image (og:image / large <img>) for photo pages with no video
            String bestImg = "";
            if (!thumb.isEmpty() && !thumb.toLowerCase(Locale.ROOT).matches(".*(favicon|sprite|spacer|pixel|1x1|avatar|emoji|logo|\\.ico|\\.svg).*")) {
                bestImg = thumb;
            }
            if (bestImg.isEmpty()) {
                Matcher imgM = Pattern.compile("(?is)<img\\b[^>]*?\\b(?:data-original|data-src|src)=[\"']([^\"']+)[\"']").matcher(html);
                while (imgM.find()) {
                    try {
                        String candImg = new URL(new URL(finalUrl), imgM.group(1).trim()).toString();
                        String lowImg = candImg.toLowerCase(Locale.ROOT);
                        if (!lowImg.startsWith("http://") && !lowImg.startsWith("https://")) continue;
                        if (lowImg.matches(".*(favicon|sprite|spacer|pixel|1x1|avatar|emoji|logo|badge|\\.ico|\\.svg).*")) continue;
                        bestImg = candImg;
                        break;
                    } catch (Exception ignored) {}
                }
            }
            if (!bestImg.isEmpty()) {
                String imgExt = "jpg";
                try {
                    String imgPath = Uri.parse(bestImg).getPath();
                    if (imgPath != null && imgPath.contains(".")) {
                        String e2 = imgPath.substring(imgPath.lastIndexOf('.') + 1).toLowerCase(Locale.ROOT);
                        if (e2.matches("^(jpg|jpeg|png|webp|gif|avif|bmp)$")) {
                            imgExt = "jpeg".equals(e2) ? "jpg" : e2;
                        }
                    }
                } catch (Exception ignored) {}
                JSONObject cacheMeta = new JSONObject();
                cacheMeta.put("target_url", bestImg);
                cacheMeta.put("referer", finalUrl);
                cacheMeta.put("cookies", cookies);
                cacheMeta.put("is_direct_file", true);
                cacheMeta.put("ext", imgExt);
                cacheMeta.put("title", title);
                resolvedSourceCache.put(sourceUrl, cacheMeta);
                JSONObject card = new JSONObject();
                card.put("title", title);
                card.put("uploader", host);
                card.put("thumbnail", bestImg);
                card.put("_sdn_direct_url", bestImg);
                card.put("_sdn_referer", finalUrl);
                card.put("_sdn_ext", imgExt);
                card.put("_sdn_is_file", true);
                card.put("_sdn_is_image", true);
                return card;
            }
        } catch (Exception e) {
            Log.w(TAG, "probeUniversalAndroid error", e);
        }
        return null;
    }

    private JSONObject sniffMediaViaAndroidWebView(String targetUrl) {
        final CountDownLatch latch = new CountDownLatch(1);
        final AtomicReference<String> capturedUrl = new AtomicReference<>("");
        final AtomicReference<String> pageTitle = new AtomicReference<>("");
        final AtomicReference<String> pageThumb = new AtomicReference<>("");
        final AtomicReference<WebView> webViewRef = new AtomicReference<>();

        runOnUiThread(() -> {
            try {
                WebView wv = new WebView(this);
                webViewRef.set(wv);
                wv.setVisibility(View.INVISIBLE);
                ViewGroup root = findViewById(android.R.id.content);
                if (root != null) {
                    root.addView(wv, new ViewGroup.LayoutParams(1, 1));
                }
                WebSettings ws = wv.getSettings();
                ws.setJavaScriptEnabled(true);
                ws.setDomStorageEnabled(true);
                ws.setMediaPlaybackRequiresUserGesture(false);
                ws.setUserAgentString(ANDROID_CHROME_UA);
                CookieManager.getInstance().setAcceptCookie(true);
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.LOLLIPOP) {
                    CookieManager.getInstance().setAcceptThirdPartyCookies(wv, false);
                }

                wv.setWebViewClient(new WebViewClient() {
                    @Override
                    public WebResourceResponse shouldInterceptRequest(WebView view, WebResourceRequest request) {
                        try {
                            String u = request.getUrl() != null ? request.getUrl().toString() : "";
                            String low = u.toLowerCase(Locale.ROOT);
                            if (!low.contains("doubleclick") && !low.contains("googlesyndication")
                                && !low.contains("exoclick") && !low.contains("juicyads")
                                && (low.matches(".*\\.(m3u8|mpd|mp4|webm|mov|m4v)([/?#&].*)?$") || low.contains("/get_file/"))
                                && !low.contains("preview") && !low.contains("trailer")) {
                                if (capturedUrl.compareAndSet("", u) || low.contains(".m3u8") || low.contains(".mpd")) {
                                    capturedUrl.set(u);
                                    if (low.contains(".m3u8") || low.contains(".mpd")) {
                                        latch.countDown();
                                    }
                                }
                            }
                        } catch (Exception ignored) {
                        }
                        return super.shouldInterceptRequest(view, request);
                    }

                    @Override
                    public void onPageFinished(WebView view, String url) {
                        String js = "(function(){"
                            + "try{document.querySelectorAll('video,audio').forEach(function(e){e.muted=true;});"
                            + "var btns=document.querySelectorAll('button,a,[role=button]');"
                            + "for(var i=0;i<btns.length;i++){var t=(btns[i].innerText||'').trim().toLowerCase();"
                            + "if(/^(yes|enter|continue|agree|18\\+|نعم|دخول)$/.test(t)||btns[i].matches('.vjs-big-play-button,.fp-playbtn,[class*=play-btn]')){try{btns[i].click();}catch(_){}}}"
                            + "var m=[];document.querySelectorAll('video,source').forEach(function(e){var s=e.currentSrc||e.src||'';if(s.indexOf('http')===0)m.push(s);});"
                            + "if(window.flashvars){var lic=window.flashvars.license_code||'';['video_alt_url2','video_alt_url','video_url_hd','video_url'].forEach(function(k){var v=window.flashvars[k];if(typeof v==='string'&&v){m.push(lic?(lic+'|'+v):v);}});}"
                            + "var og=document.querySelector('meta[property=\"og:image\"]');"
                            + "return JSON.stringify({title:document.title||'',thumb:og?(og.content||''):'',media:m});"
                            + "}catch(e){return '{}';}})();";
                        view.evaluateJavascript(js, val -> {
                            try {
                                String clean = val;
                                if (clean != null && clean.startsWith("\"") && clean.endsWith("\"")) {
                                    clean = new org.json.JSONTokener(clean).nextValue().toString();
                                }
                                if (clean != null && clean.startsWith("{")) {
                                    JSONObject obj = new JSONObject(clean);
                                    if (!obj.optString("title").isEmpty()) pageTitle.set(obj.optString("title"));
                                    if (!obj.optString("thumb").isEmpty()) pageThumb.set(obj.optString("thumb"));
                                    JSONArray arr = obj.optJSONArray("media");
                                    if (arr != null && arr.length() > 0 && capturedUrl.get().isEmpty()) {
                                        String rawWv = arr.optString(0);
                                        if (rawWv.contains("|function/")) {
                                            int sep = rawWv.indexOf('|');
                                            rawWv = decodeKvsUrl(rawWv.substring(sep + 1), rawWv.substring(0, sep));
                                        }
                                        rawWv = rawWv.replaceFirst("(?i)^function/\\d+/", "");
                                        if (rawWv.startsWith("http")) capturedUrl.set(rawWv);
                                    }
                                    if (!capturedUrl.get().isEmpty()) latch.countDown();
                                }
                            } catch (Exception ignored) {
                            }
                        });
                    }
                });
                wv.loadUrl(targetUrl);
            } catch (Exception e) {
                latch.countDown();
            }
        });

        try {
            latch.await(6, TimeUnit.SECONDS);
        } catch (InterruptedException ignored) {
        }

        final String found = capturedUrl.get();
        runOnUiThread(() -> {
            WebView wv = webViewRef.get();
            if (wv != null) {
                try {
                    wv.stopLoading();
                    wv.loadUrl("about:blank");
                    ViewGroup parent = (ViewGroup) wv.getParent();
                    if (parent != null) parent.removeView(wv);
                    wv.destroy();
                } catch (Exception ignored) {
                }
            }
        });

        if (found == null || found.isEmpty()) return null;
        try {
            String host = Uri.parse(targetUrl).getHost();
            String cookieStr = CookieManager.getInstance().getCookie(targetUrl);
            JSONObject cacheMeta = new JSONObject();
            cacheMeta.put("target_url", found);
            cacheMeta.put("referer", targetUrl);
            cacheMeta.put("cookies", cookieStr == null ? "" : cookieStr);
            cacheMeta.put("is_direct_file", false);
            cacheMeta.put("title", pageTitle.get().isEmpty() ? (host != null ? host : "Video") : pageTitle.get());
            resolvedSourceCache.put(targetUrl, cacheMeta);

            JSONObject card = new JSONObject();
            card.put("title", pageTitle.get().isEmpty() ? (host != null ? host : "Video") : pageTitle.get());
            card.put("uploader", host != null ? host : "Web");
            if (!pageThumb.get().isEmpty()) card.put("thumbnail", pageThumb.get());
            card.put("_sdn_direct_url", found);
            card.put("_sdn_referer", targetUrl);
            return card;
        } catch (Exception ignored) {
            return null;
        }
    }

    private static String decodeKvsUrl(String rawUrl, String licenseCode) {
        if (rawUrl == null) return "";
        String val = rawUrl.trim();
        Matcher m = Pattern.compile("(?i)^function/\\d+/(https?://.+)$").matcher(val);
        if (!m.matches()) return val;
        String target = m.group(1);
        String digits = licenseCode == null ? "" : licenseCode.replaceAll("[^0-9]", "");
        if (digits.length() < 2) return target;
        try {
            URL u = new URL(target);
            String path = u.getPath();
            String[] parts = path.split("/", -1);
            if (parts.length <= 3 || parts[3].length() < 32) return target;
            String modLic = digits.replace('0', '1');
            int center = modLic.length() / 2;
            long front = Long.parseLong(modLic.substring(0, center + 1));
            long back = Long.parseLong(modLic.substring(center));
            String modStr = String.valueOf(4L * Math.abs(front - back));
            if (modStr.length() > center + 1) modStr = modStr.substring(0, center + 1);
            int[] licVals = new int[digits.length()];
            for (int i = 0; i < digits.length(); i++) licVals[i] = digits.charAt(i) - '0';
            int[] token = new int[modStr.length() * 4];
            int k = 0;
            for (int i = 0; i < modStr.length(); i++) {
                int cur = modStr.charAt(i) - '0';
                for (int off = 0; off < 4; off++) {
                    token[k++] = (licVals[i + off] + cur) % 10;
                }
            }
            final int HASH_LEN = 32;
            if (token.length < HASH_LEN || parts[3].length() < HASH_LEN) return target;
            String hash = parts[3].substring(0, HASH_LEN);
            int[] indices = new int[HASH_LEN];
            for (int i = 0; i < HASH_LEN; i++) indices[i] = i;
            int accum = 0;
            for (int src = HASH_LEN - 1; src >= 0; src--) {
                accum += token[src];
                int dest = (src + accum) % HASH_LEN;
                int tmp = indices[src];
                indices[src] = indices[dest];
                indices[dest] = tmp;
            }
            StringBuilder sb = new StringBuilder();
            for (int idx : indices) sb.append(hash.charAt(idx));
            parts[3] = sb.toString() + parts[3].substring(HASH_LEN);
            StringBuilder rebuilt = new StringBuilder();
            rebuilt.append(u.getProtocol()).append("://").append(u.getAuthority());
            for (int i = 0; i < parts.length; i++) {
                if (i > 0) rebuilt.append('/');
                rebuilt.append(parts[i]);
            }
            if (u.getQuery() != null && !u.getQuery().isEmpty()) {
                rebuilt.append('?').append(u.getQuery());
            }
            return rebuilt.toString();
        } catch (Exception ignored) {
            return target;
        }
    }

    private File downloadDirectHttpAndroid(
        String targetUrl,
        File downloadRoot,
        String title,
        String ext,
        String referer,
        String cookies,
        String proxyStr,
        String runToken,
        boolean isDirectFile,
        String taskId
    ) throws Exception {
        if (taskId != null && cancelledTasks.contains(taskId)) {
            throw new Exception("cancelled");
        }
        Proxy javaProxy = buildJavaProxy(proxyStr);
        String safeTitle = sanitizeFileName(title == null || title.isEmpty() ? "SDN_Media" : title);
        String rawExt = (ext == null || ext.isEmpty()) ? "mp4" : ext.toLowerCase(Locale.ROOT).replaceAll("[^a-z0-9]", "");
        String safeExt = rawExt.isEmpty() ? "mp4" : rawExt.substring(0, Math.min(rawExt.length(), 8));
        File outFile = new File(downloadRoot, safeTitle + " [" + runToken + "]." + safeExt);

        HttpURLConnection conn = null;
        String current = targetUrl;
        String origHost = "";
        try { origHost = new URL(targetUrl).getHost().toLowerCase(Locale.ROOT); } catch (Exception ignored) {}
        Set<String> visited = new HashSet<>();
        int code = -1;
        for (int hop = 0; hop < 8; hop++) {
            if (taskId != null && cancelledTasks.contains(taskId)) {
                throw new Exception("cancelled");
            }
            if (!visited.add(current)) throw new Exception("Redirect loop detected");
            URL urlObj = new URL(current);
            String host = urlObj.getHost() == null ? "" : urlObj.getHost().toLowerCase(Locale.ROOT);
            conn = (HttpURLConnection) (javaProxy == Proxy.NO_PROXY
                ? urlObj.openConnection() : urlObj.openConnection(javaProxy));
            conn.setInstanceFollowRedirects(false);
            conn.setConnectTimeout(15000);
            conn.setReadTimeout(30000);
            conn.setRequestProperty("User-Agent", ANDROID_CHROME_UA);
            boolean sameHost = !origHost.isEmpty() && origHost.equals(host);
            if (sameHost) {
                if (referer != null && !referer.isEmpty()) conn.setRequestProperty("Referer", referer);
                if (cookies != null && !cookies.isEmpty()) conn.setRequestProperty("Cookie", cookies);
            }
            code = conn.getResponseCode();
            if (code >= 300 && code < 400) {
                String loc = conn.getHeaderField("Location");
                conn.disconnect();
                if (loc == null || loc.trim().isEmpty()) {
                    throw new Exception("HTTP " + code);
                }
                current = new URL(urlObj, loc.trim()).toString();
                continue;
            }
            break;
        }
        if (conn == null || code < 200 || code >= 300) {
            if (conn != null) conn.disconnect();
            throw new Exception("HTTP " + code);
        }
        String ct = conn.getContentType() != null ? conn.getContentType().toLowerCase(Locale.ROOT) : "";
        if (!isDirectFile && (ct.startsWith("text/html") || ct.startsWith("application/xhtml"))) {
            conn.disconnect();
            throw new Exception("الرابط أرجع صفحة ويب (HTML) بدلاً من ملف وسائط.");
        }
        long total = conn.getContentLengthLong();
        boolean checkedMagic = false;
        long lastUiSent = 0L;
        try (InputStream is = conn.getInputStream(); FileOutputStream fos = new FileOutputStream(outFile)) {
            byte[] buf = new byte[65536];
            long downloaded = 0;
            int read;
            while ((read = is.read(buf)) != -1) {
                if (taskId != null && cancelledTasks.contains(taskId)) {
                    throw new Exception("cancelled");
                }
                if (!checkedMagic) {
                    checkedMagic = true;
                    if (!isDirectFile) {
                        String head = new String(buf, 0, Math.min(read, 256), StandardCharsets.UTF_8).trim().toLowerCase(Locale.ROOT);
                        if (head.startsWith("<!doctype") || head.startsWith("<html") || head.startsWith("<head") || head.startsWith("<script") || head.startsWith("#extm3u")) {
                            throw new Exception("الرابط لم يرجع ملف فيديو صالحاً.");
                        }
                    }
                }
                fos.write(buf, 0, read);
                downloaded += read;
                long now = System.currentTimeMillis();
                if (now - lastUiSent >= 250 || (total > 0 && downloaded >= total)) {
                    lastUiSent = now;
                    float pct = total > 0 ? Math.min(99.5f, (downloaded * 100f) / total) : 50f;
                    String sizeMsg = total > 0
                        ? String.format(Locale.US, "%.1f / %.1f MB", downloaded / (1024.0 * 1024.0), total / (1024.0 * 1024.0))
                        : String.format(Locale.US, "%.1f MB", downloaded / (1024.0 * 1024.0));
                    JSONObject extra = new JSONObject();
                    try {
                        if (title != null && !title.isEmpty() && !"SDN_Media".equals(title) && !title.startsWith("http")) {
                            extra.put("item_title", title);
                        }
                        extra.put("speed_str", sizeMsg);
                    } catch (Exception ignored) {
                    }
                    sendTaskProgress(taskId == null ? "" : taskId, "downloading", pct, "جاري التنزيل السريع", extra, 0);
                    updateDownloadService(title, Math.round(pct) + "% • " + sizeMsg, Math.round(pct));
                }
            }
        } catch (Exception e) {
            if (outFile.exists()) outFile.delete();
            throw e;
        } finally {
            conn.disconnect();
        }
        return outFile;
    }

    private void applyYtdlnisOptions(YoutubeDLRequest request, JSONObject option, boolean isAudio, String extension, File downloadRoot, boolean isPlaylist, String qualityTag, String runToken) {
        if (option.optBoolean("sponsorblock", false)) {
            String cats = option.optString("sponsorblock_categories", "sponsor,selfpromo,interaction,intro,outro").trim();
            if (cats.isEmpty() || "all".equalsIgnoreCase(cats)) {
                cats = "sponsor,intro,outro,selfpromo,preview,filler,interaction,music_offtopic";
            }
            String mode = option.optString("sponsorblock_mode", "remove").trim().toLowerCase(Locale.ROOT);
            request.addOption("mark".equals(mode) ? "--sponsorblock-mark" : "--sponsorblock-remove", cats);
        }
        if (option.optBoolean("split_chapters", false)) {
            request.addOption("--split-chapters");
            request.addOption("-o", "chapter:" + new File(downloadRoot, "%(title).90B - %(section_number)03d %(section_title).60B [" + runToken + "].%(ext)s").getAbsolutePath());
        }
        if (option.optBoolean("embed_chapters", true)) {
            request.addOption("--embed-chapters");
        }
        if (option.optBoolean("embed_thumbnail", false)) {
            request.addOption("--embed-thumbnail");
        }
        if (option.optBoolean("download_subtitles", false)) {
            String subLangs = option.optString("subtitle_langs", "ar,en").trim();
            if (subLangs.isEmpty()) subLangs = "ar,en";
            request.addOption("--write-subs");
            request.addOption("--write-auto-subs");
            request.addOption("--sub-langs", subLangs);
            request.addOption("--convert-subs", "srt");
            if (!isAudio && option.optBoolean("embed_subtitles", false)) {
                request.addOption("--embed-subs");
            }
            request.addOption("--ignore-errors");
        }
        if (option.optBoolean("force_keyframes_at_cuts", false)) {
            request.addOption("--force-keyframes-at-cuts");
        }
        String poToken = option.optString("po_token", "").trim();
        String ytClient = option.optString("yt_player_client", "").trim();
        if (!poToken.isEmpty() || !ytClient.isEmpty()) {
            StringBuilder ytArg = new StringBuilder("youtube:");
            if (!ytClient.isEmpty()) ytArg.append("player_client=").append(ytClient);
            if (!poToken.isEmpty()) {
                if (!ytClient.isEmpty()) ytArg.append(';');
                ytArg.append("po_token=").append(poToken);
            }
            request.addOption("--extractor-args", ytArg.toString());
        }

        // Custom Filename Template (always keep runToken so findRunFiles matches reliably)
        String rawTmpl = option.optString("filename_template", "").trim();
        if (!rawTmpl.isEmpty()) {
            rawTmpl = rawTmpl.replaceFirst("^[A-Za-z]:", "").replace('\\', '/').replaceAll("^/+", "");
            rawTmpl = rawTmpl.replace("..", "").replaceAll("[<>:\"|?*\\x00-\\x1f]+", "_").trim();
            if (!rawTmpl.isEmpty()) {
                if (rawTmpl.contains("%(ext)")) {
                    rawTmpl = rawTmpl.replace("%(ext)s", "[" + runToken + "].%(ext)s");
                } else {
                    rawTmpl = rawTmpl + " [" + runToken + "].%(ext)s";
                }
                if (isPlaylist && !rawTmpl.contains("%(playlist_index")) {
                    rawTmpl = "%(playlist_index)03d - " + rawTmpl;
                }
                request.addOption("-o", new File(downloadRoot, rawTmpl).getAbsolutePath());
            } else {
                request.addOption("-o", buildOutputTemplate(downloadRoot, isPlaylist, qualityTag, runToken));
            }
        } else {
            request.addOption("-o", buildOutputTemplate(downloadRoot, isPlaylist, qualityTag, runToken));
        }

        // Strict allowlist for safe custom yt-dlp Extra Arguments
        String customArgs = option.optString("custom_args", "").trim();
        if (!customArgs.isEmpty()) {
            List<String> tokens = splitSafeCliArgs(customArgs);
            Set<String> allowedNoVal = new HashSet<>(java.util.Arrays.asList(
                "--geo-bypass", "--no-playlist", "--yes-playlist", "--no-mtime", "--no-part",
                "--continue", "-c", "--no-overwrites", "--force-overwrites", "--embed-metadata",
                "--add-metadata", "--embed-thumbnail", "--embed-chapters", "--embed-subs",
                "--write-subs", "--write-auto-subs", "--split-chapters", "--force-keyframes-at-cuts",
                "--format-sort-force", "--prefer-free-formats", "--no-warnings", "--quiet", "-q",
                "--ignore-errors", "-i", "--no-abort-on-error", "--live-from-start",
                "--hls-use-mpegts", "--hls-prefer-native", "--hls-prefer-ffmpeg"
            ));
            Set<String> allowedWithVal = new HashSet<>(java.util.Arrays.asList(
                "--geo-bypass-country", "--playlist-start", "--playlist-end", "--playlist-items",
                "--max-downloads", "--limit-rate", "-r", "--retries", "--fragment-retries",
                "--concurrent-fragments", "-N", "--buffer-size", "--http-chunk-size",
                "--socket-timeout", "--sleep-interval", "--max-sleep-interval", "--sub-langs",
                "--convert-subs", "--sub-format", "--sponsorblock-mark", "--sponsorblock-remove",
                "--merge-output-format", "--remux-video", "--recode-video", "--audio-format",
                "--audio-quality", "--format-sort", "-S", "--wait-for-video", "--fixup"
            ));
            for (int i = 0; i < tokens.size(); i++) {
                String tok = tokens.get(i);
                if (!tok.startsWith("-")) continue;
                int eqIdx = tok.indexOf('=');
                String flagRaw = eqIdx >= 0 ? tok.substring(0, eqIdx) : tok;
                String flagKey = flagRaw.startsWith("--") ? flagRaw.toLowerCase(Locale.ROOT) : flagRaw;
                if (allowedNoVal.contains(flagKey) && eqIdx < 0) {
                    request.addOption(flagRaw);
                } else if (allowedWithVal.contains(flagKey)) {
                    if (eqIdx >= 0) {
                        request.addOption(flagRaw, tok.substring(eqIdx + 1));
                    } else if (i + 1 < tokens.size() && !tokens.get(i + 1).startsWith("-")) {
                        request.addOption(flagRaw, tokens.get(++i));
                    }
                }
            }
        }
    }

    private List<String> splitSafeCliArgs(String input) {
        List<String> out = new ArrayList<>();
        if (input == null) return out;
        StringBuilder cur = new StringBuilder();
        boolean inQuote = false;
        char quoteChar = 0;
        for (int i = 0; i < input.length(); i++) {
            char c = input.charAt(i);
            if (inQuote) {
                if (c == quoteChar) inQuote = false;
                else cur.append(c);
            } else if (c == '"' || c == '\'') {
                inQuote = true;
                quoteChar = c;
            } else if (Character.isWhitespace(c)) {
                if (cur.length() > 0) {
                    out.add(cur.toString());
                    cur.setLength(0);
                }
            } else {
                cur.append(c);
            }
        }
        if (cur.length() > 0) out.add(cur.toString());
        return out;
    }

    private YoutubeDLRequest buildConfiguredYtdlpRequest(
        String activeUrl,
        File infoJsonFile,
        JSONObject option,
        boolean isAudio,
        String extension,
        File downloadRoot,
        boolean isPlaylist,
        String qualityTag,
        String runToken,
        String targetUrl,
        String activeReferer,
        String activeCookies
    ) {
        YoutubeDLRequest request = infoJsonFile != null
            ? new YoutubeDLRequest(Collections.emptyList())
            : new YoutubeDLRequest(activeUrl);
        if (infoJsonFile != null) {
            request.addOption("--load-info-json", infoJsonFile.getAbsolutePath());
        }
        request.addOption("--no-mtime");
        request.addOption("--socket-timeout", "8");
        request.addOption("--continue");
        request.addOption("--retries", 15);
        request.addOption("--fragment-retries", 15);
        int cf = option.optInt("concurrent_fragments", option.optBoolean("turbo", true) ? 16 : 8);
        cf = Math.max(1, Math.min(32, cf));
        request.addOption("--concurrent-fragments", String.valueOf(cf));
        request.addOption("--buffer-size", "512k");
        request.addOption("--http-chunk-size", "10M");
        request.addOption("--no-overwrites");
        request.addOption("--windows-filenames");
        if (!isYouTubeUrl(activeUrl)) {
            request.addOption("--user-agent", ANDROID_CHROME_UA);
            if (!activeReferer.isEmpty()) request.addOption("--referer", activeReferer);
            if (!activeCookies.isEmpty()) request.addOption("--add-header", "Cookie:" + activeCookies);
        }

        long rateLimit = option.optLong("ratelimit", 0);
        if (rateLimit > 0) request.addOption("--limit-rate", String.valueOf(rateLimit));

        if (option.optBoolean("allow_live", true)) {
            request.addOption("--live-from-start");
        } else {
            request.addOption("--match-filter", "!is_live");
        }

        applyTrimOptions(request, option);

        String format = option.optString("format_id");
        if (format.isEmpty()) format = fallbackFormat(option, isAudio);
        request.addOption("-f", format);

        if (isAudio) {
            request.addOption("--extract-audio");
            request.addOption("--audio-format", extension);
            if ("mp3".equals(extension)) {
                request.addOption("--audio-quality", option.optString("quality", "320") + "K");
            }
            request.addOption("--add-metadata");
        } else {
            request.addOption("--merge-output-format", "mp4");
            request.addOption("--add-metadata");
        }

        JSONArray selectedItems = option.optJSONArray("playlist_items");
        if (isPlaylist) {
            request.addOption("--ignore-errors");
            if (selectedItems != null && selectedItems.length() > 0) {
                List<String> indices = new ArrayList<>();
                for (int i = 0; i < selectedItems.length(); i++) {
                    int index = selectedItems.optInt(i, 0);
                    if (index > 0) indices.add(String.valueOf(index));
                }
                if (!indices.isEmpty()) request.addOption("--playlist-items", String.join(",", indices));
            } else if (targetUrl.matches("(?i).*([?&]list=(?:RD|UL|PU)[^&]*).*")) {
                request.addOption("--playlist-end", 50);
            }
        } else {
            request.addOption("--no-playlist");
        }

        applyYtdlnisOptions(request, option, isAudio, extension, downloadRoot, isPlaylist, qualityTag, runToken);
        applyAccessOptions(request, option, targetUrl);
        return request;
    }

    private String extractTaskId(String optionJson) {
        String tmpId = "sdn-" + System.nanoTime();
        try {
            JSONObject o = new JSONObject(optionJson == null ? "{}" : optionJson);
            String providedId = o.optString("task_id", "").trim();
            if (!providedId.isEmpty()) tmpId = providedId;
        } catch (Exception ignored) {
        }
        return tmpId;
    }

    private void enqueueMediaTask(String norm, String optionJson, String taskId) {
        cancelledTasks.remove(taskId);
        if (taskId != null && !taskId.isEmpty()) enqueuedTasks.add(taskId);
        ACTIVE_DOWNLOAD_COUNT.incrementAndGet();
        MEDIA_EXECUTOR.execute(() -> {
            try {
                if (cancelledTasks.contains(taskId)) {
                    sendTaskProgress(taskId, "cancelled", 0, "تم إلغاء التنزيل", null, 0);
                    return;
                }
                downloadMediaInternal(norm, optionJson, taskId);
            } catch (Exception fatal) {
                Log.e(TAG, "Unexpected download failure", fatal);
                sendTaskProgress(taskId, "error", 0, cleanAndroidError(fatal), null, 0);
            } finally {
                activeProcessIds.remove(taskId);
                cancelledTasks.remove(taskId);
                if (taskId != null && !taskId.isEmpty()) enqueuedTasks.remove(taskId);
                if (ACTIVE_DOWNLOAD_COUNT.decrementAndGet() <= 0) {
                    ACTIVE_DOWNLOAD_COUNT.set(0);
                    stopDownloadService();
                }
            }
        });
    }

    private String cleanDisplayTitle(String fileStem, String preferredTitle, File cachedInfoFile) {
        if (cachedInfoFile != null && cachedInfoFile.isFile() && cachedInfoFile.length() <= 2_000_000L) {
            try (FileInputStream fis = new FileInputStream(cachedInfoFile)) {
                ByteArrayOutputStream baos = new ByteArrayOutputStream();
                byte[] buf = new byte[8192];
                int n;
                int total = 0;
                while ((n = fis.read(buf)) != -1 && total < 2_000_000) {
                    baos.write(buf, 0, n);
                    total += n;
                }
                String t = new JSONObject(baos.toString(StandardCharsets.UTF_8.name())).optString("title", "").trim();
                if (!t.isEmpty() && !"SDN_Media".equals(t) && !t.startsWith("http")) return t;
            } catch (Exception ignored) {
            }
        }
        if (preferredTitle != null) {
            String pt = preferredTitle.trim();
            if (!pt.isEmpty() && !"SDN_Media".equals(pt) && !pt.startsWith("http://") && !pt.startsWith("https://")) {
                return pt;
            }
        }
        String cleaned = fileStem == null ? "" : fileStem.trim();
        // Strip only our trailing [runToken], [qualityTag], or [id] metadata tags (never legitimate names)
        cleaned = cleaned.replaceFirst("\\s*\\[\\d{10,}(?:-\\d+)?\\]\\s*$", "").trim();
        cleaned = cleaned.replaceFirst("\\s*\\[(?:Best|Auto|Direct|Video|Audio|MP3|M4A|FLAC|OPUS|WAV|\\d{3,4}p)\\]\\s*$", "").trim();
        return cleaned.isEmpty() ? (fileStem != null ? fileStem : "SDN_Media") : cleaned;
    }

    private void emitDirectDownloadComplete(
        String taskId,
        File directOut,
        String mediaType,
        long startedAt,
        String displayTitle
    ) throws Exception {
        List<File> singleList = Collections.singletonList(directOut);
        List<String> exportedPaths = exportFinishedFiles(singleList);
        String finalTitle = cleanDisplayTitle(stripExtension(directOut.getName()), displayTitle, null);
        JSONObject completed = new JSONObject();
        completed.put("task_id", taskId);
        completed.put("status", "complete");
        completed.put("count", exportedPaths.size());
        completed.put("is_playlist", false);
        completed.put("media_type", mediaType);
        completed.put("item_title", finalTitle);
        completed.put("directory", publicDirectoryLabel());
        completed.put("filepath", exportedPaths.isEmpty() ? "" : exportedPaths.get(0));
        completed.put("elapsed", Math.round((System.currentTimeMillis() - startedAt) / 100.0) / 10.0);
        JSONArray filesJson = new JSONArray();
        JSONObject fj = new JSONObject();
        fj.put("filepath", exportedPaths.isEmpty() ? "" : exportedPaths.get(0));
        fj.put("title", finalTitle);
        fj.put("playable_url", "");
        filesJson.put(fj);
        completed.put("files", filesJson);
        dispatchJsonObjectCallback("updateProgress", completed);
    }

    private void downloadMediaInternal(String url, String optionJson, String taskId) {
        long startedAt = System.currentTimeMillis();
        try {
            if (cancelledTasks.contains(taskId)) {
                sendTaskProgress(taskId, "cancelled", 0, "تم إلغاء التنزيل", null, 0);
                return;
            }
            if (!initializeMediaEngine()) throw new Exception("تعذر تهيئة محرك الوسائط.");
            JSONObject option = new JSONObject(optionJson == null ? "{}" : optionJson);
            boolean isAudio = "audio".equals(option.optString("type"));
            boolean isFile = "file".equals(option.optString("type"));
            boolean isPlaylist = option.optBoolean("is_playlist", false);
            String extension = option.optString("ext", isAudio ? "mp3" : "mp4").toLowerCase(Locale.ROOT);
            String qualityTag = sanitizeFileName(
                option.optString("quality_tag", option.optString("quality", isAudio ? "Audio" : "Video"))
            );
            String runToken = startedAt + "-" + RUN_SEQ.incrementAndGet();
            String itemTitle = option.optString("media_title", "SDN_Media");

            File downloadRoot = getWorkingDirectory();
            if (!downloadRoot.exists() && !downloadRoot.mkdirs()) {
                throw new Exception("تعذر إنشاء مجلد العمل المؤقت.");
            }

            String targetUrl = cleanMediaUrl(url);
            JSONObject cached = resolvedSourceCache.get(targetUrl);
            if ((itemTitle.isEmpty() || "SDN_Media".equals(itemTitle) || itemTitle.startsWith("http")) && cached != null) {
                String ct = cached.optString("title", "").trim();
                if (!ct.isEmpty()) itemTitle = ct;
            }
            final String displayTitle = itemTitle;
            String activeUrl = option.optString("direct_url", "").trim();
            if (activeUrl.isEmpty() && cached != null) activeUrl = cached.optString("target_url", "");
            if (activeUrl.isEmpty()) activeUrl = targetUrl;
            String activeReferer = option.optString("referer", cached != null ? cached.optString("referer", targetUrl) : "");
            String activeCookies = cached != null ? cached.optString("cookies", "") : "";

            startDownloadService(isPlaylist ? "تنزيل القائمة" : "تنزيل الوسائط");
            JSONObject initExtra = new JSONObject();
            try {
                if (!displayTitle.isEmpty() && !"SDN_Media".equals(displayTitle)) initExtra.put("item_title", displayTitle);
                initExtra.put("speed_str", "جاري الاتصال بالمصدر...");
            } catch (Exception ignored) {
            }
            sendTaskProgress(taskId, "downloading", 1f, "جاري الاتصال بالمصدر...", initExtra, 0);

            boolean strictDirectFile = isFile || (cached != null && cached.optBoolean("is_direct_file", false));
            if (strictDirectFile || isDirectHttpStreamEligible(activeUrl, option, isAudio, isPlaylist)) {
                try {
                    File directOut = downloadDirectHttpAndroid(
                        activeUrl, downloadRoot,
                        displayTitle,
                        extension, activeReferer, activeCookies, option.optString("proxy", ""),
                        runToken, strictDirectFile, taskId
                    );
                    emitDirectDownloadComplete(taskId, directOut, isFile ? "video" : (isAudio ? "audio" : "video"), startedAt, displayTitle);
                    return;
                } catch (Exception fastErr) {
                    if (strictDirectFile || cancelledTasks.contains(taskId)) {
                        throw fastErr;
                    }
                    Log.w(TAG, "Direct HTTP stream fast-path fell back to yt-dlp", fastErr);
                }
            }

            if (cancelledTasks.contains(taskId)) {
                sendTaskProgress(taskId, "cancelled", 0, "تم إلغاء التنزيل", null, 0);
                return;
            }
            ensureFfmpegReady();
            File cachedInfoFile = getCachedInfoJsonFile(targetUrl, option, isPlaylist);

            String pid = "sdn-" + taskId + "-" + runToken;
            activeProcessIds.put(taskId, pid);
            final long[] lastTaskUiAt = {0L};
            Function3<Float, Long, String, Unit> callback = (progress, eta, line) -> {
                long now = System.currentTimeMillis();
                float value = progress == null ? 0 : progress;
                if (now - lastTaskUiAt[0] < 350 && value < 99.5f) {
                    return Unit.INSTANCE;
                }
                lastTaskUiAt[0] = now;
                JSONObject extra = new JSONObject();
                try {
                    extra.put("task_id", taskId);
                    if (!displayTitle.isEmpty() && !"SDN_Media".equals(displayTitle) && !displayTitle.startsWith("http")) {
                        extra.put("item_title", displayTitle);
                    }
                    extra.put("eta_str", eta != null ? eta + " ثانية" : "");
                    extra.put("speed_str", line == null ? "" : line);
                } catch (Exception ignored) {
                }
                sendTaskProgress(taskId, "downloading", value, "جاري التنزيل", extra, 0);
                updateDownloadService(displayTitle, Math.round(value) + "%", Math.round(value));
                return Unit.INSTANCE;
            };

            try {
                YoutubeDLRequest request = buildConfiguredYtdlpRequest(
                    activeUrl, cachedInfoFile, option, isAudio, extension, downloadRoot,
                    isPlaylist, qualityTag, runToken, targetUrl, activeReferer, activeCookies
                );
                try {
                    YoutubeDL.getInstance().execute(request, pid, callback);
                } catch (Exception cachedErr) {
                    if (cachedInfoFile != null && !cancelledTasks.contains(taskId)) {
                        infoJsonCache.remove(targetUrl);
                        Log.w(TAG, "Cached info_json run failed, retrying live extraction", cachedErr);
                        YoutubeDLRequest liveRequest = buildConfiguredYtdlpRequest(
                            activeUrl, null, option, isAudio, extension, downloadRoot,
                            isPlaylist, qualityTag, runToken, targetUrl, activeReferer, activeCookies
                        );
                        YoutubeDL.getInstance().execute(liveRequest, pid, callback);
                    } else {
                        throw cachedErr;
                    }
                }
            } catch (Exception ytdlpErr) {
                if (cancelledTasks.contains(taskId) || isYouTubeUrl(targetUrl) || isPlaylist) {
                    throw ytdlpErr;
                }
                if (cached == null) {
                    probeUniversalAndroid(targetUrl, option, option.optString("proxy", ""), null, 0);
                    cached = resolvedSourceCache.get(targetUrl);
                    if (cached == null) {
                        sniffMediaViaAndroidWebView(targetUrl);
                        cached = resolvedSourceCache.get(targetUrl);
                    }
                }
                String fallbackDirect = cached != null ? cached.optString("target_url", activeUrl) : activeUrl;
                String fallbackRef = cached != null ? cached.optString("referer", targetUrl) : activeReferer;
                String fallbackCookie = cached != null ? cached.optString("cookies", "") : activeCookies;
                String fallbackTitle = cached != null && !cached.optString("title", "").isEmpty() ? cached.optString("title") : displayTitle;
                if (fallbackDirect.toLowerCase(Locale.ROOT).matches(".*\\.(m3u8|mpd)([/?#&].*)?$")) {
                    YoutubeDLRequest streamReq = buildConfiguredYtdlpRequest(
                        fallbackDirect, null, option, isAudio, extension, downloadRoot,
                        false, qualityTag, runToken, targetUrl, fallbackRef, fallbackCookie
                    );
                    YoutubeDL.getInstance().execute(streamReq, pid, callback);
                } else {
                    File directOut = downloadDirectHttpAndroid(
                        fallbackDirect, downloadRoot,
                        fallbackTitle,
                        isAudio ? extension : (cached != null ? cached.optString("ext", extension) : extension),
                        fallbackRef, fallbackCookie, option.optString("proxy", ""), runToken, false, taskId
                    );
                    emitDirectDownloadComplete(taskId, directOut, isAudio ? "audio" : "video", startedAt, fallbackTitle);
                    return;
                }
            }
            List<File> outputFiles = findRunFiles(downloadRoot, runToken, startedAt);
            if (outputFiles.isEmpty()) throw new Exception("اكتمل الأمر لكن لم يتم العثور على الملف النهائي.");
            List<File> mediaOnlyFiles = new ArrayList<>();
            for (File f : outputFiles) {
                if (!isSubtitleFile(f)) mediaOnlyFiles.add(f);
            }
            File primaryFile = mediaOnlyFiles.isEmpty() ? outputFiles.get(0) : mediaOnlyFiles.get(0);

            List<String> exportedPaths = exportFinishedFiles(outputFiles);
            String primaryExported = exportedPaths.isEmpty() ? "" : exportedPaths.get(0);
            int primaryIdx = outputFiles.indexOf(primaryFile);
            if (primaryIdx >= 0 && primaryIdx < exportedPaths.size()) {
                primaryExported = exportedPaths.get(primaryIdx);
            }
            String resolvedTitle = isPlaylist ? displayTitle : cleanDisplayTitle(stripExtension(primaryFile.getName()), displayTitle, cachedInfoFile);

            JSONObject completed = new JSONObject();
            completed.put("task_id", taskId);
            completed.put("status", "complete");
            completed.put("count", exportedPaths.size());
            completed.put("is_playlist", isPlaylist);
            completed.put("media_type", isAudio ? "audio" : "video");
            completed.put("item_title", resolvedTitle);
            completed.put("directory", publicDirectoryLabel());
            completed.put("filepath", primaryExported);
            completed.put("elapsed", Math.round((System.currentTimeMillis() - startedAt) / 100.0) / 10.0);
            JSONArray filesJson = new JSONArray();
            for (int index = 0; index < exportedPaths.size(); index++) {
                JSONObject fileJson = new JSONObject();
                fileJson.put("filepath", exportedPaths.get(index));
                String perFileTitle = isPlaylist
                    ? cleanDisplayTitle(stripExtension(outputFiles.get(index).getName()), "", null)
                    : resolvedTitle;
                fileJson.put("title", perFileTitle);
                fileJson.put("playable_url", "");
                filesJson.put(fileJson);
            }
            completed.put("files", filesJson);
            dispatchJsonObjectCallback("updateProgress", completed);
        } catch (Exception exception) {
            Log.e(TAG, "Android yt-dlp download failed", exception);
            if (cancelledTasks.contains(taskId)) {
                sendTaskProgress(taskId, "cancelled", 0, "تم إلغاء التنزيل", null, 0);
            } else {
                sendTaskProgress(taskId, "error", 0, cleanAndroidError(exception), null, 0);
            }
        }
    }

    private File getYouTubeSessionCookieFile() {
        return new File(getFilesDir(), "sdn_youtube_cookies.txt");
    }

    private File getBrowserCookieFile() {
        return new File(getFilesDir(), "sdn_browser_cookies.txt");
    }

    private boolean isAllowedCookieFile(File f) {
        try {
            String can = f.getCanonicalPath();
            String imported = new File(getCacheDir(), "sdn_cookies.txt").getCanonicalPath();
            String yt = getYouTubeSessionCookieFile().getCanonicalPath();
            return can.equals(imported) || can.equals(yt);
        } catch (Exception ignored) {
            return false;
        }
    }

    private boolean hasYouTubeAuthCookie(String content) {
        if (content == null || content.isEmpty()) return false;
        if (content.contains("\t")) {
            for (String line : content.split("\n")) {
                if (line.startsWith("#") || !line.contains("\t")) continue;
                String[] parts = line.split("\t");
                if (parts.length >= 7) {
                    String dom = parts[0].toLowerCase(Locale.ROOT);
                    String name = parts[5].trim();
                    if ((dom.contains("youtube.com") || dom.contains("google.com"))
                        && (name.equals("LOGIN_INFO") || name.equals("SAPISID") || name.equals("SSID") || name.equals("__Secure-3PSID"))) {
                        return true;
                    }
                }
            }
            return false;
        }
        return content.contains("LOGIN_INFO=") || content.contains("SAPISID=") || content.contains("SSID=") || content.contains("__Secure-3PSID=");
    }

    private void applyAccessOptions(YoutubeDLRequest request, JSONObject option, String targetUrl) {
        String cookies = option.optString("cookies", "");
        File sessionFile = getYouTubeSessionCookieFile();
        boolean hasSession = sessionFile.isFile() && sessionFile.length() > 20;
        boolean targetIsYt = isYouTubeUrl(targetUrl);

        if ("youtube_login".equals(cookies)) {
            if (hasSession) request.addOption("--cookies", sessionFile.getAbsolutePath());
        } else if (cookies.isEmpty() || "none".equals(cookies)) {
            if (hasSession && targetIsYt) request.addOption("--cookies", sessionFile.getAbsolutePath());
        } else {
            File cookieFile = new File(cookies);
            if (cookieFile.isFile() && isAllowedCookieFile(cookieFile)) {
                request.addOption("--cookies", cookieFile.getAbsolutePath());
            } else if (hasSession && targetIsYt) {
                request.addOption("--cookies", sessionFile.getAbsolutePath());
            }
        }
        String proxy = option.optString("proxy", "").trim();
        if (!proxy.isEmpty()) request.addOption("--proxy", proxy);
    }

    private void showYouTubeLoginDialog() {
        runOnUiThread(() -> {
            if (isFinishing() || isDestroyed()) return;
            try {
                final Dialog dialog = new Dialog(this, android.R.style.Theme_Black_NoTitleBar_Fullscreen);
                LinearLayout layout = new LinearLayout(this);
                layout.setOrientation(LinearLayout.VERTICAL);

                LinearLayout topBar = new LinearLayout(this);
                topBar.setOrientation(LinearLayout.HORIZONTAL);
                topBar.setPadding(32, 32, 32, 32);
                topBar.setBackgroundColor(Color.parseColor("#0f0f0f"));

                TextView title = new TextView(this);
                title.setText("تسجيل الدخول إلى YouTube");
                title.setTextColor(Color.WHITE);
                title.setTextSize(16);
                title.setTypeface(null, Typeface.BOLD);
                LinearLayout.LayoutParams lpTitle = new LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1.0f);
                title.setLayoutParams(lpTitle);

                Button closeBtn = new Button(this);
                closeBtn.setText("إغلاق ✕");
                closeBtn.setTextColor(Color.parseColor("#ff5555"));
                closeBtn.setBackgroundColor(Color.TRANSPARENT);
                closeBtn.setOnClickListener(v -> dialog.dismiss());

                topBar.addView(title);
                topBar.addView(closeBtn);
                layout.addView(topBar);

                WebView webView = new WebView(this);
                webView.setLayoutParams(new LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.MATCH_PARENT
                ));
                WebSettings ws = webView.getSettings();
                ws.setJavaScriptEnabled(true);
                ws.setDomStorageEnabled(true);
                ws.setDatabaseEnabled(true);
                ws.setUserAgentString("Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Mobile Safari/537.36");

                CookieManager.getInstance().setAcceptCookie(true);
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.LOLLIPOP) {
                    CookieManager.getInstance().setAcceptThirdPartyCookies(webView, true);
                }

                webView.setWebViewClient(new WebViewClient() {
                    @Override
                    public void onPageFinished(WebView view, String url) {
                        super.onPageFinished(view, url);
                        String cookies = CookieManager.getInstance().getCookie("https://www.youtube.com");
                        if (cookies != null && hasYouTubeAuthCookie(cookies)) {
                            saveAndroidYouTubeCookies(cookies);
                            dialog.dismiss();
                            runOnUiThread(() -> {
                                if (bridge != null && bridge.getWebView() != null) {
                                    bridge.getWebView().evaluateJavascript("if (window.onYouTubeLoginComplete) window.onYouTubeLoginComplete(true);", null);
                                }
                            });
                        }
                    }
                });

                webView.loadUrl("https://accounts.google.com/ServiceLogin?service=youtube&continue=https%3A%2F%2Fwww.youtube.com%2F");
                layout.addView(webView);

                dialog.setOnDismissListener(d -> {
                    try {
                        webView.stopLoading();
                        webView.loadUrl("about:blank");
                        webView.destroy();
                    } catch (Exception ignored) {
                    }
                });
                dialog.setContentView(layout);
                dialog.show();
            } catch (Exception e) {
                Log.e(TAG, "Failed to show YouTube login dialog", e);
            }
        });
    }

    private void showYouTubeBrowserDialog(String startUrl) {
        runOnUiThread(() -> {
            if (isFinishing() || isDestroyed()) return;
            try {
                final Dialog dialog = new Dialog(this, android.R.style.Theme_Black_NoTitleBar_Fullscreen);
                final CopyOnWriteArrayList<String> detectedStreams = new CopyOnWriteArrayList<>();

                FrameLayout rootFrame = new FrameLayout(this);
                LinearLayout layout = new LinearLayout(this);
                layout.setOrientation(LinearLayout.VERTICAL);
                layout.setBackgroundColor(Color.parseColor("#070a13"));

                // Top Browser Bar (Back, URL/Search Input, Reload, Close)
                LinearLayout topBar = new LinearLayout(this);
                topBar.setOrientation(LinearLayout.HORIZONTAL);
                topBar.setGravity(Gravity.CENTER_VERTICAL);
                topBar.setPadding(16, 20, 16, 16);
                topBar.setBackgroundColor(Color.parseColor("#0f172a"));

                Button backBtn = new Button(this);
                backBtn.setText("◀");
                backBtn.setTextColor(Color.WHITE);
                backBtn.setBackgroundColor(Color.TRANSPARENT);
                backBtn.setMinimumWidth(0);
                backBtn.setPadding(18, 8, 18, 8);

                EditText urlEdit = new EditText(this);
                urlEdit.setSingleLine(true);
                urlEdit.setInputType(InputType.TYPE_TEXT_VARIATION_URI);
                urlEdit.setImeOptions(EditorInfo.IME_ACTION_GO);
                urlEdit.setTextColor(Color.WHITE);
                urlEdit.setHintTextColor(Color.parseColor("#64748b"));
                urlEdit.setHint("اكتب رابطاً أو ابحث...");
                urlEdit.setTextSize(13);
                urlEdit.setPadding(24, 14, 24, 14);
                urlEdit.setBackgroundColor(Color.parseColor("#1e293b"));
                urlEdit.setLayoutParams(new LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1.0f));

                Button reloadBtn = new Button(this);
                reloadBtn.setText("↻");
                reloadBtn.setTextColor(Color.parseColor("#38bdf8"));
                reloadBtn.setBackgroundColor(Color.TRANSPARENT);
                reloadBtn.setMinimumWidth(0);
                reloadBtn.setPadding(18, 8, 18, 8);

                Button closeBtn = new Button(this);
                closeBtn.setText("✕");
                closeBtn.setTextColor(Color.parseColor("#f43f5e"));
                closeBtn.setBackgroundColor(Color.TRANSPARENT);
                closeBtn.setMinimumWidth(0);
                closeBtn.setPadding(18, 8, 18, 8);
                closeBtn.setOnClickListener(v -> dialog.dismiss());

                topBar.addView(backBtn);
                topBar.addView(urlEdit);
                topBar.addView(reloadBtn);
                topBar.addView(closeBtn);
                layout.addView(topBar);

                ProgressBar loadBar = new ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal);
                loadBar.setLayoutParams(new LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 6));
                loadBar.setMax(100);
                loadBar.setVisibility(View.GONE);
                layout.addView(loadBar);

                WebView webView = new WebView(this);
                webView.setLayoutParams(new LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT, 0, 1.0f
                ));
                WebSettings ws = webView.getSettings();
                ws.setJavaScriptEnabled(true);
                ws.setDomStorageEnabled(true);
                ws.setDatabaseEnabled(true);
                ws.setMediaPlaybackRequiresUserGesture(false);
                ws.setUserAgentString(ANDROID_CHROME_UA);

                CookieManager.getInstance().setAcceptCookie(true);
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.LOLLIPOP) {
                    CookieManager.getInstance().setAcceptThirdPartyCookies(webView, true);
                }

                // Soft Floating Download Pill Button
                android.graphics.drawable.GradientDrawable fabBg = new android.graphics.drawable.GradientDrawable(
                    android.graphics.drawable.GradientDrawable.Orientation.LEFT_RIGHT,
                    new int[]{Color.parseColor("#38BDF8"), Color.parseColor("#6366F1")}
                );
                fabBg.setCornerRadius(999f);
                Button floatingDlBtn = new Button(this);
                floatingDlBtn.setText("⬇ تنزيل");
                floatingDlBtn.setTextColor(Color.WHITE);
                floatingDlBtn.setTextSize(14);
                floatingDlBtn.setTypeface(null, Typeface.BOLD);
                floatingDlBtn.setBackground(fabBg);
                floatingDlBtn.setPadding(42, 22, 42, 22);
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.LOLLIPOP) floatingDlBtn.setElevation(14f);
                FrameLayout.LayoutParams fabLp = new FrameLayout.LayoutParams(
                    FrameLayout.LayoutParams.WRAP_CONTENT, FrameLayout.LayoutParams.WRAP_CONTENT
                );
                fabLp.gravity = Gravity.BOTTOM | Gravity.START;
                fabLp.setMargins(28, 28, 28, 48);
                floatingDlBtn.setLayoutParams(fabLp);

                backBtn.setOnClickListener(v -> {
                    if (webView.canGoBack()) webView.goBack();
                });
                reloadBtn.setOnClickListener(v -> webView.reload());
                urlEdit.setOnEditorActionListener((tv, actionId, event) -> {
                    if (event != null && event.getAction() != android.view.KeyEvent.ACTION_DOWN) return true;
                    String raw = urlEdit.getText().toString().trim();
                    if (!raw.isEmpty()) {
                        String dest = raw.matches("^(?i)https?://.*")
                            ? raw
                            : (raw.contains(".") && !raw.contains(" ") ? "https://" + raw : "https://www.google.com/search?q=" + Uri.encode(raw));
                        detectedStreams.clear();
                        floatingDlBtn.setText("⬇ تحميل");
                        webView.loadUrl(dest);
                    }
                    return true;
                });

                floatingDlBtn.setOnClickListener(v -> {
                    String pageUrl = webView.getUrl();
                    if (pageUrl == null || pageUrl.isEmpty()) return;
                    try {
                        String domCookies = CookieManager.getInstance().getCookie(pageUrl);
                        if (domCookies != null && !domCookies.isEmpty()) {
                            saveDomainCookies(pageUrl, domCookies);
                        }
                    } catch (Exception ignored) {}

                    if (!detectedStreams.isEmpty() && !isYouTubeUrl(pageUrl)) {
                        String[] labels = new String[detectedStreams.size() + 1];
                        labels[0] = "🌐 تحميل الصفحة كاملة (تلقائي)";
                        for (int i = 0; i < detectedStreams.size(); i++) {
                            String su = detectedStreams.get(i);
                            String shortName = su.length() > 54 ? "..." + su.substring(su.length() - 50) : su;
                            labels[i + 1] = "🎬 بث مباشر #" + (i + 1) + ": " + shortName;
                        }
                        new android.app.AlertDialog.Builder(MainActivity.this)
                            .setTitle("🎯 الوسائط المكتشفة (" + detectedStreams.size() + ")")
                            .setItems(labels, (d, which) -> {
                                String chosen = (which == 0) ? pageUrl : detectedStreams.get(which - 1);
                                if (which > 0) {
                                    try {
                                        JSONObject meta = new JSONObject();
                                        meta.put("target_url", chosen);
                                        meta.put("referer", pageUrl);
                                        String cks = CookieManager.getInstance().getCookie(pageUrl);
                                        meta.put("cookies", cks == null ? "" : cks);
                                        meta.put("is_direct_file", false);
                                        meta.put("title", webView.getTitle() == null ? "SDN Video" : webView.getTitle());
                                        resolvedSourceCache.put(chosen, meta);
                                    } catch (Exception ignored) {}
                                }
                                dialog.dismiss();
                                if (bridge != null && bridge.getWebView() != null) {
                                    String js = "if (window.onBrowserQuickDownload) window.onBrowserQuickDownload(" + JSONObject.quote(chosen) + ", 'best');";
                                    bridge.getWebView().evaluateJavascript(js, null);
                                }
                            })
                            .show();
                    } else {
                        dialog.dismiss();
                        if (bridge != null && bridge.getWebView() != null) {
                            String js = "if (window.onBrowserQuickDownload) window.onBrowserQuickDownload(" + JSONObject.quote(pageUrl) + ", 'best');";
                            bridge.getWebView().evaluateJavascript(js, null);
                        }
                    }
                });

                webView.addJavascriptInterface(new Object() {
                    @JavascriptInterface
                    public void download_url(String url, String quality) {
                        download_url(url, quality, "single");
                    }

                    @JavascriptInterface
                    public void download_url(String url, String quality, String mode) {
                        runOnUiThread(() -> {
                            if (!isValidWebUrl(url)) return;
                            dialog.dismiss();
                            if (bridge != null && bridge.getWebView() != null) {
                                String js = "if (window.onBrowserQuickDownload) window.onBrowserQuickDownload("
                                    + JSONObject.quote(url.trim()) + ", "
                                    + JSONObject.quote(quality == null ? "best" : quality) + ", "
                                    + JSONObject.quote(mode != null ? mode : "single") + ");";
                                bridge.getWebView().evaluateJavascript(js, null);
                            }
                        });
                    }

                    @JavascriptInterface
                    public void send_to_main(String url) {
                        runOnUiThread(() -> {
                            if (!isValidWebUrl(url)) return;
                            dialog.dismiss();
                            if (bridge != null && bridge.getWebView() != null) {
                                String js = "if (window.onBrowserSendUrl) window.onBrowserSendUrl("
                                    + JSONObject.quote(url.trim()) + ");";
                                bridge.getWebView().evaluateJavascript(js, null);
                            }
                        });
                    }
                }, "pywebview_api");

                final String adBlockScript =
                    "(function() {" +
                    "  if (window.__sdn_mobile_adblock) return; window.__sdn_mobile_adblock = true;" +
                    "  var st = document.createElement('style');" +
                    "  st.textContent = '.video-ads, .ytp-ad-module, .ytp-ad-overlay-container, ytd-ad-slot-renderer, ytd-in-feed-ad-layout-renderer, #player-ads, .ytp-ad-player-overlay { display: none !important; }';" +
                    "  (document.head || document.documentElement).appendChild(st);" +
                    "  setInterval(function() {" +
                    "    var v = document.querySelector('video');" +
                    "    if (v && document.querySelector('.ad-showing, .ad-interrupting')) { v.muted = true; if (isFinite(v.duration) && v.duration > 0) v.currentTime = v.duration; }" +
                    "    var sk = document.querySelectorAll('.ytp-ad-skip-button, .ytp-ad-skip-button-modern, .ytp-skip-ad-button');" +
                    "    sk.forEach(function(b) { b.click(); });" +
                    "  }, 500);" +
                    "})();";

                webView.setWebChromeClient(new WebChromeClient() {
                    @Override
                    public void onProgressChanged(WebView view, int newProgress) {
                        if (newProgress >= 100) loadBar.setVisibility(View.GONE);
                        else {
                            loadBar.setVisibility(View.VISIBLE);
                            loadBar.setProgress(newProgress);
                        }
                    }
                });

                webView.setWebViewClient(new WebViewClient() {
                    @Override
                    public WebResourceResponse shouldInterceptRequest(WebView view, WebResourceRequest request) {
                        try {
                            String u = request.getUrl() != null ? request.getUrl().toString() : "";
                            String low = u.toLowerCase(Locale.ROOT);
                            if (!low.contains("doubleclick") && !low.contains("googlesyndication")
                                && !low.contains("exoclick") && !low.contains("juicyads")
                                && !low.contains("preview") && !low.contains("videos_screenshots")
                                && (low.matches(".*\\.(m3u8|mpd|mp4|webm|mov|m4v)([/?#&].*)?$") || low.contains("/get_file/"))) {
                                if (!detectedStreams.contains(u) && detectedStreams.size() < 15) {
                                    detectedStreams.add(0, u);
                                    runOnUiThread(() -> {
                                        floatingDlBtn.setText("⬇ تنزيل (" + detectedStreams.size() + ")");
                                    });
                                }
                            }
                        } catch (Exception ignored) {}
                        return super.shouldInterceptRequest(view, request);
                    }

                    @Override
                    public void onPageFinished(WebView view, String url) {
                        super.onPageFinished(view, url);
                        if (url != null) urlEdit.setText(url);
                        view.evaluateJavascript(adBlockScript, null);
                        String domCookies = CookieManager.getInstance().getCookie(url);
                        if (domCookies != null && !domCookies.isEmpty()) {
                            saveDomainCookies(url, domCookies);
                        }
                        String ytCookies = CookieManager.getInstance().getCookie("https://www.youtube.com");
                        if (ytCookies != null && (ytCookies.contains("LOGIN_INFO") || ytCookies.contains("SID") || ytCookies.contains("SAPISID") || ytCookies.contains("SSID") || ytCookies.contains("__Secure-3PSID"))) {
                            saveAndroidYouTubeCookies(ytCookies);
                            if (bridge != null && bridge.getWebView() != null) {
                                bridge.getWebView().evaluateJavascript("if (window.onYouTubeLoginComplete) window.onYouTubeLoginComplete(true);", null);
                            }
                        }
                    }
                });

                String loadUrl = (startUrl != null && isValidWebUrl(startUrl.trim())) ? startUrl.trim() : "https://www.youtube.com/";
                urlEdit.setText(loadUrl);
                webView.loadUrl(loadUrl);
                layout.addView(webView);
                rootFrame.addView(layout);
                rootFrame.addView(floatingDlBtn);

                dialog.setOnDismissListener(d -> {
                    try {
                        webView.stopLoading();
                        webView.loadUrl("about:blank");
                        webView.destroy();
                    } catch (Exception ignored) {
                    }
                });
                dialog.setContentView(rootFrame);
                dialog.show();
            } catch (Exception e) {
                Log.e(TAG, "Failed to show in-app sniffer browser dialog", e);
            }
        });
    }

    private void saveDomainCookies(String url, String rawCookies) {
        if (url == null || rawCookies == null || rawCookies.trim().isEmpty()) return;
        try {
            String host = Uri.parse(url).getHost();
            if (host == null || host.isEmpty()) return;
            String lowHost = host.toLowerCase(Locale.ROOT);
            if (lowHost.contains("youtube.com") || lowHost.contains("google.com")) return;
            boolean isIp = lowHost.matches("^\\d{1,3}(?:\\.\\d{1,3}){3}$") || lowHost.contains(":");
            String domain = isIp ? lowHost : (lowHost.startsWith("www.") ? "." + lowHost.substring(4) : "." + lowHost);
            File target = getBrowserCookieFile();
            Map<String, String> existingLines = new java.util.LinkedHashMap<>();
            if (target.isFile()) {
                try (java.io.BufferedReader br = new java.io.BufferedReader(new java.io.InputStreamReader(new FileInputStream(target), StandardCharsets.UTF_8))) {
                    String ln;
                    while ((ln = br.readLine()) != null) {
                        if (!ln.startsWith("#") && ln.contains("\t")) {
                            String[] parts = ln.split("\t");
                            if (parts.length >= 6) existingLines.put(parts[0] + "|" + parts[5], ln);
                        }
                    }
                }
            }
            long expiry = (System.currentTimeMillis() / 1000L) + (365L * 24L * 3600L);
            for (String pair : rawCookies.split(";")) {
                String trimmed = pair.trim();
                int eq = trimmed.indexOf('=');
                if (eq > 0) {
                    String name = trimmed.substring(0, eq).replaceAll("[\\t\\r\\n]+", "").trim();
                    String val = trimmed.substring(eq + 1).replaceAll("[\\t\\r\\n]+", "").trim();
                    if (!name.isEmpty()) {
                        existingLines.put(domain + "|" + name, domain + "\t" + (isIp ? "FALSE" : "TRUE") + "\t/\tTRUE\t" + expiry + "\t" + name + "\t" + val);
                    }
                }
            }
            StringBuilder sb = new StringBuilder("# Netscape HTTP Cookie File\n# Generated by SDN In-App Browser\n\n");
            for (String line : existingLines.values()) sb.append(line).append('\n');
            try (FileOutputStream fos = new FileOutputStream(target)) {
                fos.write(sb.toString().getBytes(StandardCharsets.UTF_8));
            }
            CookieManager.getInstance().flush();
        } catch (Exception ignored) {}
    }

    private void saveAndroidYouTubeCookies(String rawCookies) {
        if (rawCookies == null || rawCookies.trim().isEmpty()) return;
        StringBuilder sb = new StringBuilder();
        sb.append("# Netscape HTTP Cookie File\n");
        sb.append("# https://curl.haxx.se/rfc/cookie_spec.html\n");
        sb.append("# Generated by SDN Downloader on Android\n\n");

        long expiry = (System.currentTimeMillis() / 1000L) + (365L * 24L * 3600L);
        String[] pairs = rawCookies.split(";");
        for (String pair : pairs) {
            String trimmed = pair.trim();
            int eq = trimmed.indexOf('=');
            if (eq > 0) {
                String name = trimmed.substring(0, eq).replaceAll("[\\t\\r\\n]+", "").trim();
                String val = trimmed.substring(eq + 1).replaceAll("[\\t\\r\\n]+", "").trim();
                if (!name.isEmpty()) {
                    sb.append(".youtube.com\tTRUE\t/\tTRUE\t")
                      .append(expiry)
                      .append("\t")
                      .append(name)
                      .append("\t")
                      .append(val)
                      .append("\n");
                }
            }
        }
        try {
            File target = getYouTubeSessionCookieFile();
            try (FileOutputStream fos = new FileOutputStream(target)) {
                fos.write(sb.toString().getBytes(StandardCharsets.UTF_8));
            }
            CookieManager.getInstance().flush();
            Log.i(TAG, "Saved YouTube cookies on Android: " + target.getAbsolutePath());
        } catch (Exception e) {
            Log.e(TAG, "Error saving Android YouTube cookies", e);
        }
    }

    private void applyTrimOptions(YoutubeDLRequest request, JSONObject option) {
        String start = toHms(option.optString("trim_start", ""));
        String end = toHms(option.optString("trim_end", ""));
        if (start == null && end == null) return;
        String section = "*" + (start != null ? start : "00:00:00") + "-" + (end != null ? end : "inf");
        request.addOption("--download-sections", section);
    }

    private String toHms(String value) {
        if (value == null) return null;
        String trimmed = value.trim();
        if (trimmed.isEmpty()) return null;
        String[] parts = trimmed.split(":");
        try {
            int hours = 0, minutes = 0, seconds = 0;
            if (parts.length == 3) {
                hours = Integer.parseInt(parts[0].trim());
                minutes = Integer.parseInt(parts[1].trim());
                seconds = Integer.parseInt(parts[2].trim());
            } else if (parts.length == 2) {
                minutes = Integer.parseInt(parts[0].trim());
                seconds = Integer.parseInt(parts[1].trim());
            } else {
                seconds = Integer.parseInt(parts[0].trim());
            }
            if (hours < 0 || minutes < 0 || seconds < 0) return null;
            return String.format(Locale.US, "%02d:%02d:%02d", hours, minutes, seconds);
        } catch (Exception exception) {
            return null;
        }
    }

    private String buildOutputTemplate(File root, boolean isPlaylist, String qualityTag, String runToken) {
        if (isPlaylist) {
            return new File(
                root,
                "%(playlist_title|Playlist).120B/%(playlist_index)03d - %(title).150B [%(id)s] ["
                    + qualityTag + "] [" + runToken + "].%(ext)s"
            ).getAbsolutePath();
        }
        return new File(
            root,
            "%(title).170B [%(id)s] [" + qualityTag + "] [" + runToken + "].%(ext)s"
        ).getAbsolutePath();
    }

    private String fallbackFormat(JSONObject option, boolean isAudio) {
        if (isAudio) return "bestaudio/best";
        int height = option.optInt("quality", 0);
        String filter = height > 0 ? "[height<=" + height + "]" : "";
        return "bestvideo" + filter + "[ext=mp4]+bestaudio[ext=m4a]/bestvideo"
            + filter + "+bestaudio/best" + filter + "/best";
    }

    private File getWorkingDirectory() {
        File base = getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS);
        if (base == null) base = getFilesDir();
        return new File(base, PUBLIC_FOLDER_NAME);
    }

    private String publicDirectoryLabel() {
        return "Download/" + PUBLIC_FOLDER_NAME;
    }

    private List<String> exportFinishedFiles(List<File> files) {
        List<String> exportedPaths = new ArrayList<>();
        for (File file : files) {
            Uri exported = exportFinishedFile(file);
            if (exported != null) {
                exportedPaths.add(exported.toString());
                try {
                    // The working copy is no longer needed once exported.
                    if (!file.delete()) {
                        Log.w(TAG, "Could not remove working copy: " + file.getAbsolutePath());
                    }
                } catch (Exception ignored) {
                }
            } else {
                exportedPaths.add(Uri.fromFile(file).toString());
            }
        }
        return exportedPaths;
    }

    private Uri exportFinishedFile(File source) {
        Uri treeUri = getPersistedTreeUri();
        if (treeUri != null) {
            Uri copied = copyToDocumentTree(treeUri, source);
            if (copied != null) return copied;
            Log.w(TAG, "SAF export failed, falling back to public storage");
        }
        return copyToPublicStorage(source);
    }

    private Uri copyToDocumentTree(Uri treeUri, File source) {
        try {
            DocumentFile root = DocumentFile.fromTreeUri(this, treeUri);
            if (root == null || !root.canWrite()) return null;
            DocumentFile document = root.createFile(mimeTypeOf(source), source.getName());
            if (document == null) return null;
            try (InputStream input = new FileInputStream(source);
                 OutputStream output = getContentResolver().openOutputStream(document.getUri())) {
                if (output == null) throw new IOException("openOutputStream returned null");
                copyStream(input, output);
            } catch (Exception exception) {
                document.delete();
                throw exception;
            }
            return document.getUri();
        } catch (Exception exception) {
            Log.w(TAG, "copyToDocumentTree failed", exception);
            return null;
        }
    }

    private Uri copyToPublicStorage(File source) {
        if (Build.VERSION.SDK_INT >= 29) {
            ContentResolver resolver = getContentResolver();
            ContentValues values = new ContentValues();
            values.put(MediaStore.MediaColumns.DISPLAY_NAME, source.getName());
            values.put(MediaStore.MediaColumns.MIME_TYPE, mimeTypeOf(source));
            values.put(
                MediaStore.MediaColumns.RELATIVE_PATH,
                Environment.DIRECTORY_DOWNLOADS + "/" + PUBLIC_FOLDER_NAME
            );
            values.put(MediaStore.MediaColumns.IS_PENDING, 1);
            Uri uri = null;
            try {
                uri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values);
                if (uri == null) return null;
                try (InputStream input = new FileInputStream(source);
                     OutputStream output = resolver.openOutputStream(uri)) {
                    if (output == null) throw new IOException("openOutputStream returned null");
                    copyStream(input, output);
                }
                ContentValues done = new ContentValues();
                done.put(MediaStore.MediaColumns.IS_PENDING, 0);
                resolver.update(uri, done, null, null);
                return uri;
            } catch (Exception exception) {
                Log.w(TAG, "MediaStore export failed", exception);
                if (uri != null) {
                    try {
                        resolver.delete(uri, null, null);
                    } catch (Exception ignored) {
                    }
                }
                return null;
            }
        }

        if (!hasLegacyStoragePermission()) return null;
        try {
            File publicRoot = new File(
                Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS),
                PUBLIC_FOLDER_NAME
            );
            if (!publicRoot.exists() && !publicRoot.mkdirs()) return null;
            File destination = uniqueFile(publicRoot, source.getName());
            try (InputStream input = new FileInputStream(source);
                 OutputStream output = new FileOutputStream(destination)) {
                copyStream(input, output);
            }
            MediaScannerConnection.scanFile(
                this,
                new String[]{destination.getAbsolutePath()},
                null,
                null
            );
            return Uri.fromFile(destination);
        } catch (Exception exception) {
            Log.w(TAG, "Legacy public export failed", exception);
            return null;
        }
    }

    private File uniqueFile(File directory, String name) {
        File candidate = new File(directory, name);
        if (!candidate.exists()) return candidate;
        String base = stripExtension(name);
        String extension = extensionOf(name);
        for (int index = 1; index < 1000; index++) {
            String candidateName = base + " (" + index + ")" + (extension.isEmpty() ? "" : "." + extension);
            candidate = new File(directory, candidateName);
            if (!candidate.exists()) return candidate;
        }
        return new File(directory, base + "_" + System.currentTimeMillis()
            + (extension.isEmpty() ? "" : "." + extension));
    }

    private boolean hasLegacyStoragePermission() {
        return Build.VERSION.SDK_INT > 28
            || checkSelfPermission(Manifest.permission.WRITE_EXTERNAL_STORAGE) == PackageManager.PERMISSION_GRANTED;
    }

    private void requestRuntimePermissions() {
        runOnUiThread(() -> {
            try {
                List<String> missing = new ArrayList<>();
                if (Build.VERSION.SDK_INT >= 33
                    && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
                    missing.add(Manifest.permission.POST_NOTIFICATIONS);
                }
                if (Build.VERSION.SDK_INT >= 33
                    && checkSelfPermission(Manifest.permission.READ_MEDIA_AUDIO) != PackageManager.PERMISSION_GRANTED) {
                    missing.add(Manifest.permission.READ_MEDIA_AUDIO);
                }
                if (Build.VERSION.SDK_INT >= 33
                    && checkSelfPermission(Manifest.permission.READ_MEDIA_VIDEO) != PackageManager.PERMISSION_GRANTED) {
                    missing.add(Manifest.permission.READ_MEDIA_VIDEO);
                }
                if (Build.VERSION.SDK_INT <= 28
                    && checkSelfPermission(Manifest.permission.WRITE_EXTERNAL_STORAGE) != PackageManager.PERMISSION_GRANTED) {
                    missing.add(Manifest.permission.WRITE_EXTERNAL_STORAGE);
                }
                if (!missing.isEmpty()) {
                    requestPermissions(missing.toArray(new String[0]), REQUEST_CODE_PERMISSIONS);
                }
            } catch (Exception exception) {
                Log.w(TAG, "Permission request skipped", exception);
            }
        });
    }

    private void startDownloadService(String title) {
        try {
            Context appCtx = getApplicationContext();
            Intent intent = new Intent(appCtx, DownloadForegroundService.class);
            intent.setAction(DownloadForegroundService.ACTION_START);
            intent.putExtra(DownloadForegroundService.EXTRA_TITLE, title);
            intent.putExtra(DownloadForegroundService.EXTRA_TEXT, "يبدأ التنزيل الآن...");
            intent.putExtra(DownloadForegroundService.EXTRA_PERCENT, 0);
            if (Build.VERSION.SDK_INT >= 26) appCtx.startForegroundService(intent);
            else appCtx.startService(intent);
        } catch (Exception exception) {
            Log.w(TAG, "Foreground service start failed", exception);
        }
    }

    private void updateDownloadService(String title, String text, int percent) {
        long now = System.currentTimeMillis();
        if (now - lastNotifyAt < 1000) return;
        lastNotifyAt = now;
        try {
            Context appCtx = getApplicationContext();
            Intent intent = new Intent(appCtx, DownloadForegroundService.class);
            intent.setAction(DownloadForegroundService.ACTION_UPDATE);
            intent.putExtra(DownloadForegroundService.EXTRA_TITLE, title);
            intent.putExtra(DownloadForegroundService.EXTRA_TEXT, text);
            intent.putExtra(DownloadForegroundService.EXTRA_PERCENT, percent);
            appCtx.startService(intent);
        } catch (Exception ignored) {
        }
    }

    private void stopDownloadService() {
        if (ACTIVE_DOWNLOAD_COUNT.get() > 0 || updateBusy.get()) return;
        try {
            Context appCtx = getApplicationContext();
            appCtx.stopService(new Intent(appCtx, DownloadForegroundService.class));
        } catch (Exception ignored) {
        }
    }

    private List<File> findRunFiles(File root, String runToken, long startedAt) {
        List<File> result = new ArrayList<>();
        collectRunFiles(root, runToken, startedAt, result);
        result.sort(Comparator.comparing(File::getAbsolutePath));
        return result;
    }

    private void collectRunFiles(File directory, String runToken, long startedAt, List<File> result) {
        File[] children = directory.listFiles();
        if (children == null) return;
        for (File child : children) {
            if (child.isDirectory()) {
                collectRunFiles(child, runToken, startedAt, result);
            } else if (
                child.getName().contains(runToken)
                    && child.lastModified() >= startedAt - 5000
                    && isMediaFile(child)
            ) {
                result.add(child);
            }
        }
    }

    private JSONObject buildAudioLibraryJson() {
        JSONObject result = new JSONObject();
        try {
            List<JSONObject> tracks = new ArrayList<>();
            Set<String> seen = new HashSet<>();
            collectLocalAudioTracks(getWorkingDirectory(), tracks, seen);
            collectMediaStoreAudioTracks(tracks, seen);
            tracks.sort((left, right) -> Long.compare(
                right.optLong("modified", 0L),
                left.optLong("modified", 0L)
            ));

            JSONArray array = new JSONArray();
            int maximum = Math.min(tracks.size(), 2000);
            for (int index = 0; index < maximum; index++) {
                array.put(tracks.get(index));
            }
            result.put("tracks", array);
            result.put("folder", publicDirectoryLabel());
        } catch (Exception exception) {
            try {
                result.put("tracks", new JSONArray());
                result.put("error", exception.getLocalizedMessage());
            } catch (Exception ignored) {
            }
        }
        return result;
    }

    private void collectLocalAudioTracks(File directory, List<JSONObject> tracks, Set<String> seen) {
        if (directory == null || !directory.isDirectory()) return;
        File[] children = directory.listFiles();
        if (children == null) return;
        for (File child : children) {
            if (child.isDirectory()) {
                collectLocalAudioTracks(child, tracks, seen);
            } else if (isAudioFile(child)) {
                addAudioTrack(tracks, seen, child.getAbsolutePath(), child.getName(),
                    child.getParentFile() != null ? child.getParentFile().getName() : "الجهاز",
                    child.length(), child.lastModified());
            }
        }
    }

    private void collectMediaStoreAudioTracks(List<JSONObject> tracks, Set<String> seen) {
        Cursor cursor = null;
        try {
            ContentResolver resolver = getContentResolver();
            String[] projection;
            if (Build.VERSION.SDK_INT >= 29) {
                projection = new String[]{
                    MediaStore.Audio.Media._ID,
                    MediaStore.Audio.Media.DISPLAY_NAME,
                    MediaStore.Audio.Media.SIZE,
                    MediaStore.Audio.Media.DATE_MODIFIED,
                    MediaStore.Audio.Media.RELATIVE_PATH,
                };
            } else {
                projection = new String[]{
                    MediaStore.Audio.Media._ID,
                    MediaStore.Audio.Media.DISPLAY_NAME,
                    MediaStore.Audio.Media.SIZE,
                    MediaStore.Audio.Media.DATE_MODIFIED,
                    MediaStore.Audio.Media.DATA,
                };
            }
            cursor = resolver.query(
                MediaStore.Audio.Media.EXTERNAL_CONTENT_URI,
                projection,
                MediaStore.Audio.Media.SIZE + " > 0",
                null,
                MediaStore.Audio.Media.DATE_MODIFIED + " DESC"
            );
            if (cursor == null) return;
            int idIndex = cursor.getColumnIndex(MediaStore.Audio.Media._ID);
            int nameIndex = cursor.getColumnIndex(MediaStore.Audio.Media.DISPLAY_NAME);
            int sizeIndex = cursor.getColumnIndex(MediaStore.Audio.Media.SIZE);
            int dateIndex = cursor.getColumnIndex(MediaStore.Audio.Media.DATE_MODIFIED);
            int extraIndex = cursor.getColumnIndex(
                Build.VERSION.SDK_INT >= 29
                    ? MediaStore.Audio.Media.RELATIVE_PATH
                    : MediaStore.Audio.Media.DATA
            );
            while (cursor.moveToNext()) {
                String name = nameIndex >= 0 ? cursor.getString(nameIndex) : null;
                if (name == null || !isAudioName(name)) continue;
                long size = sizeIndex >= 0 ? cursor.getLong(sizeIndex) : 0;
                long modified = dateIndex >= 0 ? cursor.getLong(dateIndex) * 1000L : 0L;
                String path;
                if (Build.VERSION.SDK_INT >= 29) {
                    long id = idIndex >= 0 ? cursor.getLong(idIndex) : -1;
                    if (id < 0) continue;
                    path = ContentUris.withAppendedId(MediaStore.Audio.Media.EXTERNAL_CONTENT_URI, id).toString();
                } else {
                    path = extraIndex >= 0 ? cursor.getString(extraIndex) : null;
                    if (path == null || path.isEmpty()) continue;
                }
                String uploader = extraIndex >= 0 && Build.VERSION.SDK_INT < 29 && cursor.getString(extraIndex) != null
                    ? new File(cursor.getString(extraIndex)).getParent()
                    : null;
                addAudioTrack(tracks, seen, path, name, uploader == null ? "المكتبة" : uploader, size, modified);
            }
        } catch (Exception exception) {
            Log.w(TAG, "MediaStore audio query failed", exception);
        } finally {
            if (cursor != null) cursor.close();
        }
    }

    private void addAudioTrack(
        List<JSONObject> tracks,
        Set<String> seen,
        String path,
        String name,
        String uploader,
        long size,
        long modified
    ) {
        String key = name + "|" + size;
        if (!seen.add(key)) return;
        try {
            JSONObject track = new JSONObject();
            track.put("title", stripExtension(name));
            track.put("uploader", uploader == null ? "الجهاز" : uploader);
            track.put("url", path);
            track.put("filepath", path);
            track.put("format", extensionOf(name).toUpperCase(Locale.ROOT));
            track.put("size", size);
            track.put("modified", modified);
            track.put("thumbnail", "");
            tracks.add(track);
        } catch (Exception ignored) {
        }
    }

    private JSONObject buildVideoLibraryJson() {
        JSONObject result = new JSONObject();
        try {
            List<JSONObject> tracks = new ArrayList<>();
            Set<String> seen = new HashSet<>();
            collectLocalVideoTracks(getWorkingDirectory(), tracks, seen);
            collectMediaStoreVideoTracks(tracks, seen);
            tracks.sort((left, right) -> Long.compare(
                right.optLong("modified", 0L),
                left.optLong("modified", 0L)
            ));
            JSONArray array = new JSONArray();
            int maximum = Math.min(tracks.size(), 2000);
            for (int index = 0; index < maximum; index++) {
                array.put(tracks.get(index));
            }
            result.put("tracks", array);
            result.put("folder", publicDirectoryLabel());
        } catch (Exception exception) {
            try {
                result.put("tracks", new JSONArray());
                result.put("error", exception.getLocalizedMessage());
            } catch (Exception ignored) {
            }
        }
        return result;
    }

    private void collectLocalVideoTracks(File directory, List<JSONObject> tracks, Set<String> seen) {
        if (directory == null || !directory.isDirectory()) return;
        File[] children = directory.listFiles();
        if (children == null) return;
        for (File child : children) {
            if (child.isDirectory()) {
                collectLocalVideoTracks(child, tracks, seen);
            } else if (isVideoFile(child)) {
                addAudioTrack(tracks, seen, child.getAbsolutePath(), child.getName(),
                    child.getParentFile() != null ? child.getParentFile().getName() : "الجهاز",
                    child.length(), child.lastModified());
            }
        }
    }

    private void collectMediaStoreVideoTracks(List<JSONObject> tracks, Set<String> seen) {
        Cursor cursor = null;
        try {
            ContentResolver resolver = getContentResolver();
            String[] projection = Build.VERSION.SDK_INT >= 29
                ? new String[]{MediaStore.Video.Media._ID, MediaStore.Video.Media.DISPLAY_NAME, MediaStore.Video.Media.SIZE, MediaStore.Video.Media.DATE_MODIFIED, MediaStore.Video.Media.RELATIVE_PATH}
                : new String[]{MediaStore.Video.Media._ID, MediaStore.Video.Media.DISPLAY_NAME, MediaStore.Video.Media.SIZE, MediaStore.Video.Media.DATE_MODIFIED, MediaStore.Video.Media.DATA};
            cursor = resolver.query(
                MediaStore.Video.Media.EXTERNAL_CONTENT_URI,
                projection,
                MediaStore.Video.Media.SIZE + " > 0",
                null,
                MediaStore.Video.Media.DATE_MODIFIED + " DESC"
            );
            if (cursor == null) return;
            int idIndex = cursor.getColumnIndex(MediaStore.Video.Media._ID);
            int nameIndex = cursor.getColumnIndex(MediaStore.Video.Media.DISPLAY_NAME);
            int sizeIndex = cursor.getColumnIndex(MediaStore.Video.Media.SIZE);
            int dateIndex = cursor.getColumnIndex(MediaStore.Video.Media.DATE_MODIFIED);
            int extraIndex = cursor.getColumnIndex(Build.VERSION.SDK_INT >= 29 ? MediaStore.Video.Media.RELATIVE_PATH : MediaStore.Video.Media.DATA);
            while (cursor.moveToNext()) {
                String name = nameIndex >= 0 ? cursor.getString(nameIndex) : null;
                if (name == null || !isVideoName(name)) continue;
                long size = sizeIndex >= 0 ? cursor.getLong(sizeIndex) : 0;
                long modified = dateIndex >= 0 ? cursor.getLong(dateIndex) * 1000L : 0L;
                String path;
                if (Build.VERSION.SDK_INT >= 29) {
                    long id = idIndex >= 0 ? cursor.getLong(idIndex) : -1;
                    if (id < 0) continue;
                    path = ContentUris.withAppendedId(MediaStore.Video.Media.EXTERNAL_CONTENT_URI, id).toString();
                } else {
                    path = extraIndex >= 0 ? cursor.getString(extraIndex) : null;
                    if (path == null || path.isEmpty()) continue;
                }
                addAudioTrack(tracks, seen, path, name, "الفيديوهات", size, modified);
            }
        } catch (Exception exception) {
            Log.w(TAG, "MediaStore video query failed", exception);
        } finally {
            if (cursor != null) cursor.close();
        }
    }

    private File getUpdateApkFile(Context appCtx) {
        return new File(new File(appCtx.getCacheDir(), "updates"), "SDN_Update.apk");
    }

    private boolean isTrustedUpdateUrl(String url) {
        if (url == null || url.trim().isEmpty()) return false;
        try {
            Uri u = Uri.parse(url.trim());
            if (!"https".equalsIgnoreCase(u.getScheme())) return false;
            String host = u.getHost();
            return host != null && TRUSTED_UPDATE_HOSTS.contains(host.toLowerCase(Locale.ROOT));
        } catch (Exception ignored) {
            return false;
        }
    }

    private void downloadUpdateInternal(String url, String expectedSha256) {
        final Context appCtx = getApplicationContext();
        startDownloadService("تحديث تطبيق SDN");
        UPDATE_EXECUTOR.execute(() -> {
            File updatesDir = new File(appCtx.getCacheDir(), "updates");
            if (!updatesDir.exists() && !updatesDir.mkdirs()) {
                updateBusy.set(false);
                stopDownloadService();
                sendUpdateError("تعذر تجهيز مجلد التحديث");
                return;
            }
            File apkFile = getUpdateApkFile(appCtx);
            HttpURLConnection connection = null;
            boolean succeeded = false;
            try {
                if (expectedSha256 == null || expectedSha256.trim().isEmpty()) {
                    throw new IOException("تعذر التحقق من بصمة التحديث (SHA-256 مفقودة)");
                }
                NotificationManager mgr = (NotificationManager) appCtx.getSystemService(Context.NOTIFICATION_SERVICE);
                if (mgr != null) mgr.cancel(UPDATE_READY_NOTIFICATION_ID);

                connection = openFollowingRedirects(new URL(url));
                int status = connection.getResponseCode();
                if (status < 200 || status >= 300) {
                    throw new IOException("HTTP " + status);
                }
                long total = connection.getContentLengthLong();
                MessageDigest digest = MessageDigest.getInstance("SHA-256");
                long downloaded = 0L;
                long lastSent = 0L;
                try (InputStream input = connection.getInputStream();
                     FileOutputStream output = new FileOutputStream(apkFile)) {
                    byte[] buffer = new byte[64 * 1024];
                    int read;
                    while ((read = input.read(buffer)) != -1) {
                        output.write(buffer, 0, read);
                        digest.update(buffer, 0, read);
                        downloaded += read;
                        long now = System.currentTimeMillis();
                        if (now - lastSent > 400) {
                            lastSent = now;
                            int percent = total > 0 ? (int) (downloaded * 100 / total) : -1;
                            sendUpdateProgress(percent >= 0 ? percent : 50, downloaded, total);
                            String noteText = total > 0
                                ? String.format(Locale.US, "%d%% • %.1f / %.1f MB", Math.max(0, Math.min(percent, 100)), downloaded / (1024.0 * 1024.0), total / (1024.0 * 1024.0))
                                : String.format(Locale.US, "%.1f MB", downloaded / (1024.0 * 1024.0));
                            updateDownloadService("تحديث تطبيق SDN", noteText, percent);
                        }
                    }
                }
                if (apkFile.length() < 100_000L) {
                    throw new IOException("ملف التحديث غير مكتمل");
                }
                String actualSha = toHex(digest.digest());
                if (!actualSha.equalsIgnoreCase(expectedSha256.trim())) {
                    apkFile.delete();
                    sendUpdateError("فشل التحقق من بصمة ملف التحديث");
                    if (!appInForeground) postUpdateStatusNotification(appCtx, "❌ تعذر التحقق من التحديث", "اضغط هنا لإعادة المحاولة", false);
                    return;
                }
                android.content.pm.PackageInfo pkgInfo = appCtx.getPackageManager().getPackageArchiveInfo(apkFile.getAbsolutePath(), 0);
                if (pkgInfo == null || !appCtx.getPackageName().equals(pkgInfo.packageName)) {
                    apkFile.delete();
                    throw new IOException("حزمة التحديث لا تطابق معرّف التطبيق");
                }
                succeeded = true;
            } catch (Exception exception) {
                Log.e(TAG, "Update download failed", exception);
                apkFile.delete();
                String errMsg = "تعذر تنزيل التحديث: " + exception.getLocalizedMessage();
                sendUpdateError(errMsg);
                if (!appInForeground) {
                    postUpdateStatusNotification(appCtx, "❌ تعذر تنزيل التحديث", "اضغط هنا لإعادة المحاولة", false);
                }
            } finally {
                if (connection != null) connection.disconnect();
                updateBusy.set(false);
                stopDownloadService();
            }
            if (succeeded) {
                sendUpdateComplete();
                postUpdateStatusNotification(appCtx, "✅ التحديث جاهز للتثبيت", "اضغط هنا لتثبيت الإصدار الجديد من SDN الآن", true);
                if (appInForeground && !isFinishing() && !isDestroyed()) {
                    installApkFile(apkFile);
                }
            }
        });
    }

    private void postUpdateStatusNotification(Context appCtx, String title, String body, boolean readyToInstall) {
        try {
            NotificationManager manager = (NotificationManager) appCtx.getSystemService(Context.NOTIFICATION_SERVICE);
            if (manager == null) return;
            if (Build.VERSION.SDK_INT >= 26) {
                NotificationChannel channel = new NotificationChannel(
                    UPDATE_READY_CHANNEL_ID,
                    "تحديثات SDN",
                    NotificationManager.IMPORTANCE_HIGH
                );
                channel.setDescription("إشعار جاهزية التحديث للتثبيت الفوري");
                manager.createNotificationChannel(channel);
            }
            Intent tapIntent = new Intent(appCtx, MainActivity.class);
            if (readyToInstall) {
                tapIntent.setAction("com.sdn.downloader.ultra.ACTION_INSTALL_UPDATE");
                tapIntent.putExtra(EXTRA_INSTALL_UPDATE_PENDING, true);
            } else {
                tapIntent.setAction(Intent.ACTION_MAIN);
            }
            tapIntent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
            int piFlags = PendingIntent.FLAG_UPDATE_CURRENT | (Build.VERSION.SDK_INT >= 23 ? PendingIntent.FLAG_IMMUTABLE : 0);
            PendingIntent pendingIntent = PendingIntent.getActivity(appCtx, UPDATE_READY_NOTIFICATION_ID, tapIntent, piFlags);
            int iconRes = readyToInstall ? android.R.drawable.stat_sys_download_done : android.R.drawable.stat_notify_error;
            Notification notification = new NotificationCompat.Builder(appCtx, UPDATE_READY_CHANNEL_ID)
                .setSmallIcon(iconRes)
                .setContentTitle(title)
                .setContentText(body)
                .setPriority(NotificationCompat.PRIORITY_HIGH)
                .setCategory(NotificationCompat.CATEGORY_STATUS)
                .setDefaults(Notification.DEFAULT_ALL)
                .setAutoCancel(true)
                .setContentIntent(pendingIntent)
                .build();
            manager.notify(UPDATE_READY_NOTIFICATION_ID, notification);
        } catch (Exception exception) {
            Log.w(TAG, "Update status notification failed", exception);
        }
    }

    private HttpURLConnection openFollowingRedirects(URL initialUrl) throws IOException {
        URL current = initialUrl;
        Set<String> visited = new HashSet<>();
        for (int hop = 0; hop < 8; hop++) {
            if (!isTrustedUpdateUrl(current.toString())) {
                throw new IOException("مصدر التحديث غير موثوق: " + current.getHost());
            }
            if (!visited.add(current.toString())) {
                throw new IOException("Redirect loop detected");
            }
            HttpURLConnection connection = (HttpURLConnection) current.openConnection();
            connection.setInstanceFollowRedirects(false);
            connection.setConnectTimeout(20000);
            connection.setReadTimeout(60000);
            connection.setRequestProperty("User-Agent", "SDN-Downloader-Ultra");
            int status = connection.getResponseCode();
            if (status >= 300 && status < 400) {
                String location = connection.getHeaderField("Location");
                connection.disconnect();
                if (location == null || location.trim().isEmpty()) {
                    throw new IOException("HTTP " + status);
                }
                current = new URL(current, location.trim());
                continue;
            }
            return connection;
        }
        throw new IOException("Too many redirects");
    }

    private void installApkFile(File apkFile) {
        runOnUiThread(() -> {
            try {
                if (Build.VERSION.SDK_INT >= 26 && !getPackageManager().canRequestPackageInstalls()) {
                    getPreferences(Context.MODE_PRIVATE).edit().putBoolean(PREFS_PENDING_UPDATE_INSTALL, true).apply();
                    Intent settingsIntent = new Intent(
                        Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                        Uri.parse("package:" + getPackageName())
                    );
                    settingsIntent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                    startActivity(settingsIntent);
                    Toast.makeText(
                        this,
                        "اسمح بتثبيت التطبيقات من SDN ثم ارجع وسيتابع التثبيت تلقائياً",
                        Toast.LENGTH_LONG
                    ).show();
                    return;
                }
                getPreferences(Context.MODE_PRIVATE).edit().putBoolean(PREFS_PENDING_UPDATE_INSTALL, false).apply();
                NotificationManager mgr = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
                if (mgr != null) mgr.cancel(UPDATE_READY_NOTIFICATION_ID);
                Uri apkUri = FileProvider.getUriForFile(this, getPackageName() + ".fileprovider", apkFile);
                Intent installIntent = new Intent(Intent.ACTION_VIEW);
                installIntent.setDataAndType(apkUri, "application/vnd.android.package-archive");
                installIntent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_GRANT_READ_URI_PERMISSION);
                startActivity(installIntent);
            } catch (Exception exception) {
                Log.e(TAG, "APK install intent failed", exception);
                sendUpdateError("تعذر فتح مثبّت الحزمة: " + exception.getLocalizedMessage());
            }
        });
    }

    private void sendUpdateProgress(int percent, long downloaded, long total) {
        JSONObject payload = new JSONObject();
        try {
            payload.put("status", "downloading");
            payload.put("kind", "android");
            payload.put("pct", percent);
            payload.put("downloaded", downloaded);
            payload.put("total", total);
        } catch (Exception ignored) {
        }
        dispatchJsonObjectCallback("onUpdateProgress", payload);
    }

    private void sendUpdateComplete() {
        JSONObject payload = new JSONObject();
        try {
            payload.put("status", "complete");
            payload.put("kind", "android");
        } catch (Exception ignored) {
        }
        dispatchJsonObjectCallback("onUpdateProgress", payload);
    }

    private void sendUpdateError(String message) {
        JSONObject payload = new JSONObject();
        try {
            payload.put("status", "error");
            payload.put("kind", "android");
            payload.put("error", message);
        } catch (Exception ignored) {
        }
        dispatchJsonObjectCallback("onUpdateProgress", payload);
    }

    private String toHex(byte[] bytes) {
        StringBuilder builder = new StringBuilder(bytes.length * 2);
        for (byte value : bytes) {
            builder.append(Character.forDigit((value >> 4) & 0xF, 16));
            builder.append(Character.forDigit(value & 0xF, 16));
        }
        return builder.toString();
    }

    private Uri getPersistedTreeUri() {
        try {
            String stored = getPreferences(Context.MODE_PRIVATE).getString(PREFS_TREE_URI, null);
            if (stored == null || stored.isEmpty()) return null;
            return Uri.parse(stored);
        } catch (Exception exception) {
            return null;
        }
    }

    private void sendProgress(
        String status,
        float percent,
        String message,
        JSONObject extra,
        int ignored
    ) {
        sendTaskProgress("", status, percent, message, extra, ignored);
    }

    private void sendTaskProgress(
        String taskId,
        String status,
        float percent,
        String message,
        JSONObject extra,
        int ignored
    ) {
        try {
            JSONObject payload = extra != null ? extra : new JSONObject();
            if (taskId != null && !taskId.isEmpty() && !payload.has("task_id")) payload.put("task_id", taskId);
            payload.put("status", status);
            payload.put("percent", percent);
            if ("error".equals(status) || "cancelled".equals(status)) payload.put("error", message);
            else if (message != null) payload.put("msg", message);
            dispatchJsonObjectCallback("updateProgress", payload);
        } catch (Exception ignoredException) {
        }
    }

    private JSONArray loadScheduledTasksJson() {
        try {
            String raw = getPreferences(Context.MODE_PRIVATE).getString(PREFS_SCHEDULED_TASKS, "[]");
            return new JSONArray(raw);
        } catch (Exception e) {
            return new JSONArray();
        }
    }

    private void saveScheduledTasksJson(JSONArray arr) {
        try {
            getPreferences(Context.MODE_PRIVATE).edit().putString(PREFS_SCHEDULED_TASKS, arr.toString()).apply();
        } catch (Exception ignored) {}
    }

    private void scheduleTaskTimer(String taskId, String url, String optionJson, long triggerAtMs) {
        try {
            ScheduledFuture<?> prev = scheduledFutures.remove(taskId);
            if (prev != null) prev.cancel(false);
            long delayMs = Math.max(500L, triggerAtMs - System.currentTimeMillis());
            ScheduledFuture<?> fut = schedulerExecutor.schedule(() -> {
                try {
                    JSONArray arr = loadScheduledTasksJson();
                    JSONArray next = new JSONArray();
                    for (int i = 0; i < arr.length(); i++) {
                        JSONObject item = arr.optJSONObject(i);
                        if (item != null && !taskId.equals(item.optString("task_id"))) next.put(item);
                    }
                    saveScheduledTasksJson(next);
                    runOnUiThread(() -> {
                        if (bridge != null && bridge.getWebView() != null) {
                            bridge.getWebView().evaluateJavascript(
                                "if (window.onScheduledTaskStarted) window.onScheduledTaskStarted(" + JSONObject.quote(taskId) + ");",
                                null
                            );
                        }
                    });
                    new AndroidBridge().downloadMedia(url, optionJson);
                } catch (Exception e) {
                    Log.w(TAG, "Scheduled task run failed", e);
                }
            }, delayMs, TimeUnit.MILLISECONDS);
            scheduledFutures.put(taskId, fut);
        } catch (Exception e) {
            Log.w(TAG, "scheduleTaskTimer failed", e);
        }
    }

    private void restoreScheduledDownloads() {
        try {
            JSONArray arr = loadScheduledTasksJson();
            for (int i = 0; i < arr.length(); i++) {
                JSONObject item = arr.optJSONObject(i);
                if (item == null) continue;
                String tid = item.optString("task_id");
                String u = item.optString("url");
                String opt = item.optString("option_json", "{}");
                long tAt = item.optLong("trigger_at_ms", 0L);
                if (!tid.isEmpty() && isValidWebUrl(u)) {
                    scheduleTaskTimer(tid, u, opt, tAt);
                }
            }
        } catch (Exception ignored) {}
    }

    private void dispatchJsonObjectCallback(String functionName, JSONObject payload) {
        runOnUiThread(() -> {
            if (bridge == null || bridge.getWebView() == null) return;
            String script = "if (typeof window." + functionName + " === 'function') { window."
                + functionName + "(" + payload + "); }";
            bridge.getWebView().evaluateJavascript(script, null);
        });
    }

    private void dispatchJsonStringCallback(String functionName, JSONObject payload) {
        runOnUiThread(() -> {
            if (bridge == null || bridge.getWebView() == null) return;
            String script = "if (typeof window." + functionName + " === 'function') { window."
                + functionName + "(" + JSONObject.quote(payload.toString()) + "); }";
            bridge.getWebView().evaluateJavascript(script, null);
        });
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (resultCode != Activity.RESULT_OK || data == null) return;

        if (requestCode == REQUEST_CODE_PICK_FOLDER) {
            Uri treeUri = data.getData();
            if (treeUri == null) return;
            try {
                getContentResolver().takePersistableUriPermission(
                    treeUri,
                    Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_GRANT_WRITE_URI_PERMISSION
                );
            } catch (Exception ignored) {
            }
            SharedPreferences preferences = getPreferences(Context.MODE_PRIVATE);
            preferences.edit().putString(PREFS_TREE_URI, treeUri.toString()).apply();
            String path = treeUri.getLastPathSegment();
            if (path != null && path.contains(":")) path = path.substring(path.indexOf(":") + 1);
            sendFolderPathToWebView(path != null && !path.isEmpty() ? path : treeUri.getPath());
        } else if (requestCode == REQUEST_CODE_PICK_COOKIE) {
            Uri sourceUri = data.getData();
            if (sourceUri == null) return;
            try {
                File cookieFile = new File(getCacheDir(), "sdn_cookies.txt");
                try (InputStream input = getContentResolver().openInputStream(sourceUri);
                     FileOutputStream output = new FileOutputStream(cookieFile)) {
                    if (input == null) throw new IOException("openInputStream returned null");
                    copyStream(input, output);
                }
                sendCookiePathToWebView(cookieFile.getAbsolutePath());
            } catch (Exception exception) {
                Log.w(TAG, "Cookie import failed", exception);
                runOnUiThread(() -> Toast.makeText(
                    this,
                    "❌ تعذر قراءة ملف الكوكيز",
                    Toast.LENGTH_SHORT
                ).show());
            }
        } else if (requestCode == REQUEST_CODE_PICK_BATCH) {
            Uri sourceUri = data.getData();
            if (sourceUri == null) return;
            try (InputStream input = getContentResolver().openInputStream(sourceUri)) {
                if (input == null) return;
                ByteArrayOutputStream bos = new ByteArrayOutputStream();
                copyStream(input, bos);
                String text = new String(bos.toByteArray(), java.nio.charset.StandardCharsets.UTF_8);
                JSONArray urls = new JSONArray();
                Matcher m = URL_PATTERN.matcher(text);
                while (m.find() && urls.length() < 5000) {
                    String found = m.group().trim();
                    urls.put(found);
                }
                runOnUiThread(() -> {
                    if (bridge != null && bridge.getWebView() != null) {
                        bridge.getWebView().evaluateJavascript(
                            "if (window.handleBatchTxtUrls) window.handleBatchTxtUrls(" + urls.toString() + ");",
                            null
                        );
                    }
                });
            } catch (Exception exception) {
                Log.w(TAG, "Batch txt import failed", exception);
            }
        }
    }

    private void sendFolderPathToWebView(String folderPath) {
        JSONObject payload = new JSONObject();
        try {
            payload.put("path", folderPath == null ? "" : folderPath);
        } catch (Exception ignored) {
        }
        runOnUiThread(() -> {
            if (bridge == null || bridge.getWebView() == null) return;
            String script = "if (window.handleSelectedFolder) { window.handleSelectedFolder("
                + JSONObject.quote(payload.optString("path")) + "); }";
            bridge.getWebView().evaluateJavascript(script, null);
        });
    }

    private void sendCookiePathToWebView(String cookiePath) {
        runOnUiThread(() -> {
            if (bridge == null || bridge.getWebView() == null) return;
            String script = "if (window.handleCookieFileSelected) { window.handleCookieFileSelected("
                + JSONObject.quote(cookiePath) + "); }";
            bridge.getWebView().evaluateJavascript(script, null);
        });
    }

    private void handleIntent(Intent intent) {
        if (intent == null) return;
        if (intent.getBooleanExtra(EXTRA_INSTALL_UPDATE_PENDING, false)) {
            intent.removeExtra(EXTRA_INSTALL_UPDATE_PENDING);
            File apkFile = getUpdateApkFile(getApplicationContext());
            if (apkFile.isFile() && apkFile.length() > 100_000L) {
                installApkFile(apkFile);
            } else {
                sendUpdateError("ملف التحديث غير موجود أو تالف، أعد المحاولة");
            }
            return;
        }
        String action = intent.getAction();
        if (Intent.ACTION_SEND.equals(action)) {
            String type = intent.getType();
            if (type == null || !type.startsWith("text/")) return;
            String sharedText = intent.getStringExtra(Intent.EXTRA_TEXT);
            String extractedUrl = extractUrl(sharedText);
            if (extractedUrl == null) return;
            pendingSharedUrl = extractedUrl;
            sendUrlToWebView(extractedUrl);
        } else if (Intent.ACTION_SEND_MULTIPLE.equals(action)) {
            ArrayList<String> sharedTexts = intent.getStringArrayListExtra(Intent.EXTRA_TEXT);
            if (sharedTexts == null) return;
            for (String text : sharedTexts) {
                String extractedUrl = extractUrl(text);
                if (extractedUrl != null) {
                    pendingSharedUrl = extractedUrl;
                    sendUrlToWebView(extractedUrl);
                    return;
                }
            }
        }
    }

    private String extractUrl(String text) {
        if (text == null || text.isEmpty()) return null;
        Matcher matcher = URL_PATTERN.matcher(text);
        return matcher.find() ? matcher.group() : (isValidWebUrl(text) ? text.trim() : null);
    }

    private void sendUrlToWebView(String url) {
        runOnUiThread(() -> {
            if (bridge == null || bridge.getWebView() == null) return;
            String quoted = JSONObject.quote(url);
            String script = "if (window.handleSharedUrl) { window.handleSharedUrl(" + quoted
                + "); } else { window.pendingSharedUrl = " + quoted + "; }";
            bridge.getWebView().evaluateJavascript(script, null);
        });
    }

    private boolean isValidWebUrl(String url) {
        if (url == null) return false;
        try {
            Uri parsed = Uri.parse(url.trim());
            String host = parsed.getHost();
            return ("http".equalsIgnoreCase(parsed.getScheme()) || "https".equalsIgnoreCase(parsed.getScheme()))
                && host != null && !host.isEmpty();
        } catch (Exception exception) {
            return false;
        }
    }

    private String cleanAndroidError(Exception exception) {
        String message = exception.getLocalizedMessage();
        if (message == null || message.trim().isEmpty()) message = exception.toString();
        String chain = fullErrorChain(exception);
        String lower = (message + " | " + chain).toLowerCase(Locale.ROOT);
        if (lower.contains("unviewable") || lower.contains("this playlist type is unviewable")) {
            return "قائمة التشغيل هذه من نوع ميكس (Mix) أو خاصة وغير متاحة كقائمة.";
        }
        if (lower.contains("playlist does not exist")) {
            if (lower.contains("wl") || lower.contains("watch later")) {
                return "🔒 قائمة «المشاهدة لاحقاً» (Watch Later) خاصة بحسابك في يوتيوب ولا يمكن الوصول إليها بدون كوكيز. انقل الفيديوهات لقائمة جديدة (غير مدرجة أو عامة) أو أضف ملف cookies.txt.";
            }
            if (lower.contains("ll") || lower.contains("liked")) {
                return "🔒 قائمة «الفيديوهات التي أعجبتني» خاصة بحسابك الشخصي. انقل الفيديوهات لقائمة جديدة أو أضف ملف كوكيز.";
            }
            return "❌ قائمة التشغيل غير موجودة أو تم حذفها، أو أنها خاصة وتتطلب كوكيز مسجلة الدخول.";
        }
        if (Pattern.compile("(?i)(?:http\\s*(?:error|status)?\\s*:?\\s*403\\b|\\bforbidden\\b)").matcher(lower).find()) {
            return "خوادم المنصة رفضت الطلب مؤقتًا (HTTP 403: Forbidden). جرب جودة أخرى.";
        }
        if (Pattern.compile("(?i)(?:http\\s*(?:error|status)?\\s*:?\\s*429\\b|\\btoo many requests\\b)").matcher(lower).find()) {
            return "المنصة حدّت الطلبات مؤقتًا (HTTP 429). انتظر قليلًا أو استخدم الكوكيز/البروكسي.";
        }
        if (lower.contains("private video") || lower.contains("login required")
            || lower.contains("sign in to confirm")) {
            return "هذا المحتوى خاص أو يتطلب تسجيل الدخول. أضف ملف كوكيز من الإعدادات.";
        }
        if (lower.contains("unavailable")) return "هذا المحتوى غير متاح أو محذوف.";
        if (lower.contains("unsupported url")) return "لم يتم العثور على ملف أو صورة أو فيديو قابل للتنزيل في هذا الرابط.";
        if (lower.contains("redirect loop") || lower.contains("too many redirects")) {
            return "الموقع يعيد توجيه الرابط بشكل دائري مستمر (Redirect Loop) أو يحجب الطلبات الآلية.";
        }
        if (lower.contains("match filter") || lower.contains("does not pass filter")) {
            return "تم رفض البث المباشر حسب الإعدادات. فعّل خيار البث المباشر أولًا.";
        }
        if (lower.contains("10054") || lower.contains("forcibly closed") || lower.contains("econnreset")
            || lower.contains("connection reset") || lower.contains("unknownhost")
            || lower.contains("unable to resolve host") || lower.contains("handshake operation timed out")
            || lower.contains("sslhandshakeexception") || lower.contains("ssl connect error")
            || lower.contains("curl: (28)") || lower.contains("curl: (35)") || lower.contains("curl: (56)")
            || (lower.contains("handshake") && lower.contains("timed out"))) {
            return "🚫 الموقع محجوب على شبكتك أو تعذر الاتصال به (حجب DNS/TLS من مزود الإنترنت). شغّل VPN أو أضف Proxy في الإعدادات ثم أعد المحاولة.";
        }
        if (lower.contains("network") || lower.contains("connection") || lower.contains("timed out")) {
            return "تعذر الاتصال بالشبكة. تحقق من الإنترنت.";
        }
        return message.replaceAll("(?i)ERROR:\\s*(?:\\[.*?\\]\\s*)?", "").trim();
    }

    private String extractJsonObject(String output) {
        if (output == null) return "";
        int start = output.indexOf('{');
        int end = output.lastIndexOf('}');
        return start >= 0 && end > start ? output.substring(start, end + 1) : "";
    }

    private String sanitizeFileName(String value) {
        String safe = value == null ? "" : value.replaceAll("[\\\\/:*?\"<>|\\x00-\\x1f\\r\\n]+", "_").trim();
        if (safe.isEmpty()) return "SDN_Media";
        // Clamp to <= 160 UTF-8 bytes so Arabic/emoji names never trigger ENAMETOOLONG on 255-byte FS limits
        byte[] bytes = safe.getBytes(StandardCharsets.UTF_8);
        if (bytes.length <= 160) return safe;
        StringBuilder sb = new StringBuilder();
        int used = 0;
        for (int i = 0; i < safe.length(); ) {
            int cp = safe.codePointAt(i);
            int len = Character.charCount(cp);
            int bLen = new String(Character.toChars(cp)).getBytes(StandardCharsets.UTF_8).length;
            if (used + bLen > 160) break;
            sb.appendCodePoint(cp);
            used += bLen;
            i += len;
        }
        String clamped = sb.toString().trim();
        return clamped.isEmpty() ? "SDN_Media" : clamped;
    }

    private boolean isAllowedMediaFile(File file) {
        if (file == null) return false;
        try {
            String can = file.getCanonicalPath();
            File[] roots = new File[]{
                getWorkingDirectory(),
                new File(Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS), PUBLIC_FOLDER_NAME),
                new File(getFilesDir(), PUBLIC_FOLDER_NAME),
            };
            for (File root : roots) {
                if (root == null) continue;
                String rCan = root.getCanonicalPath();
                if (can.equals(rCan) || can.startsWith(rCan + File.separator)) return true;
            }
        } catch (Exception ignored) {
        }
        return false;
    }

    private boolean isAllowedMediaUri(Uri uri) {
        if (uri == null || !"content".equalsIgnoreCase(uri.getScheme())) return false;
        String auth = uri.getAuthority();
        if (auth == null) return false;
        String lowAuth = auth.toLowerCase(Locale.ROOT);
        if (lowAuth.equals("media") || lowAuth.equals((getPackageName() + ".fileprovider").toLowerCase(Locale.ROOT))) {
            return true;
        }
        Uri treeUri = getPersistedTreeUri();
        return treeUri != null && auth.equalsIgnoreCase(treeUri.getAuthority());
    }

    private Uri resolveSafeMediaUri(String path) {
        if (path == null || path.trim().isEmpty()) return null;
        if (path.startsWith("content://")) {
            Uri uri = Uri.parse(path.trim());
            return isAllowedMediaUri(uri) ? uri : null;
        }
        File f = path.startsWith("file://") ? new File(Uri.parse(path.trim()).getPath()) : new File(path.trim());
        if (!f.isFile() || !isAllowedMediaFile(f)) return null;
        return FileProvider.getUriForFile(MainActivity.this, getPackageName() + ".fileprovider", f);
    }

    private String resolveMimeTypeForPath(String path) {
        String ext = extensionOf(path == null ? "" : path).toLowerCase(Locale.ROOT);
        int q = ext.indexOf('?');
        if (q >= 0) ext = ext.substring(0, q);
        if (ext.matches("mp3|m4a|aac|flac|ogg|opus|wav|wma")) return "audio/*";
        if (ext.matches("mp4|mkv|webm|mov|avi|m4v|flv|ts")) return "video/*";
        String mapped = MimeTypeMap.getSingleton().getMimeTypeFromExtension(ext);
        return mapped != null && !mapped.isEmpty() ? mapped : "*/*";
    }

    private boolean isVideoFile(File file) {
        return isVideoName(file == null ? "" : file.getName());
    }

    private boolean isVideoName(String name) {
        return extensionOf(name).toLowerCase(Locale.ROOT).matches("mp4|mkv|webm|mov|avi|m4v|flv|ts");
    }

    private boolean isSubtitleFile(File file) {
        return extensionOf(file == null ? "" : file.getName()).toLowerCase(Locale.ROOT).matches("srt|vtt|ass");
    }

    private String extensionOf(String name) {
        int dot = name == null ? -1 : name.lastIndexOf('.');
        return dot >= 0 && dot < name.length() - 1 ? name.substring(dot + 1) : "";
    }

    private String stripExtension(String name) {
        int dot = name == null ? -1 : name.lastIndexOf('.');
        return dot > 0 ? name.substring(0, dot) : (name == null ? "" : name);
    }

    private boolean isAudioFile(File file) {
        return isAudioName(file == null ? "" : file.getName());
    }

    private boolean isAudioName(String name) {
        return extensionOf(name).toLowerCase(Locale.ROOT).matches("mp3|m4a|aac|flac|ogg|opus|wav|wma");
    }

    private boolean isMediaFile(File file) {
        String extension = extensionOf(file.getName()).toLowerCase(Locale.ROOT);
        return extension.matches("mp4|mkv|webm|mov|avi|m4v|flv|ts|mp3|m4a|aac|flac|ogg|opus|wav|wma|srt|vtt|ass|pdf|zip|rar|7z|apk|jpg|jpeg|png|webp|gif");
    }

    private String mimeTypeOf(File file) {
        String extension = extensionOf(file.getName()).toLowerCase(Locale.ROOT);
        String mime = MimeTypeMap.getSingleton().getMimeTypeFromExtension(extension);
        if (mime != null && !mime.isEmpty()) return mime;
        if (isAudioName(file.getName())) return "audio/mpeg";
        if (extension.matches("mp4|mkv|webm|mov|avi")) return "video/mp4";
        return "application/octet-stream";
    }

    private void copyStream(InputStream input, OutputStream output) throws IOException {
        byte[] buffer = new byte[64 * 1024];
        int read;
        while ((read = input.read(buffer)) != -1) {
            output.write(buffer, 0, read);
        }
        output.flush();
    }

    private String fileNameOf(String path) {
        try {
            if (path.startsWith("content://")) {
                Uri uri = Uri.parse(path);
                String last = uri.getLastPathSegment();
                if (last != null && last.contains("/")) last = last.substring(last.lastIndexOf('/') + 1);
                return last == null ? "SDN_Media" : last;
            }
            if (path.startsWith("file://")) return new File(Uri.parse(path).getPath()).getName();
            return new File(path).getName();
        } catch (Exception exception) {
            return "SDN_Media";
        }
    }
}
