// New clients use the explicit modern contract. Existing installed clients keep
// their original /api endpoints until they are updated.
export function modernApiBase(value) {
  const base = String(value || '').trim().replace(/\/+$/, '').replace(/\/api(?:\/v2)?$/, '');
  return `${base}/api/v2`;
}
