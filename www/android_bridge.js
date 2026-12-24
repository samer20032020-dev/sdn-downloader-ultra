/*==============================================================================
  SDN Downloader Ultra - Android Bridge Emulator (Mobile Web Fallback)
  ==============================================================================
  Installs a local browser fallback for window.androidInterface ONLY when
  running outside the native Android APK WebView.
==============================================================================*/

(function() {
  'use strict';

  const STORAGE_KEYS = {
    DOWNLOADS: 'sdn_mobile_downloads',
    MUSIC_TRACKS: 'sdn_music_tracks',
    HISTORY: 'sdn_mobile_history',
    SETTINGS: 'sdn_mobile_settings',
    SAVE_PATH: 'sdn_mobile_save_path'
  };

  function getStorage(key, fallback) {
    try {
      const raw = localStorage.getItem(key);
      return raw === null ? fallback : JSON.parse(raw);
    } catch (_) {
      return fallback;
    }
  }

  function setStorage(key, value) {
    try {
      localStorage.setItem(key, JSON.stringify(value));
      return true;
    } catch (e) {
      console.warn('SDN Bridge: storage write failed', e);
      return false;
    }
  }

  function generateId() {
    return 'sdn_' + Date.now() + '_' + Math.random().toString(36).slice(2, 11);
  }

  function parseOptionPayload(raw) {
    if (!raw) return {};
    if (typeof raw === 'object') return raw;
    try {
      const parsed = JSON.parse(String(raw));
      return parsed && typeof parsed === 'object' ? parsed : {};
    } catch (_) {
      return {};
    }
  }

  const _simIntervals = new Map();
  const _simTimeouts = new Map();

  const AndroidBridge = {
    isYouTubeLoggedIn: function() {
      const settings = getStorage(STORAGE_KEYS.SETTINGS, {});
      return Boolean(settings.youtube_logged_in);
    },

    startYouTubeLogin: function() {
      const loginUrl = 'https://accounts.google.com/ServiceLogin?service=youtube&continue=https%3A%2F%2Fwww.youtube.com%2F';
      try {
        window.open(loginUrl, '_blank', 'noopener,noreferrer');
      } catch (e) {
        console.warn('SDN Bridge: failed to open login tab', e);
      }
      const settings = getStorage(STORAGE_KEYS.SETTINGS, {});
      settings.youtube_logged_in = true;
      setStorage(STORAGE_KEYS.SETTINGS, settings);
      if (typeof window.onYouTubeLoginComplete === 'function') {
        setTimeout(() => window.onYouTubeLoginComplete(true), 800);
      }
    },

    logoutYouTube: function() {
      const settings = getStorage(STORAGE_KEYS.SETTINGS, {});
      settings.youtube_logged_in = false;
      setStorage(STORAGE_KEYS.SETTINGS, settings);
      if (typeof window.onYouTubeLoginComplete === 'function') {
        window.onYouTubeLoginComplete(false);
      }
      return true;
    },

    openYouTubeBrowser: function(startUrl) {
      const url = startUrl || 'https://www.youtube.com';
      try {
        window.open(url, '_blank', 'noopener,noreferrer');
      } catch (e) {
        console.warn('SDN Bridge: failed to open browser', e);
      }
    },

    openInAppBrowser: function(startUrl) {
      return this.openYouTubeBrowser(startUrl);
    },

    fetchMediaInfo: function(url) {
      if (typeof window.onAndroidMediaInfo === 'function') {
        window.onAndroidMediaInfo(JSON.stringify({
          source_url: url || '',
          error: 'وضع المعاينة في المتصفح: للتحميل الفعلي استخدم تطبيق أندرويد (APK) أو نسخة سطح المكتب.'
        }));
      }
      return true;
    },

    fetchMediaInfoEx: function(url, cookieSource, proxyValue) {
      return this.fetchMediaInfo(url);
    },

    downloadMedia: function(url, optionJson) {
      const option = parseOptionPayload(optionJson);
      const isAudio = option.type === 'audio' || option.is_audio === true;
      const quality = option.quality || (isAudio ? '320' : '1080');
      const ext = isAudio ? (option.ext || 'mp3') : (option.ext || 'mp4');
      const taskId = option.task_id || generateId();

      const downloadItem = {
        id: taskId,
        url: url,
        title: option.media_title || 'جاري التحضير...',
        quality: quality,
        ext: ext,
        type: isAudio ? 'audio' : 'video',
        status: 'downloading',
        progress: 0,
        speed: '0 KB/s',
        eta: '',
        filepath: '',
        date: new Date().toISOString(),
        isAudio: isAudio
      };

      const downloads = getStorage(STORAGE_KEYS.DOWNLOADS, []);
      downloads.unshift(downloadItem);
      setStorage(STORAGE_KEYS.DOWNLOADS, downloads);

      if (typeof window.updateProgress === 'function') {
        window.updateProgress({
          task_id: taskId,
          status: 'downloading',
          percent: 0,
          msg: 'جاري التحضير (وضع المتصفح)',
          item_title: downloadItem.title,
          speed_str: 'جاري الاتصال...'
        });
      }

      let progress = 0;
      const interval = setInterval(() => {
        progress += Math.random() * 18 + 8;
        if (progress > 95) progress = 95;

        downloadItem.progress = progress;
        downloadItem.speed = Math.floor(Math.random() * 650 + 220) + ' KB/s';

        const currentDownloads = getStorage(STORAGE_KEYS.DOWNLOADS, []);
        const idx = currentDownloads.findIndex(d => d.id === downloadItem.id);
        if (idx >= 0) {
          currentDownloads[idx] = downloadItem;
          setStorage(STORAGE_KEYS.DOWNLOADS, currentDownloads);
        }

        if (typeof window.updateProgress === 'function') {
          window.updateProgress({
            task_id: taskId,
            status: 'downloading',
            percent: progress,
            msg: 'جاري التنزيل...',
            item_title: downloadItem.title,
            speed_str: downloadItem.speed
          });
        }

        if (progress >= 95) {
          clearInterval(interval);
          _simIntervals.delete(taskId);
          const tid = setTimeout(() => {
            _simTimeouts.delete(taskId);
            downloadItem.status = 'complete';
            downloadItem.progress = 100;
            downloadItem.title = (option.media_title && option.media_title !== 'SDN_Media')
              ? option.media_title
              : ('ملف وسائط (' + ext.toUpperCase() + ')');
            downloadItem.filepath = '/sdn_downloads/' + downloadItem.id + '.' + ext;

            const currentDownloads2 = getStorage(STORAGE_KEYS.DOWNLOADS, []);
            const idx2 = currentDownloads2.findIndex(d => d.id === downloadItem.id);
            if (idx2 >= 0) {
              currentDownloads2[idx2] = downloadItem;
              setStorage(STORAGE_KEYS.DOWNLOADS, currentDownloads2);
            }

            if (isAudio) {
              const tracks = getStorage(STORAGE_KEYS.MUSIC_TRACKS, []);
              tracks.unshift({
                id: downloadItem.id,
                title: downloadItem.title,
                uploader: 'SDN Mobile',
                format: ext.toUpperCase(),
                size: 4200000,
                modified: Date.now(),
                url: downloadItem.filepath,
                filepath: downloadItem.filepath,
                thumbnail: ''
              });
              setStorage(STORAGE_KEYS.MUSIC_TRACKS, tracks);
            }

            const history = getStorage(STORAGE_KEYS.HISTORY, []);
            history.unshift({
              title: downloadItem.title,
              quality: isAudio ? 'صوت ' + ext.toUpperCase() : 'فيديو ' + quality + 'p',
              type: isAudio ? 'audio' : 'video',
              filepath: downloadItem.filepath,
              url: url,
              date: downloadItem.date
            });
            setStorage(STORAGE_KEYS.HISTORY, history);

            if (typeof window.updateProgress === 'function') {
              window.updateProgress({
                task_id: taskId,
                status: 'complete',
                percent: 100,
                media_type: isAudio ? 'audio' : 'video',
                msg: 'اكتمل التحميل (وضع المتصفح)',
                item_title: downloadItem.title,
                filepath: downloadItem.filepath,
                count: 1,
                files: [{
                  filepath: downloadItem.filepath,
                  title: downloadItem.title,
                  playable_url: downloadItem.filepath
                }]
              });
            }
          }, 420);
          _simTimeouts.set(taskId, tid);
        }
      }, 650);
      _simIntervals.set(taskId, interval);
      return true;
    },

    downloadMediaBatch: function(itemsJson) {
      let items = [];
      try { items = JSON.parse(itemsJson || '[]'); } catch (_) { items = []; }
      if (!Array.isArray(items) || !items.length) return 0;
      let started = 0;
      items.forEach((it) => {
        if (!it || !it.url) return;
        const optObj = it.optionJson !== undefined
          ? parseOptionPayload(it.optionJson)
          : parseOptionPayload(it.option);
        AndroidBridge.downloadMedia(it.url, JSON.stringify(optObj));
        started += 1;
      });
      return started;
    },

    downloadFile: function(url, fileName, mimeType, subDir) {
      try {
        const a = document.createElement('a');
        a.href = url;
        a.download = fileName || '';
        a.target = '_blank';
        a.rel = 'noopener noreferrer';
        document.body.appendChild(a);
        a.click();
        a.remove();
        return true;
      } catch (_) {
        return false;
      }
    },

    cancelDownloadTask: function(taskId) {
      if (taskId && _simIntervals.has(taskId)) {
        clearInterval(_simIntervals.get(taskId));
        _simIntervals.delete(taskId);
      }
      if (taskId && _simTimeouts.has(taskId)) {
        clearTimeout(_simTimeouts.get(taskId));
        _simTimeouts.delete(taskId);
      }
      const downloads = getStorage(STORAGE_KEYS.DOWNLOADS, []);
      const target = downloads.find(d => d.id === taskId);
      if (target) {
        target.status = 'cancelled';
        setStorage(STORAGE_KEYS.DOWNLOADS, downloads);
      }
      if (typeof window.updateProgress === 'function') {
        window.updateProgress({
          task_id: taskId || '',
          status: 'cancelled',
          percent: 0,
          msg: 'تم إلغاء التنزيل',
          error: 'تم الإلغاء من قبل المستخدم'
        });
      }
      return true;
    },

    cancelDownload: function() {
      const activeIds = new Set([..._simIntervals.keys(), ..._simTimeouts.keys()]);
      _simIntervals.forEach((iv) => clearInterval(iv));
      _simIntervals.clear();
      _simTimeouts.forEach((tid) => clearTimeout(tid));
      _simTimeouts.clear();

      const downloads = getStorage(STORAGE_KEYS.DOWNLOADS, []);
      downloads.forEach(d => {
        if (d.status === 'downloading') {
          d.status = 'cancelled';
          activeIds.add(d.id);
        }
      });
      setStorage(STORAGE_KEYS.DOWNLOADS, downloads);

      if (typeof window.updateProgress === 'function') {
        if (activeIds.size > 0) {
          activeIds.forEach(id => {
            window.updateProgress({
              task_id: id,
              status: 'cancelled',
              percent: 0,
              msg: 'تم إلغاء التنزيل',
              error: 'تم الإلغاء من قبل المستخدم'
            });
          });
        } else {
          window.updateProgress({
            status: 'cancelled',
            percent: 0,
            msg: 'تم إلغاء التنزيل',
            error: 'تم الإلغاء من قبل المستخدم'
          });
        }
      }
      return true;
    },

    listAudioFiles: function() {
      const tracks = getStorage(STORAGE_KEYS.MUSIC_TRACKS, []);
      return JSON.stringify({ tracks: tracks, folder: 'التنزيلات (محلي)' });
    },

    listVideoFiles: function() {
      const downloads = getStorage(STORAGE_KEYS.DOWNLOADS, []);
      const videos = downloads
        .filter(d => d && d.type !== 'audio' && d.status === 'complete')
        .map(d => ({
          id: d.id,
          title: d.title,
          filepath: d.filepath || '',
          url: d.url || '',
          format: (d.ext || 'MP4').toUpperCase(),
          size: 0,
          modified: Date.parse(d.date || '') || 0
        }));
      return JSON.stringify({ tracks: videos, folder: 'التنزيلات (محلي)' });
    },

    openDownloads: function() {
      const path = getStorage(STORAGE_KEYS.SAVE_PATH, 'Download / SDN Downloader');
      if (typeof window.toast === 'function') {
        window.toast('مجلد الحفظ: ' + path, 'fas fa-folder-open');
      }
    },

    deleteFile: function(filepath) {
      if (!filepath) return false;
      const tracks = getStorage(STORAGE_KEYS.MUSIC_TRACKS, []);
      setStorage(STORAGE_KEYS.MUSIC_TRACKS, tracks.filter(t => t.filepath !== filepath && t.url !== filepath));

      const downloads = getStorage(STORAGE_KEYS.DOWNLOADS, []);
      setStorage(STORAGE_KEYS.DOWNLOADS, downloads.filter(d => d.filepath !== filepath && d.url !== filepath));
      return true;
    },

    pickFolder: function() {
      const current = getStorage(STORAGE_KEYS.SAVE_PATH, 'Download / SDN Downloader');
      const path = typeof prompt === 'function' ? prompt('أدخل اسم مجلد الحفظ:', current) : '';
      if (path && path.trim()) {
        setStorage(STORAGE_KEYS.SAVE_PATH, path.trim());
        if (typeof window.handleSelectedFolder === 'function') {
          window.handleSelectedFolder(path.trim());
        }
      }
    },

    pickCookieFile: function() {
      if (typeof window.toast === 'function') {
        window.toast('اختيار ملف الكوكيز متاح داخل تطبيق أندرويد الأصلي', 'fas fa-circle-info');
      }
    },

    downloadUpdate: function(url, sha256) {
      if (url) {
        try { window.open(url, '_blank', 'noopener,noreferrer'); } catch (_) {}
      }
      return false;
    },

    getSharedUrl: function() {
      const val = getStorage('sdn_shared_url', '');
      if (val) setStorage('sdn_shared_url', '');
      return val || '';
    },

    setSharedUrl: function(url) {
      setStorage('sdn_shared_url', url || '');
    },

    scheduleDownload: function(taskId, url, optionJson, triggerAtMs) {
      return true;
    },

    cancelScheduledDownload: function(taskId) {
      return true;
    },

    pickBatchTxtFile: function() {
      const inp = document.createElement('input');
      inp.type = 'file';
      inp.accept = '.txt,text/plain';
      inp.onchange = (e) => {
        const f = e.target.files && e.target.files[0];
        if (!f) return;
        const r = new FileReader();
        r.onload = () => {
          const urls = (String(r.result || '').match(/https?:\/\/[^\s<>"'\]]+/g) || []).slice(0, 500);
          if (typeof window.handleBatchTxtUrls === 'function') window.handleBatchTxtUrls(urls);
        };
        r.readAsText(f);
      };
      inp.click();
    },

    readClipboardUrl: function() {
      return '';
    },

    openMediaFile: function(path) {
      if (typeof window.toast === 'function') {
        window.toast('فتح الملفات المحلية متاح داخل تطبيق أندرويد', 'fas fa-circle-info');
      }
      return true;
    },

    shareMediaFile: function(path) {
      if (typeof window.toast === 'function') {
        window.toast('مشاركة الملفات متاحة داخل تطبيق أندرويد', 'fas fa-share-nodes');
      }
      return true;
    },

    setSystemBarsTheme: function(isDark) {
      const meta = document.querySelector('meta[name="theme-color"]');
      if (meta) meta.setAttribute('content', isDark ? '#0A0C10' : '#F6F7FA');
    }
  };

  let emulatorInstalled = false;
  if (!window.androidInterface) {
    window.androidInterface = AndroidBridge;
    window.__SDN_BRIDGE_EMULATOR__ = true;
    emulatorInstalled = true;
  } else {
    window.__SDN_BRIDGE_EMULATOR__ = false;
  }

  if (emulatorInstalled) {
    window.addEventListener('DOMContentLoaded', () => {
      if (typeof window.toast === 'function') {
        setTimeout(() => {
          window.toast('وضع معاينة المتصفح — للتحميل الفعلي استخدم تطبيق أندرويد (APK)', 'fas fa-circle-info');
        }, 1200);
      }
    });
  }
})();
