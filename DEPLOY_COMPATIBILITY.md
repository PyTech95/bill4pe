# Bill4Pe — Revision 3: Android/web compatibility और सुरक्षित server update

23 October 2026. Revision 3 पुराने ZIPs को replace करती है। पहले यह guide पढ़ें, फिर LOCAL_SETUP.md और APPLE_SETUP_GUIDE.md। Source code तैयार है; production deployment, real APK/device और provider tests यहाँ नहीं किए गए हैं।

## क्या बदला और क्यों

| Client | API | व्यवहार |
| --- | --- | --- |
| पहले से installed Android / पुराना cached web | `/api/...` | Existing request bodies, token/session format, screenshot-only receipt upload और पुराने document download routes support होते हैं। |
| इस ZIP से नया iOS / rebuilt web | `/api/v2/...` | Explicit AI choice, manual review विकल्प और Bearer-only document downloads। |
| Signed modern/iOS session पुराने URL पर जाए | Strict modern rules | पुराने URL या header हटाने से iOS खरीद/consent नियम bypass नहीं होते। |

एक ही backend process, Mongo database, users, wallet balances, ledgers और transactions हैं। अलग iOS wallet/database या duplicate user नहीं बनते। Existing JWT secret रखने पर सामान्य पुराने sessions चलते रहेंगे। Rate limits दोनों API aliases के बीच साझा हैं। Apple configuration fail होने पर पुराने Android/web checkout को बंद करने की जरूरत नहीं है।

## पुराना Android कैसे चलेगा

- `LEGACY_API_COMPAT_ENABLED=true` default है। Existing production `.env` में यह नया variable न भी हो तो legacy support चालू रहेगा। इसे अभी false न करें।
- पुराने clients के AI/receipt flow का existing processing behavior केवल उस account के लिए preserve है जिसमें `privacy_consent` record अभी है ही नहीं। इससे कोई नया consent record या permission अपने-आप नहीं बनती। Production में पुराने Google setup/processing arrangement की जिम्मेदारी operator की रहेगी।
- किसी user का recorded decline/withdrawal सभी clients पर माना जाएगा। Null, invalid, पुराने version या declined record को हटाकर AI चालू न करें। ऐसा account updated website पर उसी login से अपना वास्तविक choice बदल सकता है। New iOS/web हमेशा current explicit choice माँगते हैं।
- पुराने screenshot-only request में वैध AI verification पहले की तरह आगे बढ़ सकती है। गलत/unverified receipt से fee payment करके bill निकालने का bypass बंद रहेगा। User के manual review चुनने, permission वापस लेने या provider बंद होने पर तुरंत automatic generation का दावा नहीं किया जाता।
- पुराने PDF/report/CSV query-token GET routes सीमित compatibility के लिए चलते हैं: valid token, correct owner, expiry/deletion checks जरूरी हैं। दूसरे APIs और mutations में query-token authentication नहीं खुलती। New iOS/web का signed session यहाँ भी query token इस्तेमाल नहीं कर सकता।
- **पुराने client के download URL में full login credential मौजूद रह सकता है।** उसे आगे share न करें; PDF file share करें। इस जोखिम को पूरी तरह हटाने के लिए भविष्य में पुराने client को update करना होगा। Uvicorn में query redaction जोड़ी है; Nginx/CDN/proxy logs का अलग से configuration करना जरूरी है।

यह compatibility security fixes को वापस नहीं करती। Deleted/inactive accounts, दूसरे company के receipts, invalid receipts, wrong PIN, fake payments और unauthorized corporate access block रहेंगे। Existing valid fees, Razorpay/UPI payment routes, configured plans और balances reset नहीं किए जाते।

## Server पर क्या करना है

1. **दोनों GitHub repositories में सही source लगाएँ।** Web/backend ZIP का `bill4pe-main` content existing backend/web repository में और iOS ZIP का `bill4peios-main` content existing iOS repository में। Nested extra folders न बनाएँ। Git history और private files बचाएँ।
2. पहले current commit, service command, frontend serving path और Python environment का record लें। Code, MongoDB और `.env` का verified backup रखें। Actual secrets GitHub/chat में न डालें।
3. Production को छेड़े बिना अलग checkout/release directory में नया code और अलग virtual environment तैयार करें। Staging में अलग database और test credentials प्रयोग करें। Running service की active virtualenv में dependencies बदलते हुए deployment न करें।
4. Existing production environment को **merge/preserve** करें; `.env.production.example` से पूरा replace न करें। `MONGO_URL`, `DB_NAME`, `JWT_SECRET`, working Razorpay/webhook/SMS/Gemini keys और payment-flow mode बनाए रखें। अलग JWT secret देने से पुराने users logout होंगे; database name बदलने से पुराना data गायब जैसा लगेगा। Production JWT छोटा/unsafe हो तो planned rotation जरूरी होगी—यह silent zero-impact change नहीं है।
5. नए release virtualenv में runtime requirements install करें और actual service environment के साथ नीचे checks चलाएँ। इन paths को अपने checkout/virtualenv के अनुसार बदलें:

```bash
cd /var/www/bill4pe-release-v3/backend
./.venv-release-v3/bin/python -m pip install -r requirements.txt
./.venv-release-v3/bin/python scripts/check_upgrade.py
./.venv-release-v3/bin/python scripts/check_release.py
./.venv-release-v3/bin/python scripts/check_apple_iap.py
```

`check_upgrade.py` **read-only** है: accounts, balances, indexes या data नहीं बदलता। OTP/admin settings और compatibility flags जाँचता है। यह Demo/Live setting अपने-आप नहीं बदलता। `check_release.py` अलग release-readiness check है और screen OTP पर fail रहेगा; Apple checker required indexes initialize कर सकता है। कोई check SMS/AI/purchase नहीं करता। Apple checker iOS enable होने से पहले fail होगा तो उसे ठीक किए बिना iOS release न करें; पुराने clients के लिए केवल Apple configuration failure server shutdown का कारण नहीं है।

**अभी existing screen OTP रखना हो:** नई release की private `.env` में `APP_ENV=production` बनाए रखें और `OTP_ALLOW_DEMO_IN_PRODUCTION=true`, `OTP_MODE=development` जोड़ें। Existing Admin setting Demo रहे। Stored Admin mode environment fallback पर priority रखता है; stored Live mode होने पर यह flag Demo में वापस नहीं करेगा। इस explicit compatibility setting पर MSG91 API key/template की जरूरत नहीं है। Web के लिए `development_otp` और already-built iOS के लिए `demo_hint` दोनों मिलते हैं। Rate limit, expiry और single-use behavior बने रहते हैं। यह phone ownership verify नहीं करता: किसी दूसरे व्यक्ति का नंबर भरने वाले को भी screen code मिल सकता है। इसे secure live phone verification या Apple approval का प्रमाण न मानें।

**बाद में Live SMS करना हो:** real API key के साथ server environment में `MSG91_OTP_TEMPLATE_ID` दें। यह MSG91 के **OTP → Templates** में मिलने वाला ID है। Code send request में template ID और `authkey` header भेजता है; missing/placeholder template पर resend/rate-limit state बदले बिना रुकता है। Existing API key runtime admin setting या `MSG91_AUTH_KEY` से ली जाती है; template server-only configuration है। Config ready होने पर Admin से Live चुनें और dedicated account पर actual SMS send तथा correct/incorrect/expired OTP verification जाँचें। `OTP_ALLOW_DEMO_IN_PRODUCTION=false` करके restart करने पर production में screen OTP बंद रहता है। Live provider fail होने पर code अपने-आप screen OTP में fallback नहीं करता। केवल preflight pass होना SMS delivery की पुष्टि नहीं है।

6. Staging में current Android release के source/API request shapes और updated web/iOS साथ test करें: existing login/OTP, personal/corporate wallet, recharge, PIN, screenshot receipt, same-bill retry, fee checkout, PDF/report/CSV, company membership और receipt review। Recorded opt-out को respect करना expected behavior है। Test data को real customer records से न मिलाएँ।
7. Checks और staging सही होने पर existing deployment/service manager से नए release path/virtualenv पर **controlled cutover** करें। Exact systemd/PM2 service name और Nginx config यहाँ से अनुमान नहीं लगाए गए हैं। नई duplicate Uvicorn service या अलग wallet database शुरू न करें। Server restart में brief interruption हो सकती है; zero-downtime की guarantee नहीं है।
8. Updated web frontend build/deploy करें। Existing `/api/` proxy को `/api/v2/` भी उसी backend तक पहुँचाना होगा; SPA fallback को API response में HTML नहीं देना चाहिए। दोनों checks public HTTPS से देखें:

```bash
curl -fsS https://bill4pe.com/api/version
curl -fsS https://bill4pe.com/api/v2/version
curl -fsS https://bill4pe.com/api/health
curl -fsS https://bill4pe.com/api/v2/health
```

Version response में `legacy_compat_enabled: true` और दोनों contracts मिलेंगे। यह केवल routing check है; payment/SMS की पुष्टि नहीं। Actual Play Store Android पर dedicated test account से smoke test करें; error rate, payment callbacks और balances देखें।

9. Backend/web के बाद नया iOS GitHub workflow run करें, TestFlight पर वास्तविक StoreKit/pending/refund/PIN/share/consent/review test करें और tested build + तीन IAP साथ App Review में भेजें। Exact Apple fields/products/review-note template APPLE_SETUP_GUIDE.md में हैं।

## Existing code update का practical तरीका

आपका GitHub push server को अपने-आप update नहीं करता, जब तक आपने auto-deploy configured न किया हो। Production पर direct pull/restart से पहले ऊपर staging/preflight करें। Preferred तरीका नया release checkout है ताकि पुराना running code untouched रहे। Existing setup direct checkout इस्तेमाल करता हो तो actual process के अनुसार maintenance/cutover तय करें; अनुमानित service commands copy-paste न करें।

एक optional release-checkout उदाहरण, existing repository path/branch confirm करके:

```bash
git -C /var/www/bill4pe fetch origin
git -C /var/www/bill4pe worktree add --detach /var/www/bill4pe-release-v3 origin/main
python3.12 -m venv /var/www/bill4pe-release-v3/backend/.venv-release-v3
```

यह example service restart या database copy नहीं करता। New release की private environment file/deployment variables को current approved configuration से दें; copied `.env` कभी commit न करें। Existing worktree path पहले से हो तो command रुकने दें, delete/overwrite न करें।

## Query strings को proxy logs से हटाना

Uvicorn access logging filter queries हटाता है। Nginx में download token `$request` और `$http_referer` से log हो सकता है। Existing Nginx configuration का backup लेकर **http context** में अलग format और intended server/location पर access_log चुनें:

```nginx
# http context:
log_format bill4pe_no_query '$remote_addr [$time_local] "$request_method $uri $server_protocol" $status $body_bytes_sent';
# Existing Bill4Pe server/location context:
access_log /var/log/nginx/bill4pe-access.log bill4pe_no_query;
```

Existing site config को पूरा replace न करें। Validate `nginx -t` before reload, और upstream/CDN/error tracing logs भी queries न capture करें। पुराने exposed tokens को केवल log-format बदलने से revoke नहीं किया जाता; जरूरत पर verified session rotation करें।

## Rollback

- Cutover से पहले previous code/environment और tested rollback रखें।
- New financial transactions आने के बाद pre-deploy database snapshot restore करके rollback न करें: इससे purchases/refunds/debits मिट सकते हैं। Ledger/refund/replay markers preserve करना जरूरी है।
- Modern clients public/review use में आने के बाद ऐसा old backend rollback न करें जिसमें `/api/v2` नहीं है। Rollback target को modern routes/contracts support करने होंगे; जरूरत पर compatible fix forward करें।
- Account deletion/consent choices या company access flags को backfill/reset करके rollback न करें।

## Verification और बची हुई जाँच

MSG91 template fix के बाद 264 backend regressions/15 isolated suites पास हैं। Earlier unchanged frontend validation में iOS React 51 tests/7 suites और web React 36 tests/5 suites पास थे। Both React production builds passed; iOS में existing dependency की तीन source-map warnings थीं। Native source checker, Python compilation/dependency checks और API aliases/lifecycle import inspection पहले passed थे। इस backend-only fix के लिए frontend builds दोबारा नहीं बदले गए।

Tests isolated database/provider mocks और offline Apple fixtures पर हैं। Actual VPS configuration, currently published APK, native Swift archive/signing, physical iPhone और live SMS/Gemini/Razorpay/Apple delivery यहाँ verify नहीं हुई है। इसलिए ये ZIP compatibility work देती है, हर unknown deployment पर 100% guarantee नहीं। Current published Android API/source इस supplied baseline से अलग हो तो staging में उस difference को जाँचना होगा।
