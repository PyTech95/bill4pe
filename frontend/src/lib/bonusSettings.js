import { useEffect, useState } from 'react';
import api from '@/lib/api';

// The Super Admin sets the welcome and referral bonus. Every screen reads it
// from /auth/public-settings, so no screen should ever hard-code an amount.
// Until the value arrives (or if it can't be fetched) we show no amount at all
// rather than a guess, so the app never shows ₹50 when the admin set ₹20.

export function cleanBonus(value) {
  if (value === null || value === undefined || value === '') return null;
  const amount = Number(value);
  if (!Number.isFinite(amount) || amount < 0) return null;
  return Math.round(amount * 100) / 100;
}

export function formatBonus(value) {
  const amount = cleanBonus(value);
  if (amount === null) return '';
  return `₹${amount.toLocaleString('en-IN', { maximumFractionDigits: 2 })}`;
}

let cached = null;
let inflight = null;
const listeners = new Set();

function publish(next) {
  cached = next;
  listeners.forEach((fn) => fn(next));
}

export function loadBonusSettings(client = api) {
  if (!inflight) {
    inflight = client.get('/auth/public-settings')
      .then(({ data }) => {
        const next = {
          welcomeBonus: cleanBonus(data?.welcome_bonus),
          referralBonus: cleanBonus(data?.referral_bonus),
        };
        publish(next);
        return next;
      })
      .catch(() => cached || { welcomeBonus: null, referralBonus: null })
      .finally(() => { inflight = null; });
  }
  return inflight;
}

// Admin screen calls this after saving so open screens update without reload.
export function setBonusSettings(patch) {
  publish({ ...(cached || { welcomeBonus: null, referralBonus: null }), ...patch });
}

export function resetBonusSettingsForTests() {
  cached = null;
  inflight = null;
  listeners.clear();
}

export function useBonusSettings() {
  const [state, setState] = useState(cached || { welcomeBonus: null, referralBonus: null });
  useEffect(() => {
    listeners.add(setState);
    // Always refresh once per screen so an admin change shows up on next visit.
    loadBonusSettings();
    return () => listeners.delete(setState);
  }, []);
  return state;
}
