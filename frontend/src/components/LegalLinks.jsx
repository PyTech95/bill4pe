import React from 'react';
import { Link, useLocation } from 'react-router-dom';

export default function LegalLinks({ authOnly = false }) {
  const { pathname } = useLocation();
  if (authOnly && !/^\/(?:login(?:\/|$)|register$|wallet-pin$|accept-invite$)/.test(pathname)) return null;
  return <nav aria-label="Privacy and support" className={authOnly ? 'fixed bottom-0 inset-x-0 z-40 border-t bg-white/95 py-2 px-3 text-xs flex flex-wrap justify-center gap-x-5 gap-y-1' : 'flex flex-wrap justify-center gap-x-5 gap-y-2 text-sm text-slate-600 py-3'} data-testid="legal-links">
    <Link to="/privacy" className="underline">Privacy</Link>
    <Link to="/terms" className="underline">Terms</Link>
    <Link to="/contact" className="underline">Support</Link>
  </nav>;
}

