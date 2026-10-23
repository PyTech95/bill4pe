import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import ReceiptScan from '../../components/ReceiptScan';
import VoiceExpense from '../../components/VoiceExpense';
import Editor from './Editor';
import PayNow from './PayNow';
import SubCategory from './SubCategory';
import TravelSubCategory from './TravelSubCategory';
import HotelSubCategory from './HotelSubCategory';
import { getCurrentGeo } from '../../lib/native';
import api from '../../lib/api';
import { requestAiConsent, isAiConsentAllowed } from '../../lib/privacyConsent';

const mockNavigate = jest.fn();
const mockRefreshUser = jest.fn();
const mockUser = { id: 'personal-account', user_type: 'individual', wallet_balance: 100, wallet_pin_set: true };
jest.mock('react-router-dom', () => ({ useNavigate: () => mockNavigate, useParams: () => ({ cat: 'food' }) }), { virtual: true });
jest.mock('@/lib/auth', () => ({ useAuth: () => ({ user: mockUser, refreshUser: mockRefreshUser }) }));
jest.mock('@/lib/api', () => ({ __esModule: true, default: { get: jest.fn(), post: jest.fn() } }));
jest.mock('@/lib/privacyConsent', () => ({
  requestAiConsent: jest.fn(), isAiConsentAllowed: jest.fn(),
  isLocationLookupAllowed: () => false,
  subscribePrivacyConsent: () => () => {},
}));
jest.mock('@/lib/native', () => ({ isNative: () => false, nativePlatform: () => 'ios', getCurrentGeo: jest.fn() }));
jest.mock('@/lib/razorpay', () => ({ openRazorpay: jest.fn() }));
jest.mock('sonner', () => ({ toast: { error: jest.fn(), success: jest.fn(), info: jest.fn(), warning: jest.fn() } }));
jest.mock('framer-motion', () => {
  const React = require('react');
  const plain = (tag) => ({ children, initial, animate, exit, variants, whileHover, transition, ...props }) => React.createElement(tag, props, children);
  return { motion: { div: plain('div'), button: plain('button') }, AnimatePresence: ({ children }) => children };
});

let host, root;
const render = async (node) => { await act(async () => { root.render(node); }); };
const change = async (element, value) => {
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
  await act(async () => { setter.call(element, value); element.dispatchEvent(new Event('input', { bubbles: true })); element.dispatchEvent(new Event('change', { bubbles: true })); });
};
beforeEach(() => {
  global.IS_REACT_ACT_ENVIRONMENT = true;
  localStorage.clear(); sessionStorage.clear(); jest.clearAllMocks();
  isAiConsentAllowed.mockReturnValue(false);
  requestAiConsent.mockResolvedValue(false);
  Object.defineProperty(navigator, 'mediaDevices', { configurable: true, value: { getUserMedia: jest.fn() } });
  api.get.mockResolvedValue({ data: {} });
  host = document.createElement('div'); document.body.appendChild(host); root = createRoot(host);
});
afterEach(async () => { await act(async () => { root.unmount(); }); host.remove(); });

test('declining receipt AI sends no image and leaves manual workflows accessible', async () => {
  await render(<ReceiptScan />);
  const file = new File(['sensitive screenshot'], 'receipt.png', { type: 'image/png' });
  const input = host.querySelector('input[type=file]');
  Object.defineProperty(input, 'files', { configurable: true, value: [file] });
  await act(async () => { input.dispatchEvent(new Event('change', { bubbles: true })); });
  expect(requestAiConsent).toHaveBeenCalled();
  expect(api.post).not.toHaveBeenCalled();
  expect(host.textContent).toContain('Scan printed bill');
});

test('manual Editor typing makes zero AI requests and still proceeds with the entered expense', async () => {
  sessionStorage.setItem('bill4pe_draft', JSON.stringify({ category: 'food', sub_category: 'Lunch', items: [{ name: 'Lunch', quantity: 1, unit_price: 50 }] }));
  await render(<Editor />);
  await change(host.querySelector('[data-testid="item-name-input-0"]'), 'Lunch at client office');
  expect(api.post).not.toHaveBeenCalled();
  expect(requestAiConsent).not.toHaveBeenCalled();
  await act(async () => { host.querySelector('[data-testid="proceed-to-pay-btn"]').click(); });
  expect(mockNavigate).toHaveBeenCalledWith('/app/pay');
  expect(JSON.parse(sessionStorage.getItem('bill4pe_draft')).items[0].name).toBe('Lunch at client office');
});

test('declined payment-receipt AI uploads with use_ai=false and shows manual review instead of forcing a rescan', async () => {
  const initial = { transaction_id: 'pending-txn', state: 'awaiting_merchant_payment', merchant_amount: 50, platform_fee: 1, merchant_verification_status: 'pending' };
  const reviewed = { ...initial, state: 'proof_submitted', merchant_verification_status: 'review_required', processing_method: 'manual_review', verification: { verification_status: 'review_required', failure_reasons: ['A human reviewer will check this receipt.'] } };
  localStorage.setItem('bill4pe_manual_txn', initial.transaction_id);
  api.get.mockResolvedValue({ data: initial });
  api.post.mockResolvedValue({ data: reviewed });
  await render(<PayNow />);
  const input = host.querySelector('[data-testid="receipt-upload-input"]');
  expect(input).not.toBeNull();
  const file = new File(['private proof'], 'payment.png', { type: 'image/png' });
  Object.defineProperty(input, 'files', { configurable: true, value: [file] });
  await act(async () => { input.dispatchEvent(new Event('change', { bubbles: true })); });
  expect(api.post).toHaveBeenCalledTimes(1);
  const [path, body] = api.post.mock.calls[0];
  expect(path).toBe('/manual-pay/pending-txn/proof');
  expect(body.get('use_ai')).toBe('false');
  expect(body.get('screenshot').name).toBe('payment.png');
  expect(host.querySelector('[data-testid="manual-review-pending"]')).not.toBeNull();
  expect(host.querySelector('[data-testid="reupload-box"]')).toBeNull();
  expect(host.textContent).toContain('Check review status');
});


test('opening food, travel and hotel screens never captures or reverse-geocodes location automatically', async () => {
  getCurrentGeo.mockResolvedValue(null);
  await render(<><SubCategory /><TravelSubCategory /><HotelSubCategory /></>);
  expect(getCurrentGeo).not.toHaveBeenCalled();
  expect(host.textContent).toContain('Use current location');
});


test('declining voice AI does not start the microphone', async () => {
  await render(<VoiceExpense />);
  await act(async () => { host.querySelector('[data-testid="voice-expense-btn"]').click(); });
  expect(requestAiConsent).toHaveBeenCalled();
  expect(navigator.mediaDevices.getUserMedia).not.toHaveBeenCalled();
  expect(api.post).not.toHaveBeenCalled();
});
