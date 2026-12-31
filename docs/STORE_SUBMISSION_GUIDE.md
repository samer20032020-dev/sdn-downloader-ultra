# دليل نشر إضافة SDN على متجر Chrome Web Store وMicrosoft Edge Add-ons
*(للحصول على إشعار «تفعيل الإضافة» التلقائي داخل المتصفح مثل برامج التنزيل الكبرى تماماً)*

---

## 1. الملفات الجاهزة داخل مجلد `dist/`
1. **حزمة متجر Chrome / Microsoft Edge / Brave:** `dist/AuraMedia_Browser_Extension_Store.zip` (تحتوي على `manifest.json` في الجذر مباشرة مع الأيقونات وكل الملفات اللازمة).
2. **حزمة متجر Mozilla Firefox (AMO — مجاني 100%):** `dist/AuraMedia_Firefox_Extension_AMO.zip` (تحتوي على `manifest.firefox.json` كـ `manifest.json` في الجذر مع `gecko.id` و`data_collection_permissions: none`).
3. **صور المتجر الجاهزة:**
   - صورة العرض (`1280×800` PNG): `dist/store_kit/store_screenshot_1280x800.png`
   - صورة البلاطة المصغّرة (`440×280` PNG): `dist/store_kit/store_promo_440x280.png`
   - الأيقونة (`128×128` PNG): `extension/icons/icon128.png`
4. **رابط سياسة الخصوصية المباشر (HTTPS جاهز):**
   ```text
   https://samer20032020-dev.github.io/sdn-downloader-ultra/privacy.html
   ```

---

## 2. الخطوة الأولى (مجاناً 100%): Microsoft Edge Add-ons
1. افتح لوحة مطوّري Edge: <https://partner.microsoft.com/en-us/dashboard/microsoftedge/overview>
2. سجّل الدخول بحساب Microsoft (التسجيل **مجاني تماماً بدون رسوم**).
3. اضغط **Create new extension** وارفع ملف `dist/AuraMedia_Browser_Extension_Store.zip`.
4. انسخ النصوص الجاهزة من القسم (5) بالأسفل والصقها في الحقول، ثم ارفع الصورة `store_screenshot_1280x800.png` ورابط الخصوصية أعلاه واضغط **Publish**.
5. بمجرد الموافقة، انسخ معرّف الإضافة (`EDGE_ADDONS_ID`) من رابط صفحتها في المتجر.

---

## 3. الخطوة الثانية (مجاناً 100%): Mozilla Firefox Add-ons (AMO)
1. افتح لوحة مطوّري Firefox: <https://addons.mozilla.org/developers/addon/submit/distribution>
2. سجّل بحساب Mozilla (**مجاني 100% بدون أي رسوم**).
3. اختر **On this site** (للنشر في متجر Firefox) أو **On your own** (للتوقيع التلقائي الفوري خلال دقيقتين!) وارفع **`dist/AuraMedia_Firefox_Extension_AMO.zip`**.
4. أجب على سؤال Source Code بـ **No** (لا يوجد كود مضغوط/obfuscated — الكود مقروء 100%)، والصق النصوص من القسم (5) ورابط سياسة الخصوصية.
5. بمجرد الموافقة، أرسل لنا رابط الإضافة في Firefox (`FIREFOX_ADDON_URL`) ليقوم مثبّت SDN بفتحها وتثبيتها تلقائياً لكل مستخدم Firefox بنقرة واحدة!

---

## 4. لاحقاً عند توفر $5: Google Chrome Web Store (ويُفعّل Brave تلقائياً معه!)
> **معلومة مهمّة عن Brave:** متصفح **Brave** لا يملك متجراً منفصلاً، بل يعتمد مباشرةً على **Google Chrome Web Store**. لذلك بمجرد نشر الإضافة على Chrome Web Store ووضع معرّفها في `CHROME_WEB_STORE_ID`، يقوم مثبّت SDN تلقائياً بتسجيلها في **Google Chrome وBrave معاً** في Windows Registry ليظهر نفس الإشعار الأصلي (**«تفعيل الإضافة»**) في المتصفحين!

1. افتح لوحة مطوّري Chrome Web Store: <https://chrome.google.com/webstore/devconsole>
2. فعّل حساب المطوّر (رسوم Google لمرة واحدة فقط بقيمة `$5`).
3. اضغط **New Item** وارفع ملف `dist/AuraMedia_Browser_Extension_Store.zip`.
4. املأ الحقول باستخدام النصوص الجاهزة في القسم (5) بالأسفل (مع الانتباه **لعدم ذكر تنزيل فيديوهات YouTube** في وصف المتجر لأن سياسة Chrome Web Store تمنع تلك العبارة!).
5. ارفع `store_screenshot_1280x800.png` و`store_promo_440x280.png`، واضغط **Submit for review** (تأخذ المراجعة عادةً 1 إلى 3 أيام).
6. بمجرد القبول، انسخ **Extension ID** (32 حرفاً، يظهر في أعلى الصفحة).

---

## 5. النصوص والإجابات الجاهزة للنسخ واللصق (Edge & Firefox & Chrome)

### Title (الاسم)
```text
AuraMedia — Smart Capture
```

### Summary (الوصف المختصر)
```text
Connect your browser to the SDN Downloader Ultra desktop app to send and manage media and file links in one click.
```

### Detailed Description (الوصف التفصيلي)
```text
AuraMedia — Smart Capture is the official local companion extension for the SDN Downloader Ultra desktop download manager on Windows.

Key Features:
• One-click handoff: Send any web page or direct link from the toolbar popup, right-click context menu, or keyboard shortcut (Alt+Shift+S) straight to your local SDN Downloader Ultra desktop app.
• Live local connection status: Instantly see whether your desktop SDN app is open and ready on 127.0.0.1:4567.
• Lightweight & private: Runs 100% locally with zero tracking, zero ads, and zero external servers.

Requirement:
This extension requires the free SDN Downloader Ultra desktop application installed on Windows:
https://github.com/samer20032020-dev/sdn-downloader-ultra/releases/latest
```

### Category (التصنيف)
```text
Workflow & Planning (or Productivity / Tools)
```

### Privacy Policy URL (رابط سياسة الخصوصية)
```text
https://samer20032020-dev.github.io/sdn-downloader-ultra/privacy.html
```

### Single Purpose Description (الغرض الواحد — تبويب Privacy في Chrome)
```text
Sends user-selected page or file URLs from the browser directly to the user's locally installed SDN Downloader Ultra Windows desktop application over localhost (127.0.0.1:4567).
```

### Permission Justifications (تبرير الصلاحيات — تبويب Privacy في Chrome)
- **`activeTab`**:
  ```text
  Used only when the user clicks the extension popup or presses Alt+Shift+S to read the active tab's URL and title and forward it to the local SDN desktop application.
  ```
- **`contextMenus`**:
  ```text
  Adds right-click context menu entries so the user can send any link or page directly to their local SDN Downloader Ultra desktop application.
  ```
- **`notifications`**:
  ```text
  Displays a brief local confirmation notification when a link has been sent to the local SDN desktop application or when the desktop app needs to be opened first.
  ```
- **`host_permissions (http://127.0.0.1:4567/*)`**:
  ```text
  Required strictly to communicate with the user's locally running SDN Downloader Ultra desktop HTTP bridge on loopback address 127.0.0.1:4567. No external servers are ever contacted.
  ```
- **Content Scripts (`http://*/*`, `https://*/*`)**:
  ```text
  Displays a lightweight, dismissible floating capture shortcut on pages containing media players so the user can send the current URL to their local SDN desktop app with one click. No page data is stored or sent anywhere unless explicitly triggered by the user, and only to localhost (127.0.0.1:4567).
  ```
- **Are you using remote code?** -> **No, I am not using remote code.**
- **Data Usage (What user data do you collect?)** -> **لا تحدّد أي خانة (None / We do not collect or transmit any user data)**، وفعّل الـ 3 إقرارات بالأسفل.

---

## 5. الخطوة الأخيرة (التفعيل التلقائي الكامل داخل المثبّت!)
بعد قبول الإضافة واستلام الـ ID، أرسله لنا هنا (أو ضعه مباشرة في `version.py`):
```python
CHROME_WEB_STORE_ID = "ضع_معرف_كروم_هنا"
EDGE_ADDONS_ID = "ضع_معرف_ايدج_هنا"
```
وسيُفعَّل تلقائياً التسجيل في Windows Registry داخل `installer_gui.py` ليظهر للمستخدمين نفس إشعار Chrome وEdge الأصلي (**«تفعيل الإضافة»**) تلقائياً فور التثبيت!
