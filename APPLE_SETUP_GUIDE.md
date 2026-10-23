# Corrected release — Revision 3, 23 October 2026

**पहले DEPLOY_COMPATIBILITY.md, फिर LOCAL_SETUP.md पढ़ें। यह revision पहले दिए गए ZIP को replace करती है।** इसमें old Android/web compatibility, versioned APIs, full audit के fixes, explicit AI consent, manual review queue, private company access, account erasure, secure invoice sharing और native privacy/build preparation शामिल हैं।

Production में नया `.env.production.example` और `scripts/check_release.py` भी लागू हैं। Local browser testing Apple purchase को verify नहीं करती; नया signed TestFlight build जरूरी है।

## App Privacy answers

Live deployment और Xcode Privacy Report देखकर सही declarations भरें। Code में account/contact information, account identifiers, expense/receipt photos, voice/audio, expense text, UPI/payment references, purchase history और optional location coordinates process हो सकते हैं। Account-linked data के लिए linked-to-user answers की जाँच करें। Device precision के अनुसार precise/coarse location बताएं; सिर्फ “approximate” न चुनें जबकि precise coordinates store हो रहे हों। Purposes app functionality, security/fraud prevention और संबंधित support हैं। Actual SDK behavior से tracking declaration verify करें; AI consent और ATT अलग चीजें हैं।

Age-rating, support/privacy URLs और selected storefronts भी actual service के अनुसार भरें। Privacy policy/receipt review live रखें।

---

# Bill4Pe — नया iOS build और Apple resubmission

23 October 2026 · App ID **6811051434** · Bundle ID **com.pytech.bill4pe**

**काम का सही क्रम: दोनों repositories update → backend configure/deploy → Apple products तैयार → नया GitHub build → TestFlight test → नया build और IAP साथ review में → approval के बाद release। केवल iOS ZIP push करना पूरा setup नहीं है।**

## 1. Application में क्या बदला है

| हिस्सा | iOS में नया व्यवहार |
| --- | --- |
| Individual account | Personal signup, login, expense capture, receipt upload, bill/PDF, history और account deletion रहेंगे। |
| Bill-generation fee | Server का configured fee रहेगा; सामान्य default 1%, nonzero fee पर minimum ₹1। Apple से खरीदे service credits से deduction होगी। |
| Credits खरीदना | Service credits screen पर 100, 250 और 500 credits के packs। Apple का purchase sheet और Apple द्वारा लौटाया localized price। |
| Wallet/PIN | Existing balance बना रहेगा। 4-digit **Bill4Pe PIN** से bill-generation spending confirm होगी। यह UPI PIN नहीं है। 1 credit ₹1 के service charge को cover करता है; cash withdrawal नहीं है। Apple-purchased credits expire नहीं होते। |
| Individual convenience fee का Razorpay/UPI checkout | iOS में हटाया और server पर रोका गया है। iOS में digital credits की खरीद Apple IAP से होगी। |
| असली merchant payment | Taxi/hotel जैसी वास्तविक सेवा का merchant payment और उसका receipt upload अलग रहेंगे। Service credits merchant को payment करने के लिए नहीं हैं। |
| Corporate acquisition | iOS में नया organization signup, employee-price tiers, monthly/quarterly/yearly खरीद और trial-acquisition screen हटाई गई है। |
| Existing corporate users | Approved organization के admin/employees login कर सकते हैं। Existing plan/access और company balance देख सकते हैं; iOS में plan खरीद या company wallet recharge नहीं है। |
| Corporate billing | Organization agreement के अनुसार बाहर manage होगा। Server पर company approval और expiry जाँची जाती है। किसी individual को केवल Corporate नाम देकर external checkout उपलब्ध नहीं किया जा सकता। |
| Android/web | Existing payment methods बने हैं। Web Super Admin में company के लिए iOS approval controls जोड़े गए हैं। Unsafe mock company funding production में default बंद है। |

Payment retries में duplicate credits/debits रोकने के लिए server ledger और atomic balance updates हैं। Interrupted Apple purchases app दोबारा खुलने पर verify करती है। Full signed refund/revocation notifications balance adjustment करती हैं।

## 2. कौन सा ZIP कहाँ लगाना है

1. **Bill4Pe_iOS_Apple_IAP_Update.zip** खोलें। उसके `bill4peios-main` के **अंदर का content** अपनी existing iOS GitHub repository में लगाएँ। `.github/workflows`, `ios`, `scripts`, `src`, package files सभी शामिल करें। Repository के अंदर एक अतिरिक्त `bill4peios-main` folder न बना दें।
2. **Bill4Pe_Web_Backend_IAP_Update.zip** के `bill4pe-main` का content existing web/backend repository में लगाएँ। इसमें updated `backend` और web `frontend` दोनों हैं।
3. Existing Git history, production `.env`, GitHub signing secrets और server configuration सुरक्षित रखें। Example `.env` को production `.env` पर पूरा overwrite न करें।
4. Code changes review करके दोनों repositories में commit/push करें। दोनों projects को आपस में पूरा merge न करें: iOS bundle identity `com.pytech.bill4pe` रहनी चाहिए।

ZIP source code हैं; signed IPA इनमें नहीं है। आपकी existing GitHub Action IPA बनाएगी और App Store Connect में upload करेगी।

## 3. पहले backend चालू करें

यह काम उस server पर होगा जहाँ `https://bill4pe.com/api` चलता है। अगर checkout की location अलग है, नीचे paths बदलें।

1. Existing deployment process से updated backend code server पर लाएँ। वर्तमान database और production `.env` का backup रखें।
2. उसी virtual environment में updated requirements install करें जो backend service इस्तेमाल करती है। Existing README के `/var/www/bill4pe` setup में उदाहरण:

```bash
cd /var/www/bill4pe/backend
./venv/bin/python -m pip install -r requirements.txt
```

3. Existing DB_NAME, MONGO_URL, JWT_SECRET और working provider keys preserve करें। Legacy compatibility की DEPLOY_COMPATIBILITY.md instructions पढ़ें। फिर `backend/.env.apple-iap.example` खोलकर अपनी existing `backend/.env` में ये values जोड़ें/अपडेट करें:

```dotenv
APPLE_IAP_ENABLED=true
APPLE_IAP_BUNDLE_ID=com.pytech.bill4pe
APPLE_IAP_APPLE_ID=6811051434
APPLE_IAP_ROOT_CERT_FILES=/var/www/bill4pe/backend/certs/apple/AppleRootCA-G3.cer,/var/www/bill4pe/backend/certs/apple/AppleRootCA-G2.cer
APPLE_IAP_SANDBOX_EMAILS=YOUR_BILL4PE_REVIEW_EMAIL,YOUR_BILL4PE_TEST_EMAIL
APPLE_IAP_SANDBOX_USER_IDS=
ALLOW_MOCK_RECHARGE=false
```

**Email placeholders को बदलना जरूरी है।** Sandbox allowlist में tester और Apple reviewer के **Bill4Pe login emails/account IDs** डालें, उनके Apple ID नहीं। पहले ये Bill4Pe accounts बना लें। TestFlight purchases भी sandbox होती हैं, इसलिए TestFlight में इसी allowlisted Bill4Pe account से login करें। सामान्य production customers को allowlist में न जोड़ें।

Bundled `backend/certs/apple` files public Apple certificates हैं; कोई private signing key नहीं। Paths absolute और readable हों। Existing DB/JWT/Razorpay/Gemini settings रखें। `PAYMENT_FLOW_MODE` आपकी बताई merchant-receipt flow के लिए `manual_upi_double_scan` होना चाहिए; कोई पुराना collect-and-payout mode चल रहा हो तो पहले deployment जाँचें।

4. MongoDB **4.2 या बाद का version** चाहिए। Apple library के online certificate checks के लिए server से Apple certificate-status services तक outbound network access और सही system clock चाहिए।
5. Readiness check चलाएँ:

```bash
cd /var/www/bill4pe/backend
./venv/bin/python scripts/check_apple_iap.py
```

यह config, certificates, library, database और indexes जाँचता है; purchases/credits नहीं बनाता। सभी checks पास होने चाहिए।

6. अपनी **existing backend service/process** restart करें। उसका नाम source ZIP से निश्चित नहीं है; उसी service manager का restart इस्तेमाल करें जो वर्तमान backend चला रहा है। दूसरी duplicate Uvicorn process शुरू न करें। Restart के logs में Apple IAP initialization failure न हो।
7. Updated web frontend भी existing deployment process से build/deploy करें; तभी web Super Admin में iOS approval buttons दिखेंगे। Existing Node setup में:

```bash
cd /var/www/bill4pe/frontend
npm ci --legacy-peer-deps
npm run build
```

Build को उसी location में serve करें जहाँ आपका current web deployment serve होता है। iOS GitHub Action backend deploy नहीं करती।

## 4. App Store Connect में तीन products बनाएँ

पहले **Business → Agreements** में Account Holder से Paid Apps Agreement active कराएँ और required banking/tax details पूरी करें। Free app में paid IAP बेचने के लिए भी यह setup जरूरी है।

[Bill4Pe App Store Connect](https://appstoreconnect.apple.com/apps/6811051434) → **Monetization → In-App Purchases → +**। तीनों का Type **Consumable** चुनें:

| Reference name | Product ID — बिल्कुल यही | Suggested display name | Description |
| --- | --- | --- | --- |
| Bill4Pe Credits 100 | `com.pytech.bill4pe.credits.100` | 100 Bill4Pe Service Credits | 100 credits for Bill4Pe bill generation. |
| Bill4Pe Credits 250 | `com.pytech.bill4pe.credits.250` | 250 Bill4Pe Service Credits | 250 credits for Bill4Pe bill generation. |
| Bill4Pe Credits 500 | `com.pytech.bill4pe.credits.500` | 500 Bill4Pe Service Credits | 500 credits for Bill4Pe bill generation. |

हर product में:

1. Localization/display name/description भरें। Product ID save के बाद बदल नहीं सकता। Subscription type न चुनें; यह implementation credit packs का है।
2. **Price Schedule** में अपनी selling price चुनें। 100 credits की Apple selling price अपने आप ₹100 नहीं है। Tax/commission और business margin देखकर उपलब्ध Apple price points में फैसला आपको करना है। App खरीदार को StoreKit वाला असली price दिखाएगी। Backend credit mapping 100/250/500 रहेगी।
3. **Availability** में वे countries/storefronts चुनें जहाँ app बेचना है।
4. **App Review Information** में नए TestFlight build की Service credits screen का screenshot और pack-use explanation दें। पुराने rejected corporate signup screenshots यहाँ न लगाएँ।
5. Missing Metadata दूर करें। पहली IAP review app version के साथ होगी; product अकेले approved होने का इंतजार करके app रोकना जरूरी नहीं। Promoted IAP setup इस change के लिए आवश्यक नहीं है।

## 5. Apple refund notifications configure करें

App → **General → App Information → General Information → App Store Server Notifications**:

| Field | Value |
| --- | --- |
| Production Server URL | `https://bill4pe.com/api/apple-iap/notifications` |
| Sandbox Server URL | `https://bill4pe.com/api/apple-iap/notifications` |
| Notification version | **Version 2**, दोनों में |

Backend पहले deploy हो और URL public HTTPS पर POST receive करे; login wall/WAF इसे रोक न रहा हो। Endpoint Apple के signed payload verify करता है। खाली browser GET पर 405 आना normal है; उससे पूरा notification test प्रमाणित नहीं होता।

## 6. Corporate access चालू करने का तरीका

Updated **web** Super Admin → **Companies**:

1. केवल वास्तविक organization/group agreement वाली company चुनें। Existing monthly/quarterly/yearly commercial terms रह सकते हैं; iOS में उनका checkout नहीं है।
2. Company subscription status **Active** करें।
3. **Approve iOS access** दबाकर agreement की वास्तविक future expiry date भरें। यह approval automatic renewal/payment नहीं है।
4. Agreement के अनुसार company balance और employee membership manage करें। Approved admin/employees company access से bill बना पाएँगे।
5. Expired/suspended/unapproved company का iOS access बंद रहेगा; profile/account deletion उपलब्ध रहेगी। Approval renew करने के लिए web admin में Disable iOS access करके फिर Approve iOS access के साथ नई expiry date भरें।

Apple review के लिए एक working approved company admin/employee demo login भी तैयार रखें। सिर्फ app reviewer को छिपाकर access देना नहीं—यही policy सभी iOS company users पर लागू है।

## 7. नया iOS build GitHub से बनाइए

1. iOS repo में updated code push होने के बाद **Actions → Bill4Pe iOS TestFlight → Run workflow** चुनें, updated branch चुनें। पुराने run का **Re-run jobs** इस्तेमाल न करें: workflow build number `GITHUB_RUN_NUMBER` लेती है और पुराना number duplicate हो सकता है।
2. Existing Apple signing secrets valid रखें। Bundle ID **com.pytech.bill4pe**, app version **1.0** है। Minimum iOS अब **15.0** है, जो Capacitor 7 और StoreKit 2 के लिए रखा गया है।
3. Workflow React build, Capacitor sync, StoreKit native bridge setup, Xcode archive, signing और upload करेगी। Workflow green हो और upload success हो। नई branch/repo में run number पहले से uploaded number से कम/duplicate हो तो unused higher build number तय करके workflow में set करना होगा।
4. App Store Connect → **TestFlight → iOS** में नया build process होने दें। Export Compliance prompt आए तो अपने app के वास्तविक encryption usage के अनुसार जवाब दें।
5. नया build अपने iPhone पर TestFlight से install करें। Source code यहाँ Linux पर validate हुआ है; actual Swift compilation और signing की पुष्टि इसी macOS workflow से होगी।

## 8. Review से पहले फोन पर ये test करें

- Personal signup: Corporate selector/plan pricing/trial button न दिखें; PIN setup और login काम करें।
- Service credits: तीन packs और Apple के localized prices दिखें। Allowlisted Bill4Pe test login से sandbox purchase करके balance सही बढ़े। Apple sandbox में real charge नहीं होता।
- Purchase cancel: balance न बढ़े। Purchase pending/verification failure हो तो दोबारा खरीदने से पहले **Check pending purchases** इस्तेमाल करें। App बंद/खोलने पर interrupted purchase केवल एक बार credit हो।
- Merchant receipt flow: वास्तविक या वैध परीक्षण receipt से expense बनाएँ; असली merchant payment अलग रहे। Fee summary देखकर Bill4Pe PIN डालें, correct fee कटे और PDF बने। गलत PIN पर deduction न हो। Retry पर एक bill की fee दोबारा न कटे।
- Fee देने के लिए iOS में Razorpay/PhonePe/Paytm checkout विकल्प न दिखे; कम balance पर Apple credit packs खुलें और bill पर वापस आ सकें।
- Corporate demo: existing admin/employee login, company balance, expense और PDF काम करें; organization registration/plan buy/recharge न दिखे। Unapproved organization access blocked रहे।
- Profile से account delete करने का रास्ता उपलब्ध हो।
- Production/sandbox notification configuration और full-refund balance adjustment deployment पर verify करें। केवल local mock tests को real Apple verification का विकल्प न मानें।

नए Wallet, personal signup और corporate access screens के screenshots लें; इन्हें IAP review screenshot/optional review attachments में इस्तेमाल करें।

## 9. नया build और IAP साथ App Review में भेजें

1. App → **Distribution → iOS App 1.0 → Edit** खोलें। **Build** section से rejected **1.0 (7)** हटाकर नया tested build चुनें, Save करें। App record या Bundle ID delete न करें।
2. आपका पुराना submission **Unresolved Issues** में है। Apple इस state के existing submission में नए items add करने नहीं देता। App Review → पुराने submission के **Resolve** में rejected app item के पास **Remove (–)** से उसे हटाएँ; जरूरत हो तो UI में उपलब्ध Cancel Submission से पुराना draft समाप्त करें। Corrected app version और तीन नए IAP के लिए **नया submission draft** बनाएँ। यह app listing delete करना नहीं है।
3. **Monetization → In-App Purchases** में हर तैयार product खोलें → **Add for Review** → **Create New Submission**, या उसी नए draft को चुनें। पहली consumable IAP पर platform/app version माँगे तो **iOS / 1.0 का corrected version** चुनें। बाकी दोनों products भी इसी draft में Add for Review करें। Version page में **In-App Purchases and Subscriptions → +** उपलब्ध हो तो वहाँ से attach करना भी संभव है। लक्ष्य यही है: नया app build और तीनों IAP **एक ही draft** में हों, उसके बाद ही Submit for Review दबाएँ।
4. Store listing/screenshots से पुराने corporate signup, pricing/trial और iOS external convenience-fee payment के दावे हटाएँ। Description में बताइए कि individual bill generation में in-app credits लग सकते हैं। Company plan pricing web पर हो सकती है, पर iOS description से external purchase CTA न दें।
5. **App Review Information → Sign-in required** चुनें। वास्तविक, working **Bill4Pe individual demo username/password** भरें। Corporate demo credentials और steps नीचे Notes में दें। Reviewer को OTP/भुगतान की वजह से login पर अटकना न पड़े। Demo email को backend sandbox allowlist में रखें। PIN set है तो Bill4Pe test PIN भी Notes में दें। अपने personal/UPI PIN न दें।
6. App Privacy answers और privacy policy में account-linked Apple purchase transaction data का वास्तविक उपयोग reflect हो रहा है, इसकी जाँच करें; सही declarations आपके data use पर निर्भर हैं। Support/Privacy URLs reachable रखें।
7. Notes template नीचे है। सभी `[PLACEHOLDERS]` भरें और केवल वे दावे रखें जो नए TestFlight build पर आपने test किए हैं। फिर **Add for Review**, submission summary में app + तीन IAP जाँचें, और **Submit for Review/Resubmit** करें। सिर्फ Resolution Center में reply भेजने से नया binary submit नहीं होता।

### App Review Notes / reply template

```text
Hello App Review Team,

Please review version 1.0, build [NEW BUILD NUMBER], replacing rejected build 7.

We addressed Guidelines 3.1.1 and 3.1.3(c):
1. New organization registration, corporate plan selection/pricing, trial signup, and external corporate subscription/recharge checkout have been removed from the iOS app.
2. Individual users can register and purchase Bill4Pe service-credit packs through Apple In-App Purchase. The Wallet / Service credits screen offers these consumables:
   com.pytech.bill4pe.credits.100
   com.pytech.bill4pe.credits.250
   com.pytech.bill4pe.credits.500
3. These credits pay only for the app's digital bill-generation service. One credit covers INR 1 of service charges. Apple-purchased credits do not expire and cannot be withdrawn as cash. Prices are displayed by StoreKit.
4. The user's payment to a real-world merchant is separate. The user pays that merchant and uploads a payment receipt; this does not purchase Bill4Pe digital services.
5. Corporate access is limited to existing authorized members of approved organizations under organization/group agreements. The iOS app does not sell these agreements to individuals or offer external checkout for digital services.

6. In the submitted iOS build, optional Google Gemini processing requires explicit user permission before sharing images, payment screenshots, voice or text. Declining preserves manual expense entry and authorized human receipt review.
7. Privacy, Terms and Support are available at login and in Profile. Account deletion is available before PIN setup and removes personal receipt/OCR/profile data while retaining minimized necessary financial records with disclosed exceptions.
8. Organization receipt access is tenant scoped. Invoice sharing in the submitted iOS build uses a PDF file or a revocable, expiring invoice-only link, never a login credential.
9. iOS privacy manifests, permission descriptions and document export configuration are included in the native build.

Individual demo: [BILL4PE EMAIL] / [PASSWORD]
Bill4Pe wallet PIN, if already set: [TEST PIN]
Steps: sign in -> Wallet / Service credits -> choose a pack -> Apple purchase confirmation. Then create an expense, complete the merchant-receipt flow and confirm the displayed generation charge with the Bill4Pe PIN.

Approved organization demo: [BILL4PE CORPORATE EMAIL] / [PASSWORD]
Employee code, if needed: [EXISTING EMPLOYEE CODE]
Steps: sign in using the organization account -> Company -> view existing access/balance -> create a bill. Organization access is already provisioned for this demo.

These demo Bill4Pe accounts are enabled for Apple's sandbox review transactions. The three In-App Purchases are included with this app version submission. Updated screenshots are attached.

Thank you.
```

## 10. Approval के बाद users तक कैसे पहुँचेगा

- Automatic release चुना है तो approval के बाद Apple selected release option के अनुसार publish करेगा।
- Manual release चुना है तो status **Pending Developer Release** पर **Release This Version** दबाएँ।
- **Ready for Distribution** के साथ intended storefronts में availability भी सही होनी चाहिए। App Store पर दिखने में release के बाद 24 घंटे तक लग सकते हैं। केवल TestFlight upload या Ready for Review status public release नहीं है।
- Approval Apple की review पर निर्भर है। इस update से rejection के दोनों बताए flows address किए गए हैं; approval की guarantee नहीं दी जा सकती।

## अगर कुछ अटके

| समस्या | क्या जाँचना है |
| --- | --- |
| Apple purchases unavailable | Backend env, certificate paths, readiness script, initialization logs और correct API deployment। |
| Packs के prices नहीं दिखे | Product IDs exact हों, Paid Apps Agreement active हो, prices/availability/localization पूरी हो। Sandbox product metadata propagate होने में लगभग एक घंटे तक लग सकता है। |
| Sandbox purchase rejected / 403 | App में login Bill4Pe email/ID allowlisted है? Apple ID को allowlist करके यह ठीक नहीं होगा। |
| Purchase सफल पर credits नहीं आए | उसी Bill4Pe account से pending purchases check करें; verification/network error logs जाँचें। नया pack दोबारा खरीदकर समस्या ढकें नहीं। |
| Company login के बाद access inactive | Company Active, iOS approval, future expiry और active membership जाँचें। |
| Duplicate build number | पुराने workflow को rerun करने की जगह नया run और unused build number। |
| IAP version में attach नहीं हो रहे | पुराना Unresolved Issues draft नए items नहीं लेता; corrected app + IAP का fresh draft बनाएँ। |

### Server maintenance

Financial markers (`apple_iap_credits`, `apple_iap_refunds`, `wallet_fee_debits`) और transaction/audit collections idempotency के लिए जरूरी हैं; इन्हें routine cleanup में न हटाएँ। Database backups रखें। Full refunds/revocations automatic हैं। Apple partial refunds, advanced refund adjustments और `REFUND_REVERSED` notifications manual reconciliation के लिए audit में `requires_reconciliation` और HTTP 503 देती हैं; इन्हें monitor करके ledger के अनुसार resolve करना होगा। Spent refunded credits से balance negative हो सकता है; app कोई external bank debit नहीं करती।

### Official Apple references

- [App Review Guidelines — payments and enterprise services](https://developer.apple.com/app-store/review/guidelines/#in-app-purchase)
- [Create consumable In-App Purchases](https://developer.apple.com/help/app-store-connect/manage-in-app-purchases/create-consumable-or-non-consumable-in-app-purchases/)
- [Submit IAP with an app version](https://developer.apple.com/help/app-store-connect/manage-submissions-to-app-review/submit-an-in-app-purchase/)
- [Manage unresolved review issues](https://developer.apple.com/help/app-store-connect/manage-submissions-to-app-review/manage-a-submission-with-unresolved-issues/)
- [Set V2 notification URLs](https://developer.apple.com/help/app-store-connect/configure-in-app-purchase-settings/enter-server-urls-for-app-store-server-notifications/)
- [Paid Apps Agreement](https://developer.apple.com/help/app-store-connect/manage-agreements/sign-and-update-agreements/)
- [Select a release option and release manually](https://developer.apple.com/help/app-store-connect/manage-your-apps-availability/select-an-app-store-version-release-option/)
- [Apple public PKI certificates](https://www.apple.com/certificateauthority/)
