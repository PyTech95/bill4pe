import api, { API } from './api';
import { isNative } from './native';
import { publicWebOrigin } from './urls';

const CACHE_FOLDER = 'bill4pe-share';
const CACHE_LIFETIME = 24 * 60 * 60 * 1000;
export const invoiceFilename = (value) => `${String(value || 'BILL4PE-invoice').replace(/[^A-Za-z0-9_-]/g, '_')}.pdf`;
export const isShareCancelled = (error) => error?.name === 'AbortError' || /cancel|dismiss/i.test(error?.message || '');

const base64 = (blob) => new Promise((resolve, reject) => {
  const reader = new FileReader();
  reader.onerror = () => reject(reader.error || new Error('Could not prepare the invoice'));
  reader.onload = () => resolve(String(reader.result).split(',')[1]);
  reader.readAsDataURL(blob);
});

export async function fetchInvoicePdf(expenseId) {
  const { data } = await api.get(`/bills/${encodeURIComponent(expenseId)}/pdf`, { responseType: 'blob' });
  const header = await new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = reject;
    reader.onload = () => resolve(reader.result);
    reader.readAsText(data.slice(0, 5));
  });
  if (header !== '%PDF-') throw new Error('The server did not return a PDF. Please retry.');
  return new Blob([data], { type: 'application/pdf' });
}

export function canShareInvoicePdf(blob, filename) {
  if (isNative()) return true;
  try { return !!navigator.share && !!navigator.canShare?.({ files: [new File([blob], filename, { type: 'application/pdf' })] }); }
  catch (_) { return false; }
}

async function pruneShareCache(Filesystem, Directory) {
  try {
    const { files } = await Filesystem.readdir({ path: CACHE_FOLDER, directory: Directory.Cache });
    const ordered = [...files].sort((a, b) => Number(b.mtime || b.ctime || 0) - Number(a.mtime || a.ctime || 0));
    await Promise.all(ordered.filter((file, index) => index >= 20 || Date.now() - Number(file.mtime || file.ctime || 0) > CACHE_LIFETIME)
      .map((file) => Filesystem.deleteFile({ path: `${CACHE_FOLDER}/${file.name}`, directory: Directory.Cache }).catch(() => {})));
  } catch (_) { /* The first share has no cache directory yet. */ }
}

export async function clearSharedInvoiceCache() {
  if (!isNative()) return;
  try {
    const { Filesystem, Directory } = await import('@capacitor/filesystem');
    await Filesystem.rmdir({ path: CACHE_FOLDER, directory: Directory.Cache, recursive: true });
  } catch (_) { /* Missing/already-removed temporary files need no action. */ }
}

// The browser branch must call navigator.share before its first await so the
// original button activation remains valid in Safari. Callers preload the blob.
export async function shareInvoicePdf(blob, filename, target = 'share') {
  const title = `Bill4Pe self invoice ${filename.replace(/\.pdf$/, '')}`;
  if (!isNative()) return navigator.share({ title, files: [new File([blob], filename, { type: 'application/pdf' })] });
  const [{ Filesystem, Directory }, { Share }] = await Promise.all([
    import('@capacitor/filesystem'), import('@capacitor/share'),
  ]);
  await pruneShareCache(Filesystem, Directory);
  const safeName = filename.replace(/[^A-Za-z0-9_.-]/g, '_');
  const { uri } = await Filesystem.writeFile({
    path: `${CACHE_FOLDER}/${Date.now()}-${safeName}`,
    data: await base64(blob), directory: Directory.Cache, recursive: true,
  });
  // Do not delete immediately after Share resolves: recipients may still be
  // reading the file. Subsequent shares prune old files and bound cache count.
  await Share.share({ title, files: [uri], dialogTitle: target === 'whatsapp'
    ? 'Choose WhatsApp to share your invoice' : target === 'email'
      ? 'Choose your email app to share your invoice' : 'Share invoice PDF' });
}

export async function createInvoiceLink(expenseId) {
  const { data } = await api.post(`/bills/${encodeURIComponent(expenseId)}/share`);
  if (!/^\/bills\/shared\/[A-Za-z0-9_-]{43}\/pdf$/.test(data?.path || '')
      || !Number.isFinite(Date.parse(data?.expires_at)) || Date.parse(data.expires_at) <= Date.now()) {
    throw new Error('The invoice link could not be prepared. Please retry.');
  }
  return { url: new URL(`${API}${data.path}`, publicWebOrigin()).href, expiresAt: data.expires_at };
}
