import React, { useCallback, useEffect, useRef, useState } from 'react';
import api from '@/lib/api';

export function needsManualReceiptReview(row) {
  return Boolean(row?.id && (row.proof_db_id || row.proof_file)
    && ['proof_submitted', 'partial_reference'].includes(row.proof_status)
    && !['verified', 'admin_reviewed', 'rejected'].includes(row.merchant_verification_status)
    && !['paid', 'pending'].includes(row.fee_status)
    && !row.bill_id
    && !['generated', 'generating'].includes(row.bill_status)
    && !['fee_pending', 'fee_paid', 'generating', 'generated', 'cancelled', 'completed'].includes(row.state));
}

const money = (paise) => paise != null && paise !== '' && Number.isFinite(Number(paise))
  ? `₹${(Number(paise) / 100).toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
  : 'Amount unavailable';
const submittedAt = (value) => {
  const date = new Date(value);
  return value && Number.isFinite(date.getTime()) ? date.toLocaleString() : 'Date unavailable';
};
const buttonClass = 'rounded-xl border border-slate-200 px-3 py-2 text-sm font-semibold disabled:opacity-50 disabled:cursor-not-allowed';
const proofIdentity = (row) => ({
  expected_proof_db_id: row.proof_db_id || null,
  expected_proof_file: row.proof_file || null,
});
const sameProof = (row, snapshot) => snapshot
  && snapshot.expected_proof_db_id === (row.proof_db_id || null)
  && snapshot.expected_proof_file === (row.proof_file || null);

export default function ManualReceiptReview({ authorized = false, collapsible = false }) {
  const [open, setOpen] = useState(!collapsible);
  const [rows, setRows] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [preview, setPreview] = useState(null);
  const [checked, setChecked] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const listRequest = useRef(null);
  const proofRequest = useRef(null);
  const previewUrl = useRef(null);
  const mounted = useRef(false);
  const reviewInFlight = useRef(false);

  const clearPreview = useCallback(() => {
    proofRequest.current?.abort();
    proofRequest.current = null;
    if (previewUrl.current) URL.revokeObjectURL(previewUrl.current);
    previewUrl.current = null;
    setPreview(null);
    setChecked(false);
  }, []);

  const loadQueue = useCallback(async () => {
    listRequest.current?.abort();
    const request = new AbortController();
    listRequest.current = request;
    clearPreview();
    setLoading(true);
    setError('');
    try {
      const { data } = await api.get('/manual-pay/admin/transactions', { signal: request.signal });
      if (!Array.isArray(data?.transactions)) throw new Error('Invalid receipt queue');
      if (!request.signal.aborted) setRows(data.transactions.filter(needsManualReceiptReview));
    } catch (err) {
      if (!request.signal.aborted) {
        setRows([]);
        setError(err?.response?.status === 403
          ? 'Receipt review is unavailable for this account.'
          : 'Unable to load receipts. Try refreshing the queue.');
      }
    } finally {
      if (!request.signal.aborted) setLoading(false);
    }
  }, [clearPreview]);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      listRequest.current?.abort();
      proofRequest.current?.abort();
      if (previewUrl.current) URL.revokeObjectURL(previewUrl.current);
    };
  }, []);

  useEffect(() => {
    if (authorized && open) loadQueue();
    else {
      listRequest.current?.abort();
      clearPreview();
    }
    return () => listRequest.current?.abort();
  }, [authorized, open, loadQueue, clearPreview]);

  const viewReceipt = async (row) => {
    clearPreview();
    const snapshot = proofIdentity(row);
    const request = new AbortController();
    proofRequest.current = request;
    setPreview({ id: row.id, snapshot, loading: true });
    setError('');
    try {
      const { data } = await api.get(`/manual-pay/${encodeURIComponent(row.id)}/proof-file`, {
        responseType: 'blob', signal: request.signal,
      });
      if (request.signal.aborted) return;
      if (!(data instanceof Blob) || !['image/jpeg', 'image/jpg', 'image/png', 'image/webp'].includes(data.type.split(';')[0].toLowerCase())) {
        throw new Error('Receipt cannot be displayed');
      }
      const url = URL.createObjectURL(data);
      previewUrl.current = url;
      setPreview({ id: row.id, snapshot, url, loading: false, viewed: false });
    } catch (err) {
      if (!request.signal.aborted) {
        setPreview({ id: row.id, snapshot, loading: false, error: true });
        setError('Unable to open this receipt. Refresh and try again before reviewing it.');
      }
    }
  };

  const reviewReceipt = async (row, action) => {
    if (reviewInFlight.current || submitting || loading || preview?.id !== row.id || !preview.viewed
      || !needsManualReceiptReview(row) || (action === 'reviewed' && !checked)) return;
    if (!sameProof(row, preview.snapshot)) {
      setError('This receipt changed. Refresh and open it again before reviewing.');
      clearPreview();
      return;
    }
    reviewInFlight.current = true;
    setSubmitting(true);
    setError('');
    setMessage('');
    try {
      await api.post(`/manual-pay/admin/${encodeURIComponent(row.id)}/review`, { action, ...preview.snapshot });
      if (!mounted.current) return;
      setRows((current) => current.filter((entry) => entry.id !== row.id));
      clearPreview();
      setMessage(action === 'reviewed'
        ? 'Receipt marked as checked. The user can continue their bill request.'
        : 'Receipt rejected. The user can upload a replacement for review.');
    } catch (err) {
      if (mounted.current) {
        setError(err?.response?.status === 409
          ? 'This transaction changed. Refresh the queue before reviewing it again.'
          : 'The review could not be saved. Refresh the queue and try again.');
        clearPreview();
      }
    } finally {
      reviewInFlight.current = false;
      if (mounted.current) setSubmitting(false);
    }
  };

  if (!authorized) return null;

  const content = (
    <div className="space-y-4 p-4">
      <div className="flex items-start justify-between gap-3">
        <div>
          {!collapsible && <h2 className="font-display font-bold text-lg text-navy">Receipt review</h2>}
          <p className="text-sm text-slate-600">Check the uploaded receipt against the payee and amount below. A human receipt check does not confirm bank settlement or move money.</p>
        </div>
        <button type="button" className={buttonClass} disabled={loading || submitting} onClick={() => { setMessage(''); loadQueue(); }}>Refresh</button>
      </div>
      {error && <p role="alert" className="rounded-xl bg-red-50 p-3 text-sm text-red-700">{error}</p>}
      {message && <p role="status" className="rounded-xl bg-emerald-50 p-3 text-sm text-emerald-800">{message}</p>}
      {loading ? <p role="status" className="text-sm text-slate-500">Loading receipts…</p>
        : !error && rows.length === 0 ? <p className="text-sm text-slate-500">No receipts are waiting for manual review.</p> : null}
      {!loading && rows.map((row) => (
        <article key={row.id} className="space-y-3 rounded-xl border border-slate-200 p-4" data-testid={`manual-review-${row.id}`}>
          <div className="flex flex-wrap justify-between gap-2">
            <div className="min-w-0">
              <h3 className="font-semibold text-navy break-words">{row.payee_name_snapshot || 'Payee name not supplied'}</h3>
              <p className="text-xs text-slate-500 break-all">{row.payee_upi_snapshot || 'Payee UPI not supplied'}</p>
            </div>
            <p className="font-mono font-bold text-navy">{money(row.merchant_amount_paise)}</p>
          </div>
          <p className="text-xs text-slate-500">Request created: {submittedAt(row.created_at)} · {row.processing_method === 'manual_review' ? 'Human review requested' : 'Receipt needs review'}</p>
          <button type="button" className={buttonClass} disabled={submitting || preview?.loading} onClick={() => viewReceipt(row)}>Open receipt</button>
          {preview?.id === row.id && (
            <div className="space-y-3">
              {preview.loading && <p role="status" className="text-sm text-slate-500">Opening private receipt…</p>}
              {!sameProof(row, preview.snapshot) && <p role="alert" className="text-sm text-red-700">This receipt changed. Open it again before reviewing.</p>}
              {preview.url && !preview.error && (
                <img src={preview.url} alt="Uploaded payment receipt for manual review" className="max-h-[32rem] max-w-full rounded-lg border object-contain"
                  onLoad={() => setPreview((current) => current?.id === row.id && current.url === preview.url ? { ...current, viewed: true } : current)}
                  onError={() => { setPreview((current) => current?.id === row.id && current.url === preview.url ? { ...current, viewed: false, error: true } : current); setError('This receipt image could not be displayed. Reopen it before reviewing.'); }} />
              )}
              {preview.viewed && !preview.error && sameProof(row, preview.snapshot) && (
                <>
                  <label className="flex items-start gap-2 text-sm text-slate-600">
                    <input type="checkbox" checked={checked} disabled={submitting} onChange={(event) => setChecked(event.target.checked)} className="mt-1" />
                    I checked the receipt image against this payee and amount.
                  </label>
                  <div className="flex flex-wrap gap-2">
                    <button type="button" disabled={!checked || submitting || loading} className={`${buttonClass} bg-navy text-white`} onClick={() => reviewReceipt(row, 'reviewed')}>{submitting ? 'Saving…' : 'Mark receipt checked'}</button>
                    <button type="button" disabled={submitting || loading} className={`${buttonClass} text-red-700`} onClick={() => reviewReceipt(row, 'rejected')}>Reject · request new receipt</button>
                    <button type="button" disabled={submitting} className={buttonClass} onClick={clearPreview}>Close receipt</button>
                  </div>
                </>
              )}
            </div>
          )}
        </article>
      ))}
    </div>
  );

  return collapsible ? (
    <details className="rounded-2xl border border-slate-200 bg-white" onToggle={(event) => setOpen(event.currentTarget.open)} data-testid="manual-receipt-review">
      <summary className="cursor-pointer p-4 font-display font-bold text-navy">Receipt review</summary>
      {open && content}
    </details>
  ) : <section className="rounded-2xl border border-slate-200 bg-white" data-testid="manual-receipt-review">{content}</section>;
}
