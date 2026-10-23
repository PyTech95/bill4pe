import { modernApiBase } from './apiContract';

test.each([
  [undefined, '/api/v2'],
  ['', '/api/v2'],
  ['   ', '/api/v2'],
  ['/', '/api/v2'],
  ['https://bill4pe.com', 'https://bill4pe.com/api/v2'],
  [' https://bill4pe.com/// ', 'https://bill4pe.com/api/v2'],
  ['https://bill4pe.com/api/', 'https://bill4pe.com/api/v2'],
  ['https://bill4pe.com/api/v2/', 'https://bill4pe.com/api/v2'],
  ['http://127.0.0.1:8000/api', 'http://127.0.0.1:8000/api/v2'],
  ['/api', '/api/v2'],
  ['/api/v2', '/api/v2'],
  ['https://bill4pe.com/gateway/api', 'https://bill4pe.com/gateway/api/v2'],
])('modern contract normalizes backend %p to %p', (configured, expected) => {
  expect(modernApiBase(configured)).toBe(expected);
});
