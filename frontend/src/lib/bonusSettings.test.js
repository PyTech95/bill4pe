import {
  cleanBonus, formatBonus, loadBonusSettings, setBonusSettings, resetBonusSettingsForTests,
} from './bonusSettings';

jest.mock('@/lib/api', () => ({ __esModule: true, default: { get: jest.fn() } }));

beforeEach(() => resetBonusSettingsForTests());

test.each([
  [20, '₹20'], [40, '₹40'], [0, '₹0'], [12.5, '₹12.5'], [100000, '₹1,00,000'], ['20', '₹20'],
])('formats the admin amount %p as %p', (value, text) => {
  expect(formatBonus(value)).toBe(text);
});

test.each([undefined, null, '', 'abc', -5, NaN, Infinity])('never invents an amount for %p', (value) => {
  expect(cleanBonus(value)).toBeNull();
  expect(formatBonus(value)).toBe('');
});

test('reads both bonuses from the public settings endpoint', async () => {
  const client = { get: jest.fn().mockResolvedValue({ data: { welcome_bonus: 20, referral_bonus: 30 } }) };
  await expect(loadBonusSettings(client)).resolves.toEqual({ welcomeBonus: 20, referralBonus: 30 });
  expect(client.get).toHaveBeenCalledWith('/auth/public-settings');
});

test('a failed request shows no amount instead of a hard-coded 50', async () => {
  const client = { get: jest.fn().mockRejectedValue(new Error('offline')) };
  await expect(loadBonusSettings(client)).resolves.toEqual({ welcomeBonus: null, referralBonus: null });
});

test('an admin save replaces the cached value and a failed refresh keeps it', async () => {
  setBonusSettings({ welcomeBonus: 40 });
  const client = { get: jest.fn().mockRejectedValue(new Error('offline')) };
  await expect(loadBonusSettings(client)).resolves.toEqual({ welcomeBonus: 40, referralBonus: null });
});
