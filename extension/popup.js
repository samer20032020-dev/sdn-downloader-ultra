/* SDN Downloader Ultra — Smart Bridge Popup Controller */
(function () {
  var urlBox = document.getElementById('url');
  var sendBtn = document.getElementById('send');
  var btnBest = document.getElementById('btnBest');
  var btn1080 = document.getElementById('btn1080');
  var btnMp3 = document.getElementById('btnMp3');
  var btnPlVid = document.getElementById('btnPlVid');
  var btnPlMp3 = document.getElementById('btnPlMp3');
  var plBox = document.getElementById('plBox');
  var connPill = document.getElementById('connPill');
  var statusBox = document.getElementById('status');

  var activeUrl = '';
  var activeTitle = '';

  function setStatus(text, kind) {
    statusBox.textContent = text || '';
    statusBox.className = 'status' + (kind ? ' ' + kind : '');
  }

  function setButtonsDisabled(flag) {
    [sendBtn, btnBest, btn1080, btnMp3, btnPlVid, btnPlMp3].forEach(function (b) {
      if (b) b.disabled = flag;
    });
  }

  function checkConnection() {
    try {
      chrome.runtime.sendMessage({ type: 'SDN_PING' }, function (res) {
        if (res && res.ok) {
          connPill.textContent = '● متصل بـ SDN';
          connPill.className = 'conn online';
        } else {
          connPill.textContent = '● افتح SDN أولاً';
          connPill.className = 'conn offline';
        }
      });
    } catch (_) {}
  }

  function loadCurrentTab() {
    try {
      chrome.tabs.query({ active: true, currentWindow: true }, function (tabs) {
        var tab = tabs && tabs[0];
        if (!tab || !tab.url || !/^https?:\/\//i.test(tab.url)) {
          urlBox.textContent = 'لا يوجد رابط قابل للتنزيل في هذه الصفحة.';
          setButtonsDisabled(true);
          return;
        }
        activeUrl = tab.url;
        activeTitle = (tab.title || '').replace(/\s*-\s*YouTube$/i, '').trim();
        urlBox.textContent = activeUrl;
        setButtonsDisabled(false);

        if (/youtube\.com\/(playlist|watch).*[?&]list=/i.test(activeUrl)) {
          plBox.style.display = 'block';
        }
      });
    } catch (_) {
      urlBox.textContent = 'تعذّر قراءة رابط التبويب.';
    }
  }

  function dispatch(payload, okMsg) {
    if (!activeUrl) return;
    setButtonsDisabled(true);
    setStatus('جاري التنفيذ...', '');
    try {
      chrome.runtime.sendMessage({ type: 'SDN_ACTION', payload: payload }, function (reply) {
        if (reply && reply.ok) {
          setStatus(okMsg || '✅ بدأ التنزيل في SDN', 'ok');
        } else {
          setStatus('⚠️ ' + ((reply && reply.error) || 'افتح برنامج SDN أولاً'), 'err');
        }
        setButtonsDisabled(false);
      });
    } catch (_) {
      setStatus('⚠️ تعذّر الاتصال بالتطبيق', 'err');
      setButtonsDisabled(false);
    }
  }

  btnBest.addEventListener('click', function () {
    dispatch({ action: 'download', url: activeUrl, quality: 'best', mode: 'single', title: activeTitle }, '🚀 بدأ تنزيل أفضل جودة في SDN');
  });
  btn1080.addEventListener('click', function () {
    dispatch({ action: 'download', url: activeUrl, quality: '1080p', mode: 'single', title: activeTitle }, '🚀 بدأ تنزيل 1080p في SDN');
  });
  btnMp3.addEventListener('click', function () {
    dispatch({ action: 'download', url: activeUrl, quality: 'mp3', mode: 'single', title: activeTitle }, '🎵 بدأ استخراج MP3 في SDN');
  });
  btnPlVid.addEventListener('click', function () {
    dispatch({ action: 'download', url: activeUrl, quality: 'best', mode: 'playlist_all', title: activeTitle }, '📚 بدأ تنزيل القائمة كاملة في SDN');
  });
  btnPlMp3.addEventListener('click', function () {
    dispatch({ action: 'download', url: activeUrl, quality: 'mp3', mode: 'playlist_all', title: activeTitle }, '🎶 بدأ تنزيل القائمة MP3 في SDN');
  });
  sendBtn.addEventListener('click', function () {
    dispatch({ action: 'fetch', url: activeUrl }, '✅ تم فتح الرابط داخل تطبيق SDN');
  });

  checkConnection();
  loadCurrentTab();
})();
