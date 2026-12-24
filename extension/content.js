/* SDN Downloader Ultra — IDM-Style Floating Download Widget for Chrome & Edge
 * Appears smoothly on YouTube (videos, Shorts, playlists) and any site with a video player.
 */
(function () {
  'use strict';
  if (window.__sdn_ext_idm_loaded) return;
  window.__sdn_ext_idm_loaded = true;

  // Live confirmation handshake for SDN's local post-install setup wizard page
  try {
    var _h = (window.location.hostname || '').toLowerCase();
    var _p = String(window.location.port || '');
    if ((_h === '127.0.0.1' || _h === 'localhost') && _p === '4567') {
      document.documentElement.dataset.sdnExtActive = '1';
      window.postMessage({ type: 'SDN_EXT_INSTALLED' }, '*');
      return;
    }
  } catch (_) {}

  var SUPPORTED_HOSTS = [
    'youtube.com', 'youtu.be', 'tiktok.com', 'instagram.com',
    'facebook.com', 'fb.watch', 'x.com', 'twitter.com',
    'vimeo.com', 'dailymotion.com', 'twitch.tv', 'soundcloud.com',
    'reddit.com', 'bilibili.com', 'rumble.com', 'kick.com'
  ];

  var dismissedUrl = '';

  function isSupportedHost() {
    var h = (window.location.hostname || '').toLowerCase();
    for (var i = 0; i < SUPPORTED_HOSTS.length; i++) {
      if (h === SUPPORTED_HOSTS[i] || h.endsWith('.' + SUPPORTED_HOSTS[i])) return true;
    }
    return false;
  }

  function getMediaContext() {
    var href = window.location.href || '';
    var host = (window.location.hostname || '').toLowerCase();
    var path = window.location.pathname || '';
    var search = window.location.search || '';
    var isYT = host === 'youtube.com' || host.endsWith('.youtube.com') || host === 'youtu.be';

    var isWatch = isYT && (path.indexOf('/watch') !== -1 || search.indexOf('v=') !== -1);
    var isShorts = isYT && path.indexOf('/shorts/') !== -1;
    var isPlaylistPage = isYT && path.indexOf('/playlist') !== -1;
    var hasListParam = isYT && search.indexOf('list=') !== -1;
    var isPlaylist = isPlaylistPage || (isWatch && hasListParam);

    var video = document.querySelector('video');
    var hasPlayableVideo = Boolean(
      video &&
      (video.src || video.currentSrc || video.readyState > 0) &&
      (video.offsetWidth >= 200 || video.offsetHeight >= 140)
    );

    var active = false;
    if (isYT) {
      active = isWatch || isShorts || isPlaylistPage;
    } else if (isSupportedHost()) {
      active = hasPlayableVideo || /\/(video|reel|reels|p|watch|clips|status)\//i.test(path);
    } else {
      active = hasPlayableVideo;
    }

    var singleUrl = href;
    if (isWatch && hasListParam) {
      try {
        var u = new URL(href);
        var vId = u.searchParams.get('v');
        if (vId) singleUrl = 'https://www.youtube.com/watch?v=' + vId;
      } catch (_) {}
    }

    return {
      active: active,
      isYT: isYT,
      isWatch: isWatch,
      isShorts: isShorts,
      isPlaylist: isPlaylist,
      isPlaylistPage: isPlaylistPage,
      singleUrl: singleUrl,
      fullUrl: href
    };
  }

  function getPageTitle() {
    var ytTitle = document.querySelector('ytd-watch-metadata #title h1, h1.style-scope.ytd-watch-metadata, ytd-playlist-header-renderer h1');
    if (ytTitle && ytTitle.textContent && ytTitle.textContent.trim()) {
      return ytTitle.textContent.trim();
    }
    return (document.title || '').replace(/\s*-\s*YouTube$/i, '').trim();
  }

  function ensureStyles() {
    if (document.getElementById('sdn-ext-idm-css')) return;
    var style = document.createElement('style');
    style.id = 'sdn-ext-idm-css';
    style.textContent = [
      '#sdn-ext-idm-bar {',
      '  position: fixed; z-index: 2147483647; display: none; align-items: center; gap: 6px;',
      '  padding: 6px 11px 6px 9px; border-radius: 999px;',
      '  background: rgba(12, 18, 32, 0.48); backdrop-filter: blur(18px) saturate(165%); -webkit-backdrop-filter: blur(18px) saturate(165%);',
      '  border: 1px solid rgba(255, 255, 255, 0.22); color: #f8fafc;',
      '  box-shadow: 0 8px 24px rgba(4, 10, 24, 0.32); text-shadow: 0 1px 2px rgba(0, 0, 0, 0.6);',
      '  font-family: "Tajawal", "Segoe UI", system-ui, sans-serif; direction: rtl;',
      '  font-size: 12.5px; font-weight: 800; cursor: pointer; user-select: none;',
      '  transition: transform 0.16s ease, box-shadow 0.16s ease, border-color 0.16s ease, background 0.18s ease;',
      '}',
      '#sdn-ext-idm-bar:hover { background: rgba(14, 21, 37, 0.76); border-color: #60a5fa; box-shadow: 0 10px 28px rgba(59, 130, 246, 0.28); }',
      '.sdn-ext-orb { width: 22px; height: 22px; border-radius: 50%; background: linear-gradient(135deg, #3b82f6, #60a5fa); display: inline-flex; align-items: center; justify-content: center; color: #fff; font-size: 11px; flex-shrink: 0; }',
      '.sdn-ext-drag { color: rgba(147,197,253,0.45); cursor: grab; font-size: 12px; padding: 0 2px; }',
      '.sdn-ext-x { color: rgba(157,180,212,0.55); font-size: 11px; padding: 2px 5px; border-radius: 50%; margin-right: 2px; }',
      '.sdn-ext-x:hover { color: #fff; background: rgba(255,255,255,0.12); }',
      '#sdn-ext-idm-menu {',
      '  position: fixed; z-index: 2147483647; display: none; flex-direction: column; gap: 3px;',
      '  width: 288px; padding: 9px; border-radius: 18px;',
      '  background: rgba(12, 18, 32, 0.66); backdrop-filter: blur(22px) saturate(165%); -webkit-backdrop-filter: blur(22px) saturate(165%);',
      '  border: 1px solid rgba(255, 255, 255, 0.18); color: #f8fafc;',
      '  box-shadow: 0 14px 38px rgba(2, 6, 20, 0.46);',
      '  font-family: "Tajawal", "Segoe UI", system-ui, sans-serif; direction: rtl;',
      '}',
      '.sdn-ext-hdr { display: flex; align-items: center; justify-content: space-between; padding: 4px 8px 8px; border-bottom: 1px solid rgba(147,197,253,0.12); margin-bottom: 4px; font-size: 12.5px; font-weight: 800; }',
      '.sdn-ext-sec { font-size: 11px; color: #93c5fd; font-weight: 700; padding: 5px 9px 2px; }',
      '.sdn-ext-item { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 8px 10px; border-radius: 11px; font-size: 12.5px; font-weight: 700; cursor: pointer; color: #eff6ff; transition: background 0.14s ease; }',
      '.sdn-ext-item:hover { background: rgba(96, 165, 250, 0.16); }',
      '.sdn-ext-badge { font-size: 10.5px; font-weight: 800; padding: 2px 8px; border-radius: 999px; background: rgba(96, 165, 250, 0.16); color: #93c5fd; }',
      '.sdn-ext-div { height: 1px; background: rgba(147,197,253,0.11); margin: 4px 4px; }',
      '#sdn-ext-toast {',
      '  position: fixed; bottom: 24px; left: 50%; transform: translateX(-50%); z-index: 2147483647;',
      '  display: none; align-items: center; gap: 10px; padding: 10px 18px; border-radius: 999px;',
      '  background: rgba(12, 18, 32, 0.52); backdrop-filter: blur(18px) saturate(165%); -webkit-backdrop-filter: blur(18px) saturate(165%); border: 1px solid rgba(255, 255, 255, 0.22);',
      '  color: #f8fafc; text-shadow: 0 1px 2px rgba(0, 0, 0, 0.65); font-family: "Tajawal", "Segoe UI", system-ui, sans-serif; direction: rtl;',
      '  font-size: 13px; font-weight: 800; box-shadow: 0 10px 28px rgba(0, 0, 0, 0.34);',
      '}',
      '.sdn-ext-toast-btn { background: #3b82f6; color: #fff; border: none; border-radius: 999px; padding: 4px 11px; font-size: 11.5px; font-weight: 800; cursor: pointer; }'
    ].join('\n');
    (document.head || document.documentElement).appendChild(style);
  }

  var toastTimer = null;
  function showToast(msg, retryPayload) {
    var t = document.getElementById('sdn-ext-toast');
    if (!t) {
      t = document.createElement('div');
      t.id = 'sdn-ext-toast';
      (document.body || document.documentElement).appendChild(t);
    }
    t.textContent = '';
    var sp = document.createElement('span');
    sp.textContent = msg;
    t.appendChild(sp);

    if (retryPayload) {
      var btn = document.createElement('button');
      btn.className = 'sdn-ext-toast-btn';
      btn.textContent = 'تنزيل على أي حال ↻';
      btn.onclick = function (e) {
        e.stopPropagation();
        t.style.display = 'none';
        sendAction(Object.assign({}, retryPayload, { force: true }));
      };
      t.appendChild(btn);
    }

    t.style.display = 'flex';
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { t.style.display = 'none'; }, retryPayload ? 7500 : 4200);
  }

  function sendAction(payload) {
    try {
      chrome.runtime.sendMessage({ type: 'SDN_ACTION', payload: payload }, function (res) {
        if (chrome.runtime.lastError) {
          showToast('⚠️ أعد تحميل الصفحة أو تأكد من تفعيل الإضافة');
          return;
        }
        if (res && res.ok) {
          if (payload.action === 'cancel') showToast('🛑 تم إيقاف التنزيل في SDN');
          else if (payload.action === 'open_folder') showToast('📁 تم فتح مجلد التنزيلات');
          else if (payload.action === 'playlist_select') showToast('📋 تم فتح القائمة في SDN لتحديد المقاطع');
          else if (payload.action === 'fetch') showToast('↗ تم إرسال الرابط إلى تطبيق SDN');
          else showToast(payload.mode === 'playlist_all' ? '🚀 بدأ تنزيل كامل القائمة في SDN!' : '🚀 بدأ التنزيل الفوري في SDN!');
        } else if (res && res.duplicate) {
          showToast('⚠️ هذا المقطع محمّل مسبقاً في جهازك', payload);
        } else if (res && res.busy) {
          showToast('⚠️ يوجد تنزيل نشط حالياً في SDN — انتظر أو أوقفه');
        } else {
          showToast('⚠️ ' + ((res && res.error) || 'افتح برنامج SDN Downloader على جهازك أولاً'));
        }
      });
    } catch (_) {
      showToast('⚠️ تعذر الاتصال بتطبيق SDN');
    }
  }

  function getMenu() {
    var m = document.getElementById('sdn-ext-idm-menu');
    if (!m) {
      m = document.createElement('div');
      m.id = 'sdn-ext-idm-menu';
      (document.body || document.documentElement).appendChild(m);
      document.addEventListener('click', function (e) {
        var bar = document.getElementById('sdn-ext-idm-bar');
        if (m && !m.contains(e.target) && (!bar || !bar.contains(e.target))) {
          m.style.display = 'none';
        }
      });
    }
    return m;
  }

  function addItem(menu, text, badge, onClick) {
    var row = document.createElement('div');
    row.className = 'sdn-ext-item';
    var lbl = document.createElement('span');
    lbl.textContent = text;
    row.appendChild(lbl);
    if (badge) {
      var b = document.createElement('span');
      b.className = 'sdn-ext-badge';
      b.textContent = badge;
      row.appendChild(b);
    }
    row.onclick = function (e) {
      e.stopPropagation();
      menu.style.display = 'none';
      onClick();
    };
    menu.appendChild(row);
  }

  function openMenu(barEl, ctx) {
    var menu = getMenu();
    if (menu.style.display === 'flex') {
      menu.style.display = 'none';
      return;
    }
    menu.textContent = '';

    var title = getPageTitle();
    var hdr = document.createElement('div');
    hdr.className = 'sdn-ext-hdr';
    var hSpan = document.createElement('span');
    hSpan.textContent = ctx.isPlaylist ? '⚡ تنزيل القائمة عبر SDN' : '⚡ تنزيل فوري عبر SDN';
    var hX = document.createElement('span');
    hX.textContent = '✕';
    hX.style.cursor = 'pointer';
    hX.onclick = function (e) { e.stopPropagation(); menu.style.display = 'none'; };
    hdr.appendChild(hSpan);
    hdr.appendChild(hX);
    menu.appendChild(hdr);

    function addSec(txt) {
      var s = document.createElement('div');
      s.className = 'sdn-ext-sec';
      s.textContent = txt;
      menu.appendChild(s);
    }

    if (ctx.isPlaylist) {
      if (ctx.isWatch) {
        addSec('هذا الفيديو فقط:');
        addItem(menu, 'أفضل جودة متاحة', 'Best', function () { sendAction({ action: 'download', url: ctx.singleUrl, quality: 'best', mode: 'single', title: title }); });
        addItem(menu, 'فيديو 1080p Full HD', '1080p', function () { sendAction({ action: 'download', url: ctx.singleUrl, quality: '1080p', mode: 'single', title: title }); });
        addItem(menu, 'فيديو 720p HD', '720p', function () { sendAction({ action: 'download', url: ctx.singleUrl, quality: '720p', mode: 'single', title: title }); });
        addItem(menu, 'صوت MP3 نقي', 'MP3', function () { sendAction({ action: 'download', url: ctx.singleUrl, quality: 'mp3', mode: 'single', title: title }); });
      }
      addSec('قائمة التشغيل كاملة:');
      addItem(menu, 'تحميل كامل القائمة فيديو', 'All Video', function () { sendAction({ action: 'download', url: ctx.fullUrl, quality: 'best', mode: 'playlist_all', title: title }); });
      addItem(menu, 'تحميل كامل القائمة صوت MP3', 'All MP3', function () { sendAction({ action: 'download', url: ctx.fullUrl, quality: 'mp3', mode: 'playlist_all', title: title }); });
      addItem(menu, 'تحديد مقاطع معينة في SDN...', 'مخصص', function () { sendAction({ action: 'playlist_select', url: ctx.fullUrl, title: title }); });
    } else {
      addSec('اختر الجودة للتنزيل المباشر:');
      addItem(menu, 'أفضل جودة تلقائياً', 'Best', function () { sendAction({ action: 'download', url: ctx.singleUrl, quality: 'best', mode: 'single', title: title }); });
      addItem(menu, 'فيديو 1080p Full HD (MP4)', '1080p', function () { sendAction({ action: 'download', url: ctx.singleUrl, quality: '1080p', mode: 'single', title: title }); });
      addItem(menu, 'فيديو 720p HD (MP4)', '720p', function () { sendAction({ action: 'download', url: ctx.singleUrl, quality: '720p', mode: 'single', title: title }); });
      addItem(menu, 'فيديو 480p حجم خفيف', '480p', function () { sendAction({ action: 'download', url: ctx.singleUrl, quality: '480p', mode: 'single', title: title }); });
      addItem(menu, 'استخراج الصوت MP3 (320k)', 'MP3', function () { sendAction({ action: 'download', url: ctx.singleUrl, quality: 'mp3', mode: 'single', title: title }); });
    }

    var div = document.createElement('div');
    div.className = 'sdn-ext-div';
    menu.appendChild(div);

    addItem(menu, '🛑 إيقاف التنزيل الحالي', 'إيقاف', function () { sendAction({ action: 'cancel' }); });
    addItem(menu, '📁 فتح مجلد التنزيلات', 'مجلد', function () { sendAction({ action: 'open_folder' }); });
    addItem(menu, 'فتح الرابط في تطبيق SDN', '↗', function () { sendAction({ action: 'fetch', url: ctx.fullUrl }); });

    menu.style.display = 'flex';
    var rect = barEl.getBoundingClientRect();
    var mW = 288;
    var mH = menu.offsetHeight || 280;
    var top = (rect.bottom + mH + 12 <= window.innerHeight) ? (rect.bottom + 8) : Math.max(10, rect.top - mH - 8);
    var left = Math.min(Math.max(10, rect.right - mW), window.innerWidth - mW - 10);
    menu.style.top = top + 'px';
    menu.style.left = left + 'px';
  }

  function makeDraggable(bar) {
    var dragging = false, moved = false, sx = 0, sy = 0, il = 0, it = 0;
    try {
      var saved = JSON.parse(localStorage.getItem('sdn_ext_pos') || 'null');
      if (saved && typeof saved.left === 'number') {
        bar.style.left = Math.min(Math.max(12, saved.left), Math.max(12, window.innerWidth - 190)) + 'px';
        bar.style.top = Math.min(Math.max(12, saved.top), Math.max(12, window.innerHeight - 54)) + 'px';
      } else {
        bar.style.top = '74px';
        bar.style.left = Math.max(12, window.innerWidth - 210) + 'px';
      }
    } catch (_) {
      bar.style.top = '74px';
      bar.style.right = '22px';
    }

    bar.addEventListener('mousedown', function (e) {
      if (e.target && e.target.classList.contains('sdn-ext-x')) return;
      dragging = true; moved = false;
      sx = e.clientX; sy = e.clientY;
      var r = bar.getBoundingClientRect();
      il = r.left; it = r.top;
      bar.style.left = il + 'px'; bar.style.top = it + 'px'; bar.style.right = 'auto';

      function onMove(ev) {
        if (!dragging) return;
        var dx = ev.clientX - sx, dy = ev.clientY - sy;
        if (Math.abs(dx) > 4 || Math.abs(dy) > 4) moved = true;
        if (moved) {
          ev.preventDefault();
          var nl = Math.max(8, Math.min(il + dx, window.innerWidth - bar.offsetWidth - 8));
          var nt = Math.max(8, Math.min(it + dy, window.innerHeight - bar.offsetHeight - 8));
          bar.style.left = nl + 'px';
          bar.style.top = nt + 'px';
        }
      }
      function onUp() {
        dragging = false;
        document.removeEventListener('mousemove', onMove);
        document.removeEventListener('mouseup', onUp);
        if (moved) {
          try {
            var rr = bar.getBoundingClientRect();
            localStorage.setItem('sdn_ext_pos', JSON.stringify({ left: Math.round(rr.left), top: Math.round(rr.top) }));
          } catch (_) {}
        }
      }
      document.addEventListener('mousemove', onMove);
      document.addEventListener('mouseup', onUp);
    });

    bar.addEventListener('click', function (e) {
      if (moved) { moved = false; e.stopPropagation(); return; }
      if (e.target && e.target.classList.contains('sdn-ext-x')) return;
      e.stopPropagation();
      openMenu(bar, getMediaContext());
    });
  }

  function updateWidget() {
    var ctx = getMediaContext();
    var bar = document.getElementById('sdn-ext-idm-bar');
    if (!ctx.active || (dismissedUrl && dismissedUrl === ctx.fullUrl)) {
      if (bar) bar.style.display = 'none';
      var m = document.getElementById('sdn-ext-idm-menu');
      if (m) m.style.display = 'none';
      return;
    }

    ensureStyles();
    if (!bar) {
      bar = document.createElement('div');
      bar.id = 'sdn-ext-idm-bar';
      bar.title = 'اسحب لتغيير المكان أو اضغط لتحميل الفيديو عبر SDN';

      var drag = document.createElement('span');
      drag.className = 'sdn-ext-drag';
      drag.textContent = '⠿';

      var orb = document.createElement('span');
      orb.className = 'sdn-ext-orb';
      orb.textContent = '⚡';

      var lbl = document.createElement('span');
      lbl.id = 'sdn-ext-bar-lbl';

      var close = document.createElement('span');
      close.className = 'sdn-ext-x';
      close.textContent = '✕';
      close.title = 'إخفاء مؤقت';
      close.onclick = function (e) {
        e.stopPropagation();
        dismissedUrl = window.location.href;
        bar.style.display = 'none';
        var menu = document.getElementById('sdn-ext-idm-menu');
        if (menu) menu.style.display = 'none';
      };

      bar.appendChild(drag);
      bar.appendChild(orb);
      bar.appendChild(lbl);
      bar.appendChild(close);
      (document.body || document.documentElement).appendChild(bar);
      makeDraggable(bar);
    }

    var lblEl = document.getElementById('sdn-ext-bar-lbl');
    if (lblEl) {
      lblEl.textContent = ctx.isPlaylist ? 'تنزيل القائمة (SDN) ▾' : 'تنزيل عبر SDN ▾';
    }
    bar.style.display = 'inline-flex';
  }

  updateWidget();
  setInterval(updateWidget, 1000);
  ['yt-navigate-finish', 'popstate', 'hashchange'].forEach(function (ev) {
    window.addEventListener(ev, function () {
      if (dismissedUrl && dismissedUrl !== window.location.href) dismissedUrl = '';
      setTimeout(updateWidget, 250);
    });
  });
})();
