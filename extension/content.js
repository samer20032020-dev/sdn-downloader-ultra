/* AuraMedia — Smart Floating Capture Widget for Chrome & Edge
 * Connects seamlessly to the local AuraMedia desktop companion app.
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

  function sanitizeBrowserFilename(rawName, fallbackExt) {
    var ext = String(fallbackExt || 'mp4').replace(/^\.+/, '').toLowerCase() || 'mp4';
    var base = String(rawName || '')
      .replace(/[<>:"/\\|?*\x00-\x1f\r\n\t]+/g, ' ')
      .replace(/\s+/g, ' ')
      .trim()
      .replace(/^\.+|\.+$/g, '');
    if (!base) base = 'SDN_Media_' + Date.now();
    if (base.length > 95) base = base.slice(0, 95).trim();
    var suffix = '.' + ext;
    if (!base.toLowerCase().endsWith(suffix)) {
      base = base.replace(/\.[a-z0-9]{2,5}$/i, '') + suffix;
    }
    return base;
  }

  function isHttpUrl(u) {
    return typeof u === 'string' && /^https?:\/\//i.test(u);
  }

  function parseTikTokStructFromText(rawJson, expectedId) {
    try {
      var parsed = JSON.parse(rawJson);
      var item = null;
      if (parsed && parsed.__DEFAULT_SCOPE__) {
        var scope = parsed.__DEFAULT_SCOPE__;
        var det = scope['webapp.video-detail'] || scope['webapp.reflow.video.detail'];
        item = det && det.itemInfo && det.itemInfo.itemStruct;
      } else if (parsed && parsed.ItemModule) {
        if (expectedId && parsed.ItemModule[expectedId]) {
          item = parsed.ItemModule[expectedId];
        } else {
          var keys = Object.keys(parsed.ItemModule);
          if (keys.length > 0) item = parsed.ItemModule[keys[0]];
        }
      }
      if (!item) return null;
      if (expectedId && item.id && String(item.id) !== String(expectedId)) return null;
      return item;
    } catch (_) {
      return null;
    }
  }

  function tiktokItemToDownloads(item, mode) {
    if (!item || typeof item !== 'object') return [];
    var wantMode = String(mode || 'auto').toLowerCase();
    var author = (item.author && (item.author.uniqueId || item.author.nickname)) || 'tiktok';
    var desc = String(item.desc || '').trim().slice(0, 65);
    var titleBase = [author, desc || item.id].filter(Boolean).join(' - ');

    if (wantMode === 'audio') {
      var mUrl = item.music && (item.music.playUrl || item.music.play_url);
      if (isHttpUrl(mUrl)) {
        return [{ url: mUrl, filename: sanitizeBrowserFilename(titleBase, 'mp3'), ext: 'mp3', kind: 'audio' }];
      }
    }

    var imgPost = item.imagePost && Array.isArray(item.imagePost.images) ? item.imagePost.images : [];
    if (imgPost.length > 0 && (wantMode === 'image' || !(item.video && (item.video.playAddr || item.video.downloadAddr)))) {
      var photos = [];
      for (var i = 0; i < imgPost.length; i++) {
        var list = imgPost[i] && imgPost[i].imageURL && imgPost[i].imageURL.urlList;
        if (Array.isArray(list)) {
          for (var j = 0; j < list.length; j++) {
            if (isHttpUrl(list[j])) {
              photos.push({ url: list[j], filename: sanitizeBrowserFilename(titleBase + '_' + (i + 1), 'jpg'), ext: 'jpg', kind: 'image' });
              break;
            }
          }
        }
      }
      if (photos.length > 0) return photos;
    }

    var video = item.video || {};
    var cands = [];
    if (Array.isArray(video.bitrateInfo)) {
      for (var bi = 0; bi < video.bitrateInfo.length; bi++) {
        var ul = video.bitrateInfo[bi] && video.bitrateInfo[bi].PlayAddr && video.bitrateInfo[bi].PlayAddr.UrlList;
        if (Array.isArray(ul)) {
          for (var ui = 0; ui < ul.length; ui++) {
            if (isHttpUrl(ul[ui]) && cands.indexOf(ul[ui]) === -1) cands.push(ul[ui]);
          }
        }
      }
    }
    if (isHttpUrl(video.playAddr) && cands.indexOf(video.playAddr) === -1) cands.unshift(video.playAddr);
    if (isHttpUrl(video.downloadAddr) && cands.indexOf(video.downloadAddr) === -1) cands.push(video.downloadAddr);
    if (cands.length > 0) {
      return [{ url: cands[0], backups: cands.slice(1, 4), filename: sanitizeBrowserFilename(titleBase, 'mp4'), ext: 'mp4', kind: 'video' }];
    }
    return [];
  }

  function findBestVisibleVideoUrl() {
    var videos = Array.prototype.slice.call(document.querySelectorAll('video'));
    var best = null;
    var bestScore = -1;
    var vh = window.innerHeight || 800;
    for (var i = 0; i < videos.length; i++) {
      var v = videos[i];
      var src = v.currentSrc || v.src || '';
      if (!isHttpUrl(src)) {
        var srcEl = v.querySelector('source[src]');
        if (srcEl && isHttpUrl(srcEl.src)) src = srcEl.src;
      }
      if (!isHttpUrl(src)) continue;
      var rect = v.getBoundingClientRect();
      var area = Math.max(0, rect.width) * Math.max(0, rect.height);
      var inView = rect.bottom > 0 && rect.top < vh ? 1 : 0;
      var score = (inView * 10000000) + ((!v.paused ? 5000000 : 0)) + area;
      if (score > bestScore) {
        bestScore = score;
        best = src;
      }
    }
    return best;
  }

  function findBestPageImageUrl() {
    var ogImg = document.querySelector('meta[property="og:image"], meta[property="og:image:secure_url"], meta[name="twitter:image"]');
    if (ogImg && isHttpUrl(ogImg.content)) return ogImg.content;
    var imgs = Array.prototype.slice.call(document.querySelectorAll('img'));
    var bestUrl = '';
    var bestArea = 0;
    for (var i = 0; i < imgs.length; i++) {
      var im = imgs[i];
      var u = im.currentSrc || im.src || '';
      if (!isHttpUrl(u)) continue;
      if (/\.(svg|ico)(?:[?#]|$)/i.test(u) || /(avatar|emoji|favicon|sprite|pixel|1x1)/i.test(u)) continue;
      var w = im.naturalWidth || im.width || 0;
      var h = im.naturalHeight || im.height || 0;
      if (w < 180 || h < 120) continue;
      if (w * h > bestArea) {
        bestArea = w * h;
        bestUrl = u;
      }
    }
    return bestUrl;
  }

  async function extractPageMediaForBrowser(mode) {
    var wantMode = String(mode || 'auto').toLowerCase();
    var host = (window.location.hostname || '').toLowerCase();
    var href = window.location.href || '';
    var title = getPageTitle() || host;
    var isTT = host === 'tiktok.com' || host.endsWith('.tiktok.com') || host === 'tiktokv.com' || host.endsWith('.tiktokv.com');

    if (isTT) {
      var idMatch = href.match(/\/(?:video|photo)\/(\d+)/i);
      var expectedId = idMatch ? idMatch[1] : '';
      var uniEl = document.getElementById('__UNIVERSAL_DATA_FOR_REHYDRATION__');
      var item = uniEl ? parseTikTokStructFromText(uniEl.textContent || '', expectedId) : null;
      if (!item) {
        var sigiEl = document.getElementById('SIGI_STATE');
        if (sigiEl) item = parseTikTokStructFromText(sigiEl.textContent || '', expectedId);
      }
      if (!item && expectedId) {
        try {
          var freshResp = await fetch(href, { credentials: 'include' });
          if (freshResp.ok) {
            var freshHtml = await freshResp.text();
            var m = freshHtml.match(/<script[^>]+id=["']__UNIVERSAL_DATA_FOR_REHYDRATION__["'][^>]*>([\s\S]*?)<\/script>/i);
            if (m && m[1]) item = parseTikTokStructFromText(m[1], expectedId);
          }
        } catch (_) {}
      }
      if (item) {
        var ttItems = tiktokItemToDownloads(item, wantMode);
        if (ttItems.length > 0) return ttItems;
      }
    }

    if (wantMode !== 'image') {
      if (wantMode === 'audio') {
        var aud = document.querySelector('audio');
        var aSrc = aud && (aud.currentSrc || aud.src || '');
        if (isHttpUrl(aSrc)) {
          return [{ url: aSrc, filename: sanitizeBrowserFilename(title, 'mp3'), ext: 'mp3', kind: 'audio' }];
        }
      }
      var vidSrc = findBestVisibleVideoUrl();
      if (vidSrc) {
        return [{ url: vidSrc, filename: sanitizeBrowserFilename(title, 'mp4'), ext: 'mp4', kind: 'video' }];
      }
      var ogVid = document.querySelector('meta[property="og:video"], meta[property="og:video:secure_url"]');
      if (ogVid && isHttpUrl(ogVid.content)) {
        return [{ url: ogVid.content, filename: sanitizeBrowserFilename(title, 'mp4'), ext: 'mp4', kind: 'video' }];
      }
      try {
        var perfEntries = performance.getEntriesByType('resource') || [];
        for (var pi = perfEntries.length - 1; pi >= 0; pi--) {
          var pName = perfEntries[pi] && perfEntries[pi].name;
          if (isHttpUrl(pName) && (/\/video\/tos\//i.test(pName) || /mime_type=video_mp4/i.test(pName) || /\.(mp4|webm|mov)(?:[?#]|$)/i.test(pName))) {
            return [{ url: pName, filename: sanitizeBrowserFilename(title, 'mp4'), ext: 'mp4', kind: 'video' }];
          }
        }
      } catch (_) {}
    }

    var imgUrl = findBestPageImageUrl();
    if (imgUrl) {
      var imgExtMatch = imgUrl.match(/\.(jpg|jpeg|png|webp|gif|avif|bmp)(?:[?#]|$)/i);
      var imgExt = imgExtMatch ? imgExtMatch[1].toLowerCase().replace('jpeg', 'jpg') : 'jpg';
      return [{ url: imgUrl, filename: sanitizeBrowserFilename(title, imgExt), ext: imgExt, kind: 'image' }];
    }
    return [];
  }

  function triggerBackgroundDownload(url, filename) {
    return new Promise(function (resolve) {
      try {
        chrome.runtime.sendMessage({ type: 'SDN_BROWSER_DOWNLOAD', url: url, filename: filename }, function (res) {
          if (chrome.runtime.lastError) {
            resolve({ ok: false, error: chrome.runtime.lastError.message });
            return;
          }
          resolve(res || { ok: false });
        });
      } catch (err) {
        resolve({ ok: false, error: String(err) });
      }
    });
  }

  async function saveSingleItemViaChrome(item) {
    // 1. Try authenticated in-page fetch (preserves Chrome VPN + TikTok session cookies + Referer!)
    var urlsToTry = [item.url].concat(Array.isArray(item.backups) ? item.backups : []);
    for (var i = 0; i < urlsToTry.length; i++) {
      var candidate = urlsToTry[i];
      try {
        var resp = await fetch(candidate, { credentials: 'include' });
        if (resp.ok) {
          var ct = String(resp.headers.get('content-type') || '').toLowerCase();
          if (ct.indexOf('text/html') === -1) {
            var blob = await resp.blob();
            if (blob && blob.size > 1024) {
              var objUrl = URL.createObjectURL(blob);
              var a = document.createElement('a');
              a.href = objUrl;
              a.download = item.filename || 'SDN_Media.mp4';
              a.style.display = 'none';
              (document.body || document.documentElement).appendChild(a);
              a.click();
              setTimeout(function () {
                try { a.remove(); } catch (_) {}
                try { URL.revokeObjectURL(objUrl); } catch (_) {}
              }, 15000);
              return { ok: true };
            }
          }
        }
      } catch (_) {}
    }

    // 2. CORS fallback: delegate directly to chrome.downloads.download (still runs through Chrome VPN!)
    for (var j = 0; j < urlsToTry.length; j++) {
      var bgRes = await triggerBackgroundDownload(urlsToTry[j], item.filename || '');
      if (bgRes && bgRes.ok) return { ok: true };
    }
    return { ok: false, error: 'تعذر حفظ الملف عبر المتصفح.' };
  }

  async function downloadViaBrowserInPage(mode) {
    showToast('🌐 جاري التقاط الملف عبر متصفح Chrome...');
    var items = await extractPageMediaForBrowser(mode);
    if (!items || items.length === 0) {
      showToast('⚠️ لم يُعثر على فيديو أو صورة مباشرة هنا — شغّل الفيديو ثانية ثم أعد المحاولة');
      return { ok: false, error: 'لم يُعثر على وسائط قابلة للتنزيل المباشر في هذه الصفحة.' };
    }
    var saved = 0;
    for (var i = 0; i < items.length; i++) {
      var r = await saveSingleItemViaChrome(items[i]);
      if (r && r.ok) saved++;
    }
    if (saved > 0) {
      showToast(saved > 1 ? ('✅ تم تنزيل ' + saved + ' ملفات عبر Chrome VPN!') : '✅ بدأ التنزيل عبر متصفح Chrome!');
      return { ok: true, count: saved };
    }
    showToast('⚠️ تعذر تنزيل الملف عبر المتصفح — جرّب تنزيله عبر تطبيق AuraMedia');
    return { ok: false, error: 'تعذر حفظ الملف عبر المتصفح.' };
  }

  if (chrome.runtime && chrome.runtime.onMessage) {
    chrome.runtime.onMessage.addListener(function (msg, sender, sendResponse) {
      if (!msg || msg.type !== 'SDN_CAPTURE_TAB_MEDIA') return false;
      downloadViaBrowserInPage(msg.mode || 'auto').then(sendResponse);
      return true;
    });
  }

  function sendAction(payload) {
    try {
      chrome.runtime.sendMessage({ type: 'SDN_ACTION', payload: payload }, function (res) {
        if (chrome.runtime.lastError) {
          showToast('⚠️ أعد تحميل الصفحة أو تأكد من تفعيل الإضافة');
          return;
        }
        if (res && res.ok) {
          if (payload.action === 'cancel') showToast('🛑 تم إيقاف التنزيل في AuraMedia');
          else if (payload.action === 'open_folder') showToast('📁 تم فتح مجلد التنزيلات');
          else if (payload.action === 'playlist_select') showToast('📋 تم فتح القائمة في AuraMedia لتحديد المقاطع');
          else if (payload.action === 'fetch') showToast('↗ تم إرسال الرابط إلى تطبيق AuraMedia');
          else showToast(payload.mode === 'playlist_all' ? '🚀 بدأ تنزيل كامل القائمة في AuraMedia!' : '🚀 بدأ التنزيل الفوري في AuraMedia!');
        } else if (res && res.duplicate) {
          showToast('⚠️ هذا المقطع محمّل مسبقاً في جهازك', payload);
        } else if (res && res.busy) {
          showToast('⚠️ يوجد تنزيل نشط حالياً في AuraMedia — انتظر أو أوقفه');
        } else {
          showToast('⚠️ ' + ((res && res.error) || 'افتح برنامج AuraMedia على جهازك أولاً'));
        }
      });
    } catch (_) {
      showToast('⚠️ تعذر الاتصال بتطبيق AuraMedia');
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
    hSpan.textContent = ctx.isPlaylist ? '⚡ تنزيل القائمة عبر AuraMedia' : '⚡ تنزيل فوري عبر AuraMedia';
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

    function getPlaylistDomItems() {
      var items = [];
      var seen = {};
      try {
        var nodes = document.querySelectorAll('ytd-playlist-panel-renderer:not([hidden]) ytd-playlist-panel-video-renderer');
        if (!nodes || !nodes.length) {
          nodes = document.querySelectorAll('ytd-playlist-panel-video-renderer, ytd-playlist-video-renderer');
        }
        for (var i = 0; i < nodes.length && items.length < 120; i++) {
          var row = nodes[i];
          var link = row.querySelector('a#wc-endpoint, a#video-title, a[href*="watch?v="]');
          var href = link ? (link.getAttribute('href') || '') : '';
          var m = href.match(/[?&]v=([a-zA-Z0-9_-]{11})/);
          if (!m) continue;
          var vid = m[1];
          if (seen[vid]) continue;
          seen[vid] = true;
          var tEl = row.querySelector('#video-title, span#video-title, a#video-title');
          var rawTitle = tEl ? ((tEl.getAttribute('title') || tEl.textContent || '').replace(/\s+/g, ' ').trim()) : '';
          var dEl = row.querySelector('ytd-thumbnail-overlay-time-status-renderer #text, badge-shape .badge-shape-wiz__text, span.ytd-thumbnail-overlay-time-status-renderer');
          var dur = dEl ? (dEl.textContent || '').replace(/\s+/g, ' ').trim() : '';
          items.push({
            index: items.length + 1,
            id: vid,
            title: rawTitle || ('مقطع ' + (items.length + 1)),
            url: 'https://www.youtube.com/watch?v=' + vid,
            duration: dur,
            thumbnail: 'https://i.ytimg.com/vi/' + vid + '/hqdefault.jpg',
            selected: true
          });
        }
      } catch (_) {}
      return items;
    }

    function getPlaylistTitle() {
      var el = document.querySelector('ytd-playlist-panel-renderer:not([hidden]) h3.title a, ytd-playlist-panel-renderer:not([hidden]) h3.title yt-formatted-string, ytd-playlist-panel-renderer:not([hidden]) h3.title, ytd-playlist-panel-renderer #header-description h3, ytd-playlist-header-renderer h1');
      if (el && el.textContent) {
        var t = el.textContent.replace(/[\r\n\t]+/g, ' ').replace(/\s+/g, ' ').trim();
        t = t.split(/(?:التالي\s*:|Next\s*:|Up\s+next\s*:|الميكسات\s+عبارة\s+عن|Mixes\s+are\s+playlists)/i)[0].trim();
        if (t && t.length > 1) return t.slice(0, 60);
      }
      return title;
    }

    if (ctx.isPlaylist) {
      if (ctx.isWatch) {
        addSec('هذا الفيديو فقط:');
        addItem(menu, 'أفضل جودة متاحة', 'Best', function () { sendAction({ action: 'download', url: ctx.singleUrl, quality: 'best', mode: 'single', title: title }); });
        addItem(menu, 'فيديو 1080p Full HD', '1080p', function () { sendAction({ action: 'download', url: ctx.singleUrl, quality: '1080p', mode: 'single', title: title }); });
        addItem(menu, 'فيديو 720p HD', '720p', function () { sendAction({ action: 'download', url: ctx.singleUrl, quality: '720p', mode: 'single', title: title }); });
        addItem(menu, 'صوت MP3 نقي', 'MP3', function () { sendAction({ action: 'download', url: ctx.singleUrl, quality: 'mp3', mode: 'single', title: title }); });
      }
      var plTitle = getPlaylistTitle();
      addSec('قائمة التشغيل كاملة:');
      addItem(menu, 'تحميل كامل القائمة فيديو', 'All Video', function () { sendAction({ action: 'download', url: ctx.fullUrl, quality: 'best', mode: 'playlist_all', title: plTitle, items: getPlaylistDomItems() }); });
      addItem(menu, 'تحميل كامل القائمة صوت MP3', 'All MP3', function () { sendAction({ action: 'download', url: ctx.fullUrl, quality: 'mp3', mode: 'playlist_all', title: plTitle, items: getPlaylistDomItems() }); });
      addItem(menu, 'تحديد مقاطع معينة في AuraMedia...', 'مخصص', function () { sendAction({ action: 'playlist_select', url: ctx.fullUrl, title: plTitle, items: getPlaylistDomItems() }); });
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

    addSec('تنزيل مباشر عبر المتصفح (يدعم VPN Chrome):');
    addItem(menu, '🌐 تنزيل الفيديو عبر Chrome', 'VPN Chrome', function () { downloadViaBrowserInPage('video'); });
    addItem(menu, '🖼️ تنزيل الصورة عبر Chrome', 'صورة', function () { downloadViaBrowserInPage('image'); });

    var div2 = document.createElement('div');
    div2.className = 'sdn-ext-div';
    menu.appendChild(div2);

    addItem(menu, '🛑 إيقاف التنزيل الحالي', 'إيقاف', function () { sendAction({ action: 'cancel' }); });
    addItem(menu, '📁 فتح مجلد التنزيلات', 'مجلد', function () { sendAction({ action: 'open_folder' }); });
    addItem(menu, 'فتح الرابط في تطبيق AuraMedia', '↗', function () { sendAction({ action: 'fetch', url: ctx.fullUrl }); });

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
      bar.title = 'اسحب لتغيير المكان أو اضغط لتحميل الفيديو عبر AuraMedia';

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
      lblEl.textContent = ctx.isPlaylist ? 'تنزيل القائمة (AuraMedia) ▾' : 'تنزيل عبر AuraMedia ▾';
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
