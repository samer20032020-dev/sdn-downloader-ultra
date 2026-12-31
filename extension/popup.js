/* AuraMedia — Smart Bridge Popup Controller */
(function () {
  var urlBox = document.getElementById('url');
  var sendBtn = document.getElementById('send');
  var btnBrowserDl = document.getElementById('btnBrowserDl');
  var btnBest = document.getElementById('btnBest');
  var btn1080 = document.getElementById('btn1080');
  var btnMp3 = document.getElementById('btnMp3');
  var btnPlVid = document.getElementById('btnPlVid');
  var btnPlMp3 = document.getElementById('btnPlMp3');
  var btnBatchToggle = document.getElementById('btnBatchBrowserToggle');
  var batchWrap = document.getElementById('batchBrowserWrap');
  var batchArea = document.getElementById('batchBrowserArea');
  var btnBatchGo = document.getElementById('btnBatchBrowserGo');
  var plBox = document.getElementById('plBox');
  var connPill = document.getElementById('connPill');
  var statusBox = document.getElementById('status');

  var activeUrl = '';
  var activeTitle = '';
  var activeTabId = null;

  function setStatus(text, kind) {
    statusBox.textContent = text || '';
    statusBox.className = 'status' + (kind ? ' ' + kind : '');
  }

  function setButtonsDisabled(flag) {
    [btnBrowserDl, sendBtn, btnBest, btn1080, btnMp3, btnPlVid, btnPlMp3].forEach(function (b) {
      if (b) b.disabled = flag;
    });
  }

  function checkConnection() {
    try {
      chrome.runtime.sendMessage({ type: 'SDN_PING' }, function (res) {
        if (res && res.ok) {
          connPill.textContent = '● متصل بـ AuraMedia';
          connPill.className = 'conn online';
        } else {
          connPill.textContent = '● وضع المتصفح فقط';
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
          urlBox.textContent = 'افتح صفحة فيديو/صورة أو استخدم دفعة الروابط بالأسفل.';
          setButtonsDisabled(true);
          return;
        }
        activeTabId = tab.id || null;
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
          setStatus(okMsg || '✅ بدأ التنزيل في AuraMedia', 'ok');
        } else {
          setStatus('⚠️ ' + ((reply && reply.error) || 'افتح برنامج AuraMedia أولاً'), 'err');
        }
        setButtonsDisabled(false);
      });
    } catch (_) {
      setStatus('⚠️ تعذّر الاتصال بالتطبيق', 'err');
      setButtonsDisabled(false);
    }
  }

  if (btnBrowserDl) {
    btnBrowserDl.addEventListener('click', function () {
      if (!activeUrl) return;
      setButtonsDisabled(true);
      setStatus('🌐 جاري الالتقاط عبر متصفح Chrome...', '');
      var fallbackToBg = function () {
        chrome.runtime.sendMessage({ type: 'SDN_BROWSER_URL_DOWNLOAD', url: activeUrl, mode: 'auto' }, function (bgRes) {
          if (bgRes && bgRes.ok) {
            setStatus('✅ بدأ التنزيل عبر Chrome VPN!', 'ok');
          } else {
            setStatus('⚠️ ' + ((bgRes && bgRes.error) || 'تعذر التقاط الوسائط في هذه الصفحة'), 'err');
          }
          setButtonsDisabled(false);
        });
      };
      if (activeTabId) {
        try {
          chrome.tabs.sendMessage(activeTabId, { type: 'SDN_CAPTURE_TAB_MEDIA', mode: 'auto' }, function (reply) {
            if (chrome.runtime.lastError || !reply || !reply.ok) {
              fallbackToBg();
              return;
            }
            setStatus(reply.count > 1 ? ('✅ تم تنزيل ' + reply.count + ' ملفات عبر Chrome!') : '✅ بدأ التنزيل عبر Chrome VPN!', 'ok');
            setButtonsDisabled(false);
          });
          return;
        } catch (_) {}
      }
      fallbackToBg();
    });
  }

  if (btnBatchToggle && batchWrap) {
    btnBatchToggle.addEventListener('click', function () {
      var open = batchWrap.style.display === 'block';
      batchWrap.style.display = open ? 'none' : 'block';
      if (!open && batchArea) batchArea.focus();
    });
  }

  if (btnBatchGo && batchArea) {
    btnBatchGo.addEventListener('click', function () {
      var raw = String(batchArea.value || '');
      var matches = raw.match(/https?:\/\/[^\s<>"'`]+/gi) || [];
      var unique = [];
      for (var i = 0; i < matches.length; i++) {
        if (unique.indexOf(matches[i]) === -1) unique.push(matches[i]);
      }
      if (!unique.length) {
        setStatus('⚠️ ألصق رابطاً واحداً على الأقل أولاً', 'err');
        return;
      }
      btnBatchGo.disabled = true;
      setStatus('🌐 جاري تنزيل ' + unique.length + ' رابط عبر Chrome VPN...', '');
      chrome.runtime.sendMessage({ type: 'SDN_BROWSER_BATCH', urls: unique, mode: 'auto' }, function (reply) {
        btnBatchGo.disabled = false;
        if (reply && reply.ok) {
          setStatus('✅ بدأ تنزيل ' + reply.downloaded + ' من ' + reply.total + ' رابط عبر Chrome!', 'ok');
          batchArea.value = '';
        } else {
          setStatus('⚠️ ' + ((reply && reply.error) || 'تعذر تنزيل الدفعة — تأكد من تفعيل إضافة VPN'), 'err');
        }
      });
    });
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
    dispatch({ action: 'fetch', url: activeUrl }, '✅ تم فتح الرابط داخل تطبيق AuraMedia');
  });

  checkConnection();
  loadCurrentTab();
})();
