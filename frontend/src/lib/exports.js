import api from './api';
import { isNative } from './native';

export async function downloadExport(endpoint, filename) {
  if (!/^\/(?:reports\/[^/?]+\/pdf|expenses\/export\.csv(?:\?|$))/.test(endpoint)) throw new Error('Invalid export');
  const { data } = await api.get(endpoint, { responseType: 'blob' });
  if (!data?.size) throw new Error('The exported file is empty');
  const safeName = String(filename).replace(/[^a-zA-Z0-9_.-]/g, '_');
  if (isNative()) {
    const { Filesystem, Directory } = await import('@capacitor/filesystem');
    const encoded = await new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result).split(',')[1]);
      reader.onerror = () => reject(new Error('Could not read the exported file'));
      reader.readAsDataURL(data);
    });
    await Filesystem.writeFile({ path: 'BILL4PE/' + safeName, directory: Directory.Documents, data: encoded, recursive: true });
    return;
  }
  const url = URL.createObjectURL(data);
  const link = document.createElement('a');
  link.href = url;
  link.download = safeName;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 60000);
}

