import React, { useEffect, useState } from 'react';
import { Sparkles, AlertTriangle, Loader2 } from 'lucide-react';
import {
  getPrivacyConsent, getPrivacyConsentState, subscribePrivacyConsent,
} from '@/lib/privacyConsent';

/**
 * In-app AI status. "Connected" means a receipt upload from this account will
 * actually be checked by Gemini: the server reports AI processing as available
 * for this API contract (key + production processing approval) AND the account
 * has a current, explicit AI permission. A configured key alone is not enough,
 * otherwise the badge reads "Connected" while every receipt goes to manual review.
 */
export function aiStatusFromConsent(state) {
  if (!state || state.status === 'idle' || state.status === 'loading') return 'checking';
  if (state.status !== 'ready' || !state.data) return 'unknown';
  if (!state.data.ai_available) return 'unavailable';
  if (!state.data.ai_allowed) return 'off';
  return 'connected';
}

const LABELS = {
  connected: { text: 'Connected', hint: 'Receipts are checked automatically' },
  off: { text: 'Off', hint: 'Turn on in Privacy controls below. Receipts go to manual review until then.' },
  unavailable: { text: 'Unavailable', hint: 'AI checks are offline on the server. Receipts go to manual review.' },
  unknown: { text: 'Not confirmed', hint: 'Could not check AI status. Receipts go to manual review.' },
};

export default function AIStatusBadge() {
  const [state, setState] = useState(getPrivacyConsentState);

  useEffect(() => {
    const unsubscribe = subscribePrivacyConsent(setState);
    getPrivacyConsent().catch(() => {});
    return unsubscribe;
  }, []);

  const status = aiStatusFromConsent(state);
  const ok = status === 'connected';
  const label = LABELS[status];

  return (
    <div className="flat-card p-4 flex items-center gap-3" data-testid="ai-status-card">
      <div
        className={`w-10 h-10 rounded-xl grid place-items-center shrink-0 text-white ${
          ok ? 'bg-emerald-500' : 'bg-slate-300'
        }`}
      >
        <Sparkles className="w-5 h-5" />
      </div>
      <div className="flex-1 min-w-0">
        <div className="font-display font-bold text-navy text-sm">Gemini AI</div>
        <div className="text-xs text-slate-500" data-testid="ai-status-hint">
          {label ? label.hint : 'Receipt scan · Voice expense · Item detection'}
        </div>
      </div>

      {status === 'checking' ? (
        <span
          className="flex items-center gap-1.5 text-xs font-semibold text-slate-400"
          data-testid="ai-status-badge"
          data-status="checking"
        >
          <Loader2 className="w-3.5 h-3.5 animate-spin" /> Checking
        </span>
      ) : ok ? (
        <span
          className="flex items-center gap-1.5 text-xs font-bold text-emerald-600 bg-emerald-50 px-2.5 py-1 rounded-full"
          data-testid="ai-status-badge"
          data-status="connected"
        >
          <span className="relative flex h-2 w-2">
            <span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-emerald-400 opacity-75" />
            <span className="relative inline-flex rounded-full h-2 w-2 bg-emerald-500" />
          </span>
          {label.text}
        </span>
      ) : (
        <span
          className="flex items-center gap-1.5 text-xs font-bold text-amber-600 bg-amber-50 px-2.5 py-1 rounded-full shrink-0"
          data-testid="ai-status-badge"
          data-status={status}
        >
          <AlertTriangle className="w-3.5 h-3.5" /> {label.text}
        </span>
      )}
    </div>
  );
}
