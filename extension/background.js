/* AuraMedia — Smart Browser Bridge
 * Communicates securely with the local AuraMedia desktop server on 127.0.0.1:4567.
 */

const SDN_ENDPOINT = 'http://127.0.0.1:4567/';

function isSendableUrl(url) {
  return typeof url === 'string' && /^https?:\/\//i.test(url);
}

async function pingSdn() {
  try {
    const res = await fetch(SDN_ENDPOINT + 'ping', { method: 'GET', cache: 'no-store' });
    if (!res.ok) return { ok: false };
    const data = await res.json();
    return { ok: Boolean(data && data.status === 'ok'), version: data.version || '', busy: Boolean(data.busy) };
  } catch (_) {
    return { ok: false };
  }
}

async function dispatchSdnAction(payload) {
  const action = String((payload && payload.action) || 'fetch').toLowerCase();
  if (action !== 'cancel' && action !== 'open_folder') {
    if (!payload || !isSendableUrl(payload.url)) {
      return { ok: false, error: 'الرابط غير صالح.' };
    }
  }
  try {
    const res = await fetch(SDN_ENDPOINT, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    if (!res.ok) {
      return { ok: false, error: 'تعذر الاتصال ببرنامج AuraMedia (' + res.status + '). تأكد أنه مفتوح.' };
    }
    let data = {};
    try {
      data = await res.json();
    } catch (_) {
      return { ok: false, error: 'استجابة غير صالحة من AuraMedia.' };
    }
    const ok = Boolean(data && data.status === 'ok' && data.success !== false);
    return {
      ok: ok,
      duplicate: Boolean(data && data.duplicate),
      busy: Boolean(data && data.busy),
      msg: (data && data.msg) || null,
      error: ok ? null : ((data && data.msg) || 'تعذر بدء العملية في AuraMedia')
    };
  } catch (_) {
    return { ok: false, offline: true, error: 'افتح برنامج AuraMedia على جهازك أولاً.' };
  }
}

async function sendToSdn(url) {
  return dispatchSdnAction({ action: 'fetch', url: url });
}

function notify(title, message) {
  try {
    if (chrome.notifications && chrome.notifications.create) {
      chrome.notifications.create({
        type: 'basic',
        iconUrl: 'icons/icon128.png',
        title: title,
        message: message
      });
    }
  } catch (_) {}
}

function currentTabUrl() {
  return new Promise(function (resolve) {
    try {
      chrome.tabs.query({ active: true, currentWindow: true }, function (tabs) {
        resolve(tabs && tabs[0] ? tabs[0].url : null);
      });
    } catch (_) {
      resolve(null);
    }
  });
}

function createMenus() {
  if (!chrome.contextMenus) return;
  try {
    chrome.contextMenus.removeAll(function () {
      chrome.contextMenus.create({
        id: 'sdn-dl-video',
        title: '⚡ تنزيل فيديو فوري عبر AuraMedia',
        contexts: ['link', 'page']
      });
      chrome.contextMenus.create({
        id: 'sdn-dl-mp3',
        title: '🎵 تنزيل صوت MP3 عبر AuraMedia',
        contexts: ['link', 'page']
      });
      chrome.contextMenus.create({
        id: 'sdn-browser-dl',
        title: '🌐 تنزيل عبر المتصفح (يدعم VPN Chrome)',
        contexts: ['link', 'page', 'video', 'audio', 'image']
      });
      chrome.contextMenus.create({
        id: 'sdn-send-link',
        title: '↗ فتح الرابط في تطبيق AuraMedia',
        contexts: ['link', 'page']
      });
    });
  } catch (_) {}
}

function sanitizeDownloadFilename(rawName, fallbackExt) {
  const ext = String(fallbackExt || 'mp4').replace(/^\.+/, '').toLowerCase() || 'mp4';
  let base = String(rawName || '')
    .replace(/[<>:"/\\|?*\x00-\x1f\r\n\t]+/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
    .replace(/^\.+|\.+$/g, '');
  if (!base) base = 'SDN_Media_' + Date.now();
  if (base.length > 100) base = base.slice(0, 100).trim();
  const suffix = '.' + ext;
  if (!base.toLowerCase().endsWith(suffix)) {
    base = base.replace(/\.[a-z0-9]{2,5}$/i, '') + suffix;
  }
  return base;
}

function extractTikTokItemsFromHtml(html, pageUrl, mode) {
  const text = String(html || '');
  const wantMode = String(mode || 'auto').toLowerCase();
  let item = null;

  const uniMatch = text.match(/<script[^>]+id=["']__UNIVERSAL_DATA_FOR_REHYDRATION__["'][^>]*>([\s\S]*?)<\/script>/i);
  if (uniMatch && uniMatch[1]) {
    try {
      const parsed = JSON.parse(uniMatch[1]);
      const scope = parsed && parsed.__DEFAULT_SCOPE__;
      const detail = scope && (scope['webapp.video-detail'] || scope['webapp.reflow.video.detail']);
      item = detail && detail.itemInfo && detail.itemInfo.itemStruct;
    } catch (_) {}
  }

  if (!item) {
    const sigiMatch = text.match(/<script[^>]+id=["']SIGI_STATE["'][^>]*>([\s\S]*?)<\/script>/i);
    if (sigiMatch && sigiMatch[1]) {
      try {
        const parsed = JSON.parse(sigiMatch[1]);
        const mod = parsed && parsed.ItemModule;
        if (mod && typeof mod === 'object') {
          const keys = Object.keys(mod);
          if (keys.length > 0) item = mod[keys[0]];
        }
      } catch (_) {}
    }
  }

  if (!item || typeof item !== 'object') return [];

  const author = (item.author && (item.author.uniqueId || item.author.nickname)) || 'tiktok';
  const desc = String(item.desc || '').trim().slice(0, 65);
  const vidId = String(item.id || '').trim();
  const titleBase = [author, desc || vidId].filter(Boolean).join(' - ');

  if (wantMode === 'audio') {
    const musicUrl = item.music && (item.music.playUrl || item.music.play_url);
    if (isSendableUrl(musicUrl)) {
      return [{ url: musicUrl, filename: sanitizeDownloadFilename(titleBase, 'mp3'), ext: 'mp3' }];
    }
  }

  // TikTok photo slideshow posts
  const imgPost = item.imagePost && Array.isArray(item.imagePost.images) ? item.imagePost.images : [];
  if (imgPost.length > 0 && (wantMode === 'image' || !(item.video && (item.video.playAddr || item.video.downloadAddr)))) {
    const photos = [];
    for (let i = 0; i < imgPost.length; i++) {
      const urlList = imgPost[i] && imgPost[i].imageURL && imgPost[i].imageURL.urlList;
      const u = Array.isArray(urlList) ? urlList.find(isSendableUrl) : '';
      if (u) {
        photos.push({
          url: u,
          filename: sanitizeDownloadFilename(titleBase + '_' + (i + 1), 'jpg'),
          ext: 'jpg'
        });
      }
    }
    if (photos.length > 0) return photos;
  }

  const video = item.video || {};
  const candidates = [];
  if (Array.isArray(video.bitrateInfo)) {
    for (let i = 0; i < video.bitrateInfo.length; i++) {
      const list = video.bitrateInfo[i] && video.bitrateInfo[i].PlayAddr && video.bitrateInfo[i].PlayAddr.UrlList;
      if (Array.isArray(list)) {
        for (let j = 0; j < list.length; j++) {
          if (isSendableUrl(list[j]) && !candidates.includes(list[j])) candidates.push(list[j]);
        }
      }
    }
  }
  if (isSendableUrl(video.playAddr) && !candidates.includes(video.playAddr)) candidates.unshift(video.playAddr);
  if (isSendableUrl(video.downloadAddr) && !candidates.includes(video.downloadAddr)) candidates.push(video.downloadAddr);

  if (candidates.length > 0) {
    return [{
      url: candidates[0],
      backups: candidates.slice(1, 4),
      filename: sanitizeDownloadFilename(titleBase, 'mp4'),
      ext: 'mp4'
    }];
  }
  return [];
}

function browserDownloadItem(url, filename) {
  return new Promise(function (resolve) {
    if (!isSendableUrl(url)) {
      resolve({ ok: false, error: 'رابط التنزيل غير صالح.' });
      return;
    }
    if (!chrome.downloads || !chrome.downloads.download) {
      resolve({ ok: false, error: 'صلاحية التنزيل غير متاحة في المتصفح.' });
      return;
    }
    const opts = {
      url: url,
      conflictAction: 'uniquify',
      saveAs: false
    };
    if (filename) opts.filename = filename;
    try {
      chrome.downloads.download(opts, function (downloadId) {
        if (chrome.runtime && chrome.runtime.lastError) {
          resolve({ ok: false, error: chrome.runtime.lastError.message || 'تعذر بدء التنزيل عبر المتصفح.' });
          return;
        }
        if (!downloadId) {
          resolve({ ok: false, error: 'لم يبدأ التنزيل في المتصفح.' });
          return;
        }
        resolve({ ok: true, downloadId: downloadId });
      });
    } catch (err) {
      resolve({ ok: false, error: String(err && err.message ? err.message : err) });
    }
  });
}

function isDirectDownloadExtUrl(url) {
  try {
    const p = new URL(url).pathname.toLowerCase();
    return /\.(mp4|m4v|mov|webm|mkv|mp3|m4a|wav|flac|ogg|jpg|jpeg|png|webp|gif|avif|bmp|pdf|zip|rar|7z|apk)$/.test(p);
  } catch (_) {
    return false;
  }
}

function isTikTokUrl(url) {
  try {
    const h = new URL(url).hostname.toLowerCase();
    return h === 'tiktok.com' || h.endsWith('.tiktok.com') || h === 'tiktokv.com' || h.endsWith('.tiktokv.com');
  } catch (_) {
    return false;
  }
}

async function downloadUrlViaBrowser(rawUrl, mode) {
  const url = String(rawUrl || '').trim();
  if (!isSendableUrl(url)) return { ok: false, error: 'رابط غير صالح' };

  if (isDirectDownloadExtUrl(url)) {
    let fname = '';
    try {
      const seg = decodeURIComponent(new URL(url).pathname.split('/').pop() || '');
      const extMatch = seg.match(/\.([a-z0-9]{2,5})$/i);
      fname = sanitizeDownloadFilename(seg, extMatch ? extMatch[1] : 'bin');
    } catch (_) {}
    return browserDownloadItem(url, fname);
  }

  if (isTikTokUrl(url)) {
    try {
      const resp = await fetch(url, { credentials: 'include', redirect: 'follow' });
      if (!resp.ok) {
        return { ok: false, error: 'تعذر جلب صفحة TikTok عبر Chrome (' + resp.status + '). تأكد أن إضافة VPN مفعّلة.' };
      }
      const html = await resp.text();
      const items = extractTikTokItemsFromHtml(html, resp.url || url, mode);
      if (!items.length) {
        return { ok: false, error: 'لم يتم العثور على رابط الفيديو في الصفحة (افتح الفيديو في تبويب ثم جرّب التنزيل المباشر).' };
      }
      let okCount = 0;
      for (const it of items) {
        let dl = await browserDownloadItem(it.url, it.filename);
        if (!dl.ok && Array.isArray(it.backups)) {
          for (const alt of it.backups) {
            dl = await browserDownloadItem(alt, it.filename);
            if (dl.ok) break;
          }
        }
        if (dl.ok) okCount++;
      }
      if (okCount > 0) return { ok: true, count: okCount };
      return { ok: false, error: 'فشل بدء تنزيل الفيديو عبر Chrome.' };
    } catch (err) {
      return { ok: false, error: 'فشل الاتصال عبر متصفح Chrome: ' + String(err && err.message ? err.message : err) };
    }
  }

  return browserDownloadItem(url, '');
}

async function runBrowserBatchDownload(urls, mode) {
  const unique = [];
  for (const raw of (Array.isArray(urls) ? urls : [])) {
    const clean = String(raw || '').trim();
    if (isSendableUrl(clean) && !unique.includes(clean)) unique.push(clean);
  }
  if (!unique.length) return { ok: false, downloaded: 0, failed: 0, error: 'أدخل رابطاً واحداً على الأقل.' };

  let downloaded = 0;
  let failed = 0;
  const errors = [];
  let cursor = 0;
  const concurrency = Math.min(3, unique.length);

  async function worker() {
    while (cursor < unique.length) {
      const idx = cursor++;
      const res = await downloadUrlViaBrowser(unique[idx], mode);
      if (res && res.ok) downloaded++;
      else {
        failed++;
        if (res && res.error) errors.push(res.error);
      }
    }
  }

  const workers = [];
  for (let i = 0; i < concurrency; i++) workers.push(worker());
  await Promise.all(workers);

  if (chrome.storage && chrome.storage.session && chrome.storage.session.set) {
    try {
      await chrome.storage.session.set({
        lastBrowserBatch: { total: unique.length, downloaded, failed, at: Date.now() }
      });
    } catch (_) {}
  }

  notify(
    'AuraMedia — تنزيل عبر المتصفح',
    downloaded > 0
      ? ('بدأ تنزيل ' + downloaded + ' من ' + unique.length + ' رابط عبر متصفح Chrome.')
      : (errors[0] || 'تعذر تنزيل الروابط عبر المتصفح.')
  );
  return {
    ok: downloaded > 0,
    total: unique.length,
    downloaded: downloaded,
    failed: failed,
    error: downloaded > 0 ? null : (errors[0] || 'تعذر تنزيل الروابط.')
  };
}

if (chrome.runtime && chrome.runtime.onInstalled) {
  chrome.runtime.onInstalled.addListener(createMenus);
}

if (chrome.contextMenus && chrome.contextMenus.onClicked) {
  chrome.contextMenus.onClicked.addListener(async function (info, tab) {
    if (info.menuItemId === 'sdn-browser-dl') {
      const directTarget = info.srcUrl || info.linkUrl;
      if (directTarget && isDirectDownloadExtUrl(directTarget)) {
        const dlRes = await downloadUrlViaBrowser(directTarget, 'auto');
        notify('AuraMedia — تنزيل عبر المتصفح', dlRes.ok ? 'بدأ التنزيل مباشرة عبر Chrome.' : (dlRes.error || 'تعذر التنزيل'));
        return;
      }
      if (tab && tab.id) {
        try {
          chrome.tabs.sendMessage(tab.id, { type: 'SDN_CAPTURE_TAB_MEDIA', mode: 'auto' }, async function (resp) {
            if (chrome.runtime.lastError || !resp || !resp.ok) {
              const fallbackRes = await downloadUrlViaBrowser(info.linkUrl || info.pageUrl, 'auto');
              notify('AuraMedia — تنزيل عبر المتصفح', fallbackRes.ok ? 'بدأ التنزيل عبر Chrome.' : (fallbackRes.error || 'تعذر استخراج الوسائط'));
            }
          });
          return;
        } catch (_) {}
      }
      const res = await downloadUrlViaBrowser(info.linkUrl || info.pageUrl, 'auto');
      notify('AuraMedia — تنزيل عبر المتصفح', res.ok ? 'بدأ التنزيل عبر Chrome.' : (res.error || 'تعذر التنزيل'));
      return;
    }

    const url = info.linkUrl || info.pageUrl;
    let payload = { action: 'fetch', url: url };
    if (info.menuItemId === 'sdn-dl-video') {
      payload = { action: 'download', url: url, quality: 'best', mode: 'single' };
    } else if (info.menuItemId === 'sdn-dl-mp3') {
      payload = { action: 'download', url: url, quality: 'mp3', mode: 'single' };
    }
    const result = await dispatchSdnAction(payload);
    notify('AuraMedia', result.ok ? 'بدأ التنزيل في AuraMedia.' : (result.error || 'تعذر التنفيذ'));
  });
}

if (chrome.runtime && chrome.runtime.onMessage) {
  chrome.runtime.onMessage.addListener(function (msg, sender, sendResponse) {
    if (!msg || !msg.type) return false;
    if (msg.type === 'SDN_PING') {
      pingSdn().then(sendResponse);
      return true;
    }
    if (msg.type === 'SDN_ACTION') {
      dispatchSdnAction(msg.payload || {}).then(sendResponse);
      return true;
    }
    if (msg.type === 'SDN_SEND_URL') {
      sendToSdn(msg.url).then(sendResponse);
      return true;
    }
    if (msg.type === 'SDN_BROWSER_DOWNLOAD') {
      browserDownloadItem(msg.url, msg.filename || '').then(sendResponse);
      return true;
    }
    if (msg.type === 'SDN_BROWSER_URL_DOWNLOAD') {
      downloadUrlViaBrowser(msg.url, msg.mode || 'auto').then(sendResponse);
      return true;
    }
    if (msg.type === 'SDN_BROWSER_BATCH') {
      runBrowserBatchDownload(msg.urls || [], msg.mode || 'auto').then(sendResponse);
      return true;
    }
    return false;
  });
}

if (chrome.commands && chrome.commands.onCommand) {
  chrome.commands.onCommand.addListener(function (command) {
    if (command !== 'send-current-page') return;
    currentTabUrl().then(function (url) {
      return sendToSdn(url);
    }).then(function (result) {
      notify('AuraMedia', result.ok ? 'تم إرسال الرابط إلى AuraMedia.' : (result.error || 'تعذر الإرسال'));
    });
  });
}
