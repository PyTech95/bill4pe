import axios from 'axios';
import { modernApiBase } from './apiContract';
import { configurePrivacyConsentClient, ensurePrivacyConsentForRequest, invalidatePrivacyConsent } from './privacyConsent';

const BACKEND_URL = String(process.env.REACT_APP_BACKEND_URL || '').trim().replace(/\/+$/, '');
export const API = modernApiBase(BACKEND_URL);

if (!BACKEND_URL && typeof window !== 'undefined' && (window.location.protocol === 'capacitor:' || window.location.hostname === 'localhost')) {
  console.error('BILL4PE: REACT_APP_BACKEND_URL is missing. Set frontend/.env before building the mobile app.');
}

const api = axios.create({ baseURL: API });

configurePrivacyConsentClient(api);

api.interceptors.request.use(async (config) => {
  const token = localStorage.getItem('bill4pe_token');
  if (token) config.headers.Authorization = `Bearer ${token}`;
  return ensurePrivacyConsentForRequest(config);
});

api.interceptors.response.use(
  (r) => r,
  (err) => {
    if (err?.response?.status === 401) {
      localStorage.removeItem('bill4pe_token');
      localStorage.removeItem('bill4pe_user');
    }
    // Normalize FastAPI error detail into a plain, renderable string so components
    // that do `toast.error(err.response.data.detail)` never crash React with an
    // object/array child (422 validation errors return an array of objects).
    const d = err?.response?.data?.detail;
    if (d?.code === 'AI_CONSENT_REQUIRED') invalidatePrivacyConsent();
    if (d != null && typeof d !== 'string') {
      let msg;
      if (Array.isArray(d)) {
        msg = d.map((e) => (e && (e.msg || e.message)) || (typeof e === 'string' ? e : JSON.stringify(e))).join(', ');
      } else if (typeof d === 'object') {
        msg = d.msg || d.message || JSON.stringify(d);
      } else {
        msg = String(d);
      }
      err.response.data.detail = msg;
    }
    return Promise.reject(err);
  }
);

export default api;
