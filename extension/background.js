/* SDN Downloader Ultra - IDM Mode Browser Bridge
 * Communicates securely with the local SDN Downloader desktop server on 127.0.0.1:4567.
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
      return { ok: false, error: 'تعذر الاتصال ببرنامج SDN (' + res.status + '). تأكد أنه مفتوح.' };
    }
    let data = {};
    try {
      data = await res.json();
    } catch (_) {
      return { ok: false, error: 'استجابة غير صالحة من SDN Downloader.' };
    }
    const ok = Boolean(data && data.status === 'ok' && data.success !== false);
    return {
      ok: ok,
      duplicate: Boolean(data && data.duplicate),
      busy: Boolean(data && data.busy),
      msg: (data && data.msg) || null,
      error: ok ? null : ((data && data.msg) || 'تعذر بدء العملية في SDN')
    };
  } catch (_) {
    return { ok: false, offline: true, error: 'افتح برنامج SDN Downloader على جهازك أولاً.' };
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
        title: '⚡ تنزيل فيديو فوري عبر SDN',
        contexts: ['link', 'page']
      });
      chrome.contextMenus.create({
        id: 'sdn-dl-mp3',
        title: '🎵 تنزيل صوت MP3 عبر SDN',
        contexts: ['link', 'page']
      });
      chrome.contextMenus.create({
        id: 'sdn-send-link',
        title: '↗ فتح الرابط في تطبيق SDN',
        contexts: ['link', 'page']
      });
    });
  } catch (_) {}
}

if (chrome.runtime && chrome.runtime.onInstalled) {
  chrome.runtime.onInstalled.addListener(createMenus);
}

if (chrome.contextMenus && chrome.contextMenus.onClicked) {
  chrome.contextMenus.onClicked.addListener(function (info) {
    const url = info.linkUrl || info.pageUrl;
    let payload = { action: 'fetch', url: url };
    if (info.menuItemId === 'sdn-dl-video') {
      payload = { action: 'download', url: url, quality: 'best', mode: 'single' };
    } else if (info.menuItemId === 'sdn-dl-mp3') {
      payload = { action: 'download', url: url, quality: 'mp3', mode: 'single' };
    }
    dispatchSdnAction(payload).then(function (result) {
      notify('SDN Downloader', result.ok ? 'بدأ التنزيل في SDN Downloader.' : (result.error || 'تعذر التنفيذ'));
    });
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
    return false;
  });
}

if (chrome.commands && chrome.commands.onCommand) {
  chrome.commands.onCommand.addListener(function (command) {
    if (command !== 'send-current-page') return;
    currentTabUrl().then(function (url) {
      return sendToSdn(url);
    }).then(function (result) {
      notify('SDN Downloader', result.ok ? 'تم إرسال الرابط إلى SDN.' : (result.error || 'تعذر الإرسال'));
    });
  });
}
