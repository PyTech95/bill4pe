jest.mock('axios', () => ({
  __esModule: true,
  default: { create: jest.fn(() => ({
    interceptors: { request: { use: jest.fn() }, response: { use: jest.fn() } },
  })) },
}));
jest.mock('./privacyConsent', () => ({
  configurePrivacyConsentClient: jest.fn(),
  ensurePrivacyConsentForRequest: jest.fn(async (config) => ({ ...config, checkedPrivacy: true })),
  invalidatePrivacyConsent: jest.fn(),
}));

test('modern API transport retains authentication and runs the consent guard', async () => {
  const previous = process.env.REACT_APP_BACKEND_URL;
  process.env.REACT_APP_BACKEND_URL = 'https://bill4pe.test/api/';
  localStorage.setItem('bill4pe_token', 'signed-session-for-test');
  try {
    let modules;
    jest.isolateModules(() => {
      modules = { api: require('./api'), axios: require('axios').default, privacy: require('./privacyConsent') };
    });
    const instance = modules.api.default;
    expect(modules.api.API).toBe('https://bill4pe.test/api/v2');
    expect(modules.axios.create).toHaveBeenCalledWith(expect.objectContaining({ baseURL: modules.api.API }));
    expect(modules.privacy.configurePrivacyConsentClient).toHaveBeenCalledWith(instance);
    const requestGuard = instance.interceptors.request.use.mock.calls[0][0];
    const request = { url: '/ai/receipt', headers: {} };
    const result = await requestGuard(request);
    expect(result.headers.Authorization).toBe('Bearer signed-session-for-test');
    
    expect(result.checkedPrivacy).toBe(true);
    expect(modules.privacy.ensurePrivacyConsentForRequest).toHaveBeenCalledWith(request);
  } finally {
    localStorage.removeItem('bill4pe_token');
    if (previous === undefined) delete process.env.REACT_APP_BACKEND_URL;
    else process.env.REACT_APP_BACKEND_URL = previous;
  }
});
