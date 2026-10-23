import {
  PRIVACY_CONSENT_VERSION, configurePrivacyConsentClient, activatePrivacyConsentSession,
  getPrivacyConsent, getPrivacyConsentState, requestAiConsent, requestLocationLookupConsent,
  respondToPrivacyConsent, isAiConsentAllowed, isLocationLookupAllowed,
  ensurePrivacyConsentForRequest, updatePrivacyConsent,
} from './privacyConsent';

const choices = (patch = {}) => ({ version: PRIVACY_CONSENT_VERSION, ai_allowed: false, location_lookup_allowed: false, ai_available: true, updated_at: null, ...patch });
const deferred = () => { let resolve, reject; const promise = new Promise((yes, no) => { resolve = yes; reject = no; }); return { promise, resolve, reject }; };
const tick = async () => { for (let i = 0; i < 6; i += 1) await Promise.resolve(); };
let client;
let userNumber = 0;
const signIn = (id) => { localStorage.setItem('bill4pe_token', `session-${id}`); localStorage.setItem('bill4pe_user', JSON.stringify({ id })); activatePrivacyConsentSession(); };
beforeEach(() => {
  signIn(`test-${++userNumber}`);
  client = { get: jest.fn().mockResolvedValue({ data: choices() }), put: jest.fn().mockImplementation(async (_url, body) => ({ data: choices(body) })) };
  configurePrivacyConsentClient(client);
});

test('unknown/declined permission blocks AI dispatch without opening a dialog', async () => {
  expect(isAiConsentAllowed()).toBe(false);
  expect(client.get).not.toHaveBeenCalled();
  await expect(ensurePrivacyConsentForRequest({ url: '/ai/detect-items' })).rejects.toThrow('AI sharing is off');
  expect(getPrivacyConsentState().prompt).toBeNull();
});

test('explicit Allow is not usable until the server confirms the versioned choice', async () => {
  const saved = deferred();
  client.put.mockReturnValue(saved.promise);
  const answer = requestAiConsent({ purpose: 'Scan selected receipt' });
  await tick();
  expect(getPrivacyConsentState().prompt.scope).toBe('ai_allowed');
  const responding = respondToPrivacyConsent(true);
  await tick();
  expect(isAiConsentAllowed()).toBe(false);
  expect(client.put).toHaveBeenCalledWith('/privacy/consent', { version: PRIVACY_CONSENT_VERSION, ai_allowed: true, location_lookup_allowed: false });
  saved.resolve({ data: choices({ ai_allowed: true }) });
  await responding;
  await expect(answer).resolves.toBe(true);
  await expect(ensurePrivacyConsentForRequest({ url: '/voice/expense' })).resolves.toMatchObject({ url: '/voice/expense' });
});

test('explicit Decline persists and a receipt upload is forced to manual review', async () => {
  const answer = requestAiConsent();
  await tick();
  await respondToPrivacyConsent(false);
  await expect(answer).resolves.toBe(false);
  const data = new FormData(); data.append('use_ai', 'true');
  await ensurePrivacyConsentForRequest({ url: '/manual-pay/txn-1/proof', data });
  expect(data.get('use_ai')).toBe('false');
  expect(isAiConsentAllowed()).toBe(false);
});

test('an explicit per-receipt manual choice wins over an existing AI permission', async () => {
  client.get.mockResolvedValue({ data: choices({ ai_allowed: true }) });
  const data = new FormData(); data.append('use_ai', 'false');
  await ensurePrivacyConsentForRequest({ url: '/manual-pay/txn-2/proof', data });
  expect(data.get('use_ai')).toBe('false');
});

test('consent service failure blocks both AI and proof uploads instead of presuming consent', async () => {
  client.get.mockRejectedValue(new Error('503'));
  await expect(requestAiConsent()).rejects.toThrow('could not be confirmed');
  await expect(ensurePrivacyConsentForRequest({ url: '/manual-pay/t/proof', data: new FormData() })).rejects.toThrow('could not be confirmed');
  expect(isAiConsentAllowed()).toBe(false);
  expect(getPrivacyConsentState().prompt).toBeNull();
});

test('a stale or malformed disclosure response fails closed', async () => {
  client.get.mockResolvedValue({ data: choices({ version: 'old-version', ai_allowed: true }) });
  await expect(getPrivacyConsent()).rejects.toThrow('could not be confirmed');
  expect(isAiConsentAllowed()).toBe(false);
});

test('account switching clears permission and rejects a pending decision', async () => {
  const pending = requestAiConsent();
  const rejected = expect(pending).rejects.toThrow('account changed');
  await tick();
  signIn('another-person');
  await rejected;
  expect(getPrivacyConsentState().prompt).toBeNull();
  await expect(ensurePrivacyConsentForRequest({ url: '/ai/scan-receipt' })).rejects.toThrow('AI sharing is off');
});

test('a late response from the old account cannot populate the new account cache', async () => {
  const old = deferred();
  client.get.mockReturnValueOnce(old.promise);
  const oldRead = getPrivacyConsent();
  const oldRejected = expect(oldRead).rejects.toThrow('could not be confirmed');
  signIn('new-person');
  await getPrivacyConsent();
  old.resolve({ data: choices({ ai_allowed: true }) });
  await oldRejected;
  expect(isAiConsentAllowed()).toBe(false);
  expect(getPrivacyConsentState().data.ai_allowed).toBe(false);
});

test('failed withdrawal still blocks future AI locally, including after a refresh', async () => {
  client.get.mockResolvedValue({ data: choices({ ai_allowed: true }) });
  await getPrivacyConsent();
  expect(isAiConsentAllowed()).toBe(true);
  client.put.mockRejectedValue(new Error('offline'));
  await expect(updatePrivacyConsent({ ai_allowed: false })).rejects.toThrow('could not be confirmed');
  expect(isAiConsentAllowed()).toBe(false);
  await getPrivacyConsent({ force: true });
  await expect(ensurePrivacyConsentForRequest({ url: '/voice/expense-text' })).rejects.toThrow('AI sharing is off');
  const data = new FormData();
  await ensurePrivacyConsentForRequest({ url: '/manual-pay/t/proof', data });
  expect(data.get('use_ai')).toBe('false');
});

test('location permission is independent and never silently enables AI', async () => {
  const answer = requestLocationLookupConsent({ purpose: 'Use current location' });
  await tick();
  expect(getPrivacyConsentState().prompt.scope).toBe('location_lookup_allowed');
  await respondToPrivacyConsent(true);
  await expect(answer).resolves.toBe(true);
  expect(isLocationLookupAllowed()).toBe(true);
  expect(isAiConsentAllowed()).toBe(false);
  expect(client.put).toHaveBeenCalledWith('/privacy/consent', expect.objectContaining({ ai_allowed: false, location_lookup_allowed: true }));
});

test('duplicate user actions share a single fetch and decision', async () => {
  const a = requestAiConsent();
  const b = requestAiConsent();
  await tick();
  expect(client.get).toHaveBeenCalledTimes(1);
  await respondToPrivacyConsent(false);
  await expect(a).resolves.toBe(false);
  await expect(b).resolves.toBe(false);
});

test('unavailable or unapproved AI processor cannot be enabled and proofs remain manual', async () => {
  client.get.mockResolvedValue({ data: choices({ ai_allowed: true, ai_available: false }) });
  await expect(requestAiConsent()).resolves.toBe(false);
  expect(getPrivacyConsentState().prompt).toBeNull();
  expect(isAiConsentAllowed()).toBe(false);
  await expect(ensurePrivacyConsentForRequest({ url: '/ai/suggest-items' })).rejects.toThrow('temporarily unavailable');
  const data = new FormData(); data.append('use_ai', 'true');
  await ensurePrivacyConsentForRequest({ url: '/manual-pay/t/proof', data });
  expect(data.get('use_ai')).toBe('false');
  await expect(updatePrivacyConsent({ ai_allowed: false })).resolves.toMatchObject({ ai_allowed: false });
});
