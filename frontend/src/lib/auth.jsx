import React, { createContext, useContext, useEffect, useState, useCallback } from 'react';
import api from './api';

const AuthCtx = createContext(null);

export function AuthProvider({ children }) {
  const [user, setUser] = useState(() => {
    try { return JSON.parse(localStorage.getItem('bill4pe_user') || 'null'); } catch { return null; }
  });
  const [loading, setLoading] = useState(false);

  const persist = useCallback((token, u) => {
    localStorage.setItem('bill4pe_token', token);
    localStorage.setItem('bill4pe_user', JSON.stringify(u));
    setUser(u);
  }, []);

  const login = useCallback(async (email, password) => {
    setLoading(true);
    try {
      const { data } = await api.post('/auth/login', { email, password });
      persist(data.token, data.user);
      return data.user;
    } finally { setLoading(false); }
  }, [persist]);

  const register = useCallback(async (email, password, name, referrerCode = null, extra = {}) => {
    setLoading(true);
    try {
      const { data } = await api.post('/auth/register', {
        email, password, name, referrer_code: referrerCode, ...extra,
      });
      persist(data.token, data.user);
      return data.user;
    } finally { setLoading(false); }
  }, [persist]);

  const logout = useCallback(() => {
    localStorage.removeItem('bill4pe_token');
    localStorage.removeItem('bill4pe_user');
    setUser(null);
  }, []);

  const refreshUser = useCallback(async () => {
    if (!localStorage.getItem('bill4pe_token')) return;
    try {
      const { data } = await api.get('/auth/me');
      localStorage.setItem('bill4pe_user', JSON.stringify(data));
      setUser(data);
    } catch (error) {
      if (error?.response?.status === 401) logout();
    }
  }, [logout]);

  useEffect(() => { refreshUser(); }, [refreshUser]);

  return (
    <AuthCtx.Provider value={{ user, loading, login, register, logout, refreshUser }}>
      {children}
    </AuthCtx.Provider>
  );
}

export const useAuth = () => useContext(AuthCtx);
