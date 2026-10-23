// Consent is loaded from the signed-in account, never inferred from device permissions.
// This module has no API import: api.js injects its client to avoid an import cycle.
export const PRIVACY_CONSENT_VERSION = '2026-10-23';
let client;
let accountKey = '';
let state = { status: 'idle', data: null, error: '', prompt: null, saving: false };
let readPromise;
let decision;
let localRevocations = new Set();
const listeners = new Set();

export function configurePrivacyConsentClient(api) { client = api; }
const emit = (patch) => {
  state = { ...state, ...patch };
  listeners.forEach((listener) => listener(state));
};
const identity = () => {
  try {
    const token = localStorage.getItem('bill4pe_token');
    const user = JSON.parse(localStorage.getItem('bill4pe_user') || 'null');
    return token && user?.id ? `${user.id}:${token}` : '';
  } catch { return ''; }
};
export function activatePrivacyConsentSession() {
  const next = identity();
  if (next !== accountKey) {
    accountKey = next;
    localRevocations = new Set();
    readPromise = undefined;
    const pending = decision;
    decision = undefined;
    emit({ status: 'idle', data: null, error: '', prompt: null, saving: false });
    pending?.reject(new Error('Your account changed. Please try again.'));
  }
  return accountKey;
}
export function getPrivacyConsentState() { activatePrivacyConsentSession(); return state; }
export function subscribePrivacyConsent(listener) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}
const unavailable = (cause) => {
  const error = new Error('Privacy choices could not be confirmed. Nothing has been sent to AI. Check your connection and try again; manual expense entry remains available.');
  error.cause = cause;
  error.userMessage = error.message;
  return error;
};
const effective = (data) => ({ ...data, ...Object.fromEntries([...localRevocations].map((scope) => [scope, false])) });
const valid = (data) => data?.version === PRIVACY_CONSENT_VERSION
  && typeof data.ai_allowed === 'boolean' && typeof data.location_lookup_allowed === 'boolean' && typeof data.ai_available === 'boolean';
function checkSession(key) {
  if (!key || key !== activatePrivacyConsentSession()) throw new Error('Please sign in again before changing privacy choices.');
}
export function invalidatePrivacyConsent() {
  activatePrivacyConsentSession();
  readPromise = undefined;
  emit({ status: 'idle', data: null });
}
export async function getPrivacyConsent({ force = false } = {}) {
  const key = activatePrivacyConsentSession();
  if (!key || !client) throw unavailable();
  if (!force && state.status === 'ready' && valid(state.data)) return state.data;
  if (readPromise) return readPromise;
  emit({ status: 'loading', error: '' });
  let pending;
  pending = (async () => {
    try {
      const { data } = await client.get('/privacy/consent');
      checkSession(key);
      if (!valid(data)) throw new Error('Privacy disclosure version is unavailable.');
      const choices = effective(data);
      emit({ status: 'ready', data: choices, error: '' });
      return choices;
    } catch (cause) {
      const error = unavailable(cause);
      if (key === activatePrivacyConsentSession()) emit({ status: 'error', data: null, error: error.message });
      throw error;
    } finally { if (readPromise === pending) readPromise = undefined; }
  })();
  readPromise = pending;
  return pending;
}
export const isAiConsentAllowed = () => {
  activatePrivacyConsentSession();
  return state.status === 'ready' && valid(state.data) && state.data.ai_allowed && state.data.ai_available;
};
export const isLocationLookupAllowed = () => {
  activatePrivacyConsentSession();
  return state.status === 'ready' && valid(state.data) && state.data.location_lookup_allowed;
};
export async function updatePrivacyConsent(patch) {
  activatePrivacyConsentSession();
  Object.entries(patch).forEach(([scope, value]) => { if (value === false) localRevocations.add(scope); });
  // A withdrawal attempt remains blocked locally even when the network save fails.
  if (state.data) emit({ data: effective(state.data) });
  const key = activatePrivacyConsentSession();
  const current = await getPrivacyConsent();
  checkSession(key);
  // Revoke locally before the server request. A failed save must never allow a new upload.
  emit({ status: 'loading', data: null, saving: true, error: '' });
  try {
    const { data } = await client.put('/privacy/consent', {
      version: PRIVACY_CONSENT_VERSION,
      ai_allowed: patch.ai_allowed ?? current.ai_allowed,
      location_lookup_allowed: patch.location_lookup_allowed ?? current.location_lookup_allowed,
    });
    checkSession(key);
    if (!valid(data)) throw new Error('Privacy choices were not confirmed by the server.');
    if (Object.entries(patch).some(([field, value]) => data[field] !== value)) throw new Error('The server did not save your privacy choice.');
    Object.keys(patch).forEach((scope) => localRevocations.delete(scope));
    emit({ status: 'ready', data: effective(data), saving: false, error: '' });
    return data;
  } catch (cause) {
    const error = unavailable(cause);
    if (key === activatePrivacyConsentSession()) emit({ status: 'error', data: null, saving: false, error: error.message });
    throw error;
  }
}
async function requestScope(scope, { purpose = '' } = {}) {
  const key = activatePrivacyConsentSession();
  // Each explicit action rechecks account choices, including withdrawal on another device.
  const current = await getPrivacyConsent({ force: true });
  checkSession(key);
  if (scope === 'ai_allowed' && !current.ai_available) return false;
  if (current[scope]) return true;
  if (decision) {
    if (state.prompt?.scope === scope) return decision.promise;
    await decision.promise;
    return requestScope(scope, { purpose });
  }
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  decision = { promise, resolve, reject, key };
  emit({ prompt: { scope, purpose }, error: '' });
  return promise;
}
export const requestAiConsent = (options) => requestScope('ai_allowed', options);
export const requestLocationLookupConsent = (options) => requestScope('location_lookup_allowed', options);
export async function respondToPrivacyConsent(allowed) {
  const pending = decision;
  const scope = state.prompt?.scope;
  if (!pending || !scope || state.saving) return;
  try {
    await updatePrivacyConsent({ [scope]: !!allowed });
    if (decision !== pending) return;
    decision = undefined;
    emit({ prompt: null });
    pending.resolve(!!allowed);
  } catch (error) {
    // Leave the accessible dialog open with Retry/Close; never presume the save worked.
    if (decision === pending) emit({ error: error.message, saving: false });
  }
}
export function closePrivacyConsentPrompt() {
  const pending = decision;
  decision = undefined;
  emit({ prompt: null, saving: false });
  pending?.reject(unavailable());
}

// Defense in depth: an overlooked caller cannot upload AI content without a
// server-confirmed choice. This interceptor never opens a dialog on keystrokes.
export async function ensurePrivacyConsentForRequest(config) {
  const path = String(config.url || '').split('?')[0];
  const ai = /\/(?:ai|voice)\//.test(path);
  const proof = /\/manual-pay\/[^/]+\/proof$/.test(path);
  if (!ai && !proof) return config;
  const key = activatePrivacyConsentSession();
  const data = await getPrivacyConsent();
  checkSession(key);
  if (ai && !data.ai_available) {
    const error = new Error('AI processing is temporarily unavailable. Use manual expense entry or receipt review.');
    error.userMessage = error.message;
    error.response = { status: 503, data: { detail: error.message } };
    throw error;
  }
  if (ai && !data.ai_allowed) {
    const error = new Error('AI sharing is off. Enable Google Gemini processing in Profile > Privacy controls, or enter the expense manually.');
    error.userMessage = error.message;
    error.response = { status: 403, data: { detail: error.message } };
    throw error;
  }
  if (proof && typeof FormData !== 'undefined' && config.data instanceof FormData) {
    // An explicit manual choice wins even if another device later enables AI.
    if (!data.ai_available || !data.ai_allowed || config.data.get('use_ai') === 'false') config.data.set('use_ai', 'false');
    else config.data.set('use_ai', 'true');
  }
  return config;
}
