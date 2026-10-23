# Public Apple verification roots

Downloaded from Apple's PKI page on 2026-10-22. These are public trust certificates, not signing credentials.

Source: https://www.apple.com/certificateauthority/

| File | Official download | SHA-256 |
| --- | --- | --- |
| AppleRootCA-G3.cer | https://www.apple.com/certificateauthority/AppleRootCA-G3.cer | 63343abfb89a6a03ebb57e9b3f5fa7be7c4f5c756f3017b3a8c488c3653e9179 |
| AppleRootCA-G2.cer | https://www.apple.com/certificateauthority/AppleRootCA-G2.cer | c2b9b042dd57830e7d117dac55ac8ae19407d38e41d88f3215bc3a890444a050 |

Both certificates expire April 30, 2039. Set APPLE_IAP_ROOT_CERT_FILES to their absolute deployed paths. The official Apple library verifies signed transactions and notifications with these roots and online certificate checks. Keep outbound access to Apple's certificate-status services available. If Apple changes its signing hierarchy, review the current PKI page before updating trusted roots.
