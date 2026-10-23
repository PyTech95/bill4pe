import React from 'react';
import { Link } from 'react-router-dom';
import LegalLayout, { H2, P, UL } from '@/components/LegalLayout';

export default function Privacy() {
  return <LegalLayout title="Privacy Policy" updatedOn="October 23, 2026">
    <P>Bill4Pe provides expense capture, receipt review, reports and self-generated expense invoices. Contact privacy@bill4pe.com or <Link to="/contact" className="underline">Support</Link> about this policy or your information.</P>
    <H2>Information we process</H2>
    <UL>
      <li>Account name, email, phone number, password/PIN hashes and organization membership. We do not store your raw password or Bill4Pe PIN.</li>
      <li>Expense items, amounts, notes, invoice details, merchant names and UPI identifiers that you enter or scan.</li>
      <li>Uploaded receipt/payment images and extracted information, which can include payer/payee names, bank/UPI details and transaction references. Receipt images are stored privately to support expense records, review and disputes.</li>
      <li>When you choose voice features, recordings and transcribed expense text. Transient processing files are cleaned up after the request; saved expense text remains with your account.</li>
      <li>Apple purchase transaction identifiers, an app-account token, purchased service-credit units, refund records and balance/debit history. Apple handles payment credentials for Apple purchases.</li>
      <li>Location coordinates after system permission and your feature action. Precision depends on device settings. Location is optional; you can enter route/address information manually.</li>
      <li>Operational request/security data, including IP addresses and error/rate-limit information needed to run the service.</li>
    </UL>
    <H2>Optional AI processing</H2>
    <P>In this version, before AI processing we ask for explicit permission to send selected images, payment screenshots, audio or expense text to Google Gemini through our server. The purpose is receipt/item extraction, transcription and expense suggestions. Uploaded material may itself contain personal or financial information; we do not claim it is anonymous. Only upload material you are authorized to share.</P>
    <P>You can decline and use manual expense entry and human receipt review. Automatic AI suggestions stay off without permission. Change or withdraw permission in Profile → Privacy controls. Withdrawal stops future AI requests after it reaches the server; it cannot undo a request already processed.</P>
    <P>Older installed versions may retain their original AI workflow until updated and may not display these new controls. To record a current choice, sign in to the Bill4Pe website with the same account and use Profile → Privacy controls. A recorded decline applies to future processing from both older and current versions. Update older apps to receive the new in-app choices.</P>
    <P>We do not use these uploads to train a Bill4Pe model. Google processing, security logging and retention are governed by its applicable API terms and processing agreement. Operators must maintain an appropriate billing-enabled service arrangement for production AI, including older app workflows. The current release checks operator confirmation before enabling its new AI features; this does not certify the provider account or its terms automatically. See <a href="https://ai.google.dev/gemini-api/terms" className="underline" target="_blank" rel="noreferrer">Google Gemini API terms</a>. Temporary provider safety records may remain under those terms after our processing files are removed.</P>
    <H2>Other sharing and access</H2>
    <UL>
      <li>Cloud/database infrastructure processes account and expense information to provide the service.</li>
      <li>Apple processes In-App Purchases and sends signed transaction/refund information. Existing web/Android payment methods may use Razorpay; payment credentials are processed by that provider.</li>
      <li>In this version, OpenStreetMap Nominatim receives coordinates and network request information when you explicitly choose its optional address lookup and permit sharing. Older versions may perform a lookup after location permission; turn off their location permission if you do not want that lookup. See <a href="https://osmfoundation.org/wiki/Privacy_Policy" className="underline" target="_blank" rel="noreferrer">OpenStreetMap privacy information</a>.</li>
      <li>Authorized organization administrators access company expense records within their organization. Authorized Bill4Pe operators may review receipts for support, manual verification, fraud prevention or disputes.</li>
      <li>When sharing through this version, recipients receive the PDF or an expiring invoice-only link. These new links do not contain your login token. Older versions may generate credential-bearing download URLs: do not forward those URLs; share the downloaded PDF file and update the app instead. Recipients may keep copies you send; revoke a link from the bill screen to stop future access through that link.</li>
      <li>Information may be disclosed when required by a valid legal process. We do not sell personal information or use it for advertising tracking.</li>
    </UL>
    <H2>Retention and account deletion</H2>
    <P>Account-linked expenses, receipt images and reports are kept while your account is active. Deleting an individual expense/report removes that selected record; payment evidence may remain linked to its transaction until account deletion or a verified privacy request. Delete your account from Profile, including before PIN setup. The account is disabled first, then personal receipt images, raw OCR, saved expense content, reports, profile credentials and shared links are removed. A failed cleanup remains pending and is retried; we do not report completion until cleanup finishes.</P>
    <P>Minimal pseudonymous financial records, including transaction identifiers, credit/debit and refund/replay-protection records, may remain where needed for reconciliation, fraud prevention, disputes and applicable record-keeping duties. These restricted records are reviewed according to those purposes and are not an active personal profile. Company records belonging to other members and independently submitted support correspondence are handled separately. Contact privacy@bill4pe.com for a verified retention/access request. Backup copies follow the operator's documented backup lifecycle and are not restored into active use without applying deletion records.</P>
    <P>Deleting a Bill4Pe account does not automatically request an Apple purchase refund. Apple handles eligible refund requests under its policies. Keep copies of documents you need before deletion.</P>
    <H2>Your controls</H2>
    <UL>
      <li>View/update your profile, export expenses, delete records and delete your account in the app.</li>
      <li>Withdraw optional AI/location-lookup permission in Profile and disable camera, microphone or location access in system settings.</li>
      <li>Request access, correction, deletion or an explanation of necessary retention through Support. We may verify your identity before responding.</li>
    </UL>
    <H2>Security and intended audience</H2>
    <P>We use HTTPS, hashed passwords/PINs, authenticated access, organization permissions and restricted receipt storage. Bill4Pe is intended for adults, not a children's service. No system is perfectly secure; contact Support if you suspect unauthorized access. Material changes to this policy will be reflected here and consent requested again where needed.</P>
  </LegalLayout>;
}
