import React, { useEffect, useState } from 'react';
import { useAuth } from '@/lib/auth';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import {
  activatePrivacyConsentSession, getPrivacyConsent, getPrivacyConsentState,
  subscribePrivacyConsent, requestAiConsent, requestLocationLookupConsent,
  updatePrivacyConsent, respondToPrivacyConsent, closePrivacyConsentPrompt,
} from '@/lib/privacyConsent';

function useConsentState() {
  const [state, setState] = useState(getPrivacyConsentState);
  useEffect(() => subscribePrivacyConsent(setState), []);
  return state;
}
const AiDisclosure = () => <>
  <p>With your permission, BILL4PE sends the expense photos, payment screenshots, voice recordings or transcripts, and expense text you choose to process to <strong>Google Gemini</strong> through BILL4PE's server.</p>
  <p>These may contain names, UPI IDs, bank details, transaction references and amounts. Gemini extracts receipt or expense fields, transcribes voice notes, and suggests expense items. AI results can be inaccurate and do not confirm bank settlement.</p>
  <p>This is optional. You can type expenses manually and submit payment proof for manual review without AI. Change or withdraw permission in Profile → Privacy controls. Only share information you are authorized to provide.</p>
</>;
const LocationDisclosure = () => <>
  <p>When you choose <strong>Use current location</strong>, BILL4PE can attach your coordinates to the expense. For travel pickup names, your coordinates are also sent to <strong>OpenStreetMap Nominatim</strong> to look up a place name. That browser request also shares your IP address with the service.</p>
  <p>This is optional. Decline and type the route or address instead. Change or withdraw permission in Profile → Privacy controls.</p>
</>;

export function ConsentDialogs() {
  const { user } = useAuth();
  const state = useConsentState();
  useEffect(() => {
    activatePrivacyConsentSession();
    if (user?.id) getPrivacyConsent().catch(() => {});
  }, [user?.id]);
  const ai = state.prompt?.scope === 'ai_allowed';
  return <Dialog open={!!state.prompt} onOpenChange={(open) => { if (!open && !state.saving) closePrivacyConsentPrompt(); }}>
    <DialogContent className="max-w-md max-h-[90dvh] overflow-y-auto" onEscapeKeyDown={(event) => { if (state.saving) event.preventDefault(); }} onPointerDownOutside={(event) => event.preventDefault()}>
      <DialogHeader>
        <DialogTitle>{ai ? 'Allow Google Gemini processing?' : 'Allow location sharing?'}</DialogTitle>
        <DialogDescription>{state.prompt?.purpose || 'Choose how your information is processed.'}</DialogDescription>
      </DialogHeader>
      <div className="space-y-3 text-sm text-slate-600 leading-relaxed" data-testid="privacy-consent-disclosure">{ai ? <AiDisclosure /> : <LocationDisclosure />}</div>
      <a className="text-sm text-brand underline" href="/privacy">Read Privacy Policy</a>
      {state.error && <p role="alert" className="text-sm text-red-700">{state.error}</p>}
      <div className="flex flex-col gap-2 mt-2">
        <Button type="button" disabled={state.saving} onClick={() => respondToPrivacyConsent(true)} data-testid="privacy-consent-allow">{state.saving ? 'Saving choice…' : ai ? 'Allow AI sharing' : 'Allow location sharing'}</Button>
        <Button type="button" variant="outline" disabled={state.saving} onClick={() => respondToPrivacyConsent(false)} data-testid="privacy-consent-decline">{ai ? 'Decline — continue manually' : 'Decline — type location'}</Button>
        {state.error && <button type="button" disabled={state.saving} className="text-sm underline py-2" onClick={closePrivacyConsentPrompt}>Close without sending</button>}
      </div>
    </DialogContent>
  </Dialog>;
}

export function PrivacyControls() {
  const state = useConsentState();
  const [message, setMessage] = useState('');
  useEffect(() => { getPrivacyConsent().catch(() => {}); }, []);
  const change = async (scope, allowed) => {
    setMessage('');
    try {
      if (allowed) {
        const accepted = await (scope === 'ai_allowed' ? requestAiConsent : requestLocationLookupConsent)({ purpose: 'Update your account privacy choice.' });
        setMessage(accepted ? 'Permission saved.' : 'Permission is off. Manual entry remains available.');
      } else {
        await updatePrivacyConsent({ [scope]: false });
        setMessage('Permission withdrawn. This stops future sharing; previously submitted records follow the Privacy Policy retention terms.');
      }
    } catch (error) { setMessage(error.userMessage || error.message); }
  };
  const ready = state.status === 'ready';
  return <section className="flat-card p-5 space-y-4" aria-labelledby="privacy-controls-title" data-testid="privacy-controls">
    <h2 id="privacy-controls-title" className="font-display font-bold text-navy">Privacy controls</h2>
    <p className="text-sm text-slate-600">AI processing and location sharing are optional. You can use manual expense entry and manual receipt review without either permission.</p>
    {state.error && <p role="alert" className="text-sm text-red-700">{state.error}</p>}
    {!ready && <Button type="button" variant="outline" disabled={state.status === 'loading'} onClick={() => getPrivacyConsent({ force: true }).catch(() => {})}>{state.status === 'loading' ? 'Checking choices…' : 'Retry privacy choices'}</Button>}
    {ready && !state.data.ai_available && <p role="status" className="text-sm text-amber-800">AI processing is temporarily unavailable. Manual expense entry and manual receipt review remain available.</p>}
    <div className="space-y-2">
      <div className="text-sm font-semibold">Google Gemini processing: {ready ? state.data.ai_allowed ? 'Allowed' : 'Off' : 'Not confirmed'}</div>
      <Button type="button" variant="outline" disabled={!ready || state.saving || (!state.data?.ai_available && !state.data?.ai_allowed)} onClick={() => change('ai_allowed', !state.data?.ai_allowed)}>{state.data?.ai_allowed ? 'Withdraw AI permission' : 'Review AI sharing and choose'}</Button>
    </div>
    <div className="space-y-2">
      <div className="text-sm font-semibold">Location / OpenStreetMap lookup: {ready ? state.data.location_lookup_allowed ? 'Allowed' : 'Off' : 'Not confirmed'}</div>
      <Button type="button" variant="outline" disabled={!ready || state.saving} onClick={() => change('location_lookup_allowed', !state.data?.location_lookup_allowed)}>{state.data?.location_lookup_allowed ? 'Withdraw location permission' : 'Review location sharing and choose'}</Button>
    </div>
    {message && <p role="status" className="text-sm text-slate-600">{message}</p>}
    <a className="inline-block text-sm text-brand underline" href="/privacy">Privacy Policy</a>
  </section>;
}
export default ConsentDialogs;
