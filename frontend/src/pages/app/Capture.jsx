import React, { useRef, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { Camera, PenLine, Loader2, ImagePlus } from 'lucide-react';
import { toast } from 'sonner';
import { motion } from 'framer-motion';
import api from '@/lib/api';
import { requestAiConsent } from '@/lib/privacyConsent';
import { catByKey } from '@/lib/categories';
import { isNative, pickNativeImage } from '@/lib/native';

export default function Capture() {
  const { cat, sub } = useParams();
  const nav = useNavigate();
  const c = catByKey(cat);
  const fileRef = useRef(null);
  const [scanning, setScanning] = useState(false);
  const [preview, setPreview] = useState(null);

  const processFile = async (file) => {
    if (!file) return;
    try {
      if (!await requestAiConsent({ purpose: 'Optional AI extraction from your selected image.' })) {
        toast.info('AI sharing is off. Please use manual expense entry.');
        return;
      }
    } catch (error) { toast.error(error.userMessage || error.message); return; }

    if (!/^image\/(jpeg|jpg|png|webp)$/i.test(file.type || '')) { toast.error('Use a JPG, PNG or WEBP photo'); return; }
    if (file.size > 10 * 1024 * 1024) { toast.error('Photo is too large. Please use an image under 10 MB.'); return; }
    setPreview(URL.createObjectURL(file));
    setScanning(true);
    try {
      const fd = new FormData();
      fd.append('file', file);
      const { data } = await api.post(`/ai/detect-items?category=${encodeURIComponent(cat)}`, fd, {
        headers: { 'Content-Type': 'multipart/form-data' },
      });
      const items = data?.items || [];
      if (!items.length) {
        toast.warning('No product could be identified. Try a clearer, closer photo or use manual entry.');
        setScanning(false);
        return;
      }
      sessionStorage.setItem('bill4pe_draft', JSON.stringify({
        category: cat, sub_category: sub, items,
      }));
      const needsPrice = items.some((i) => Number(i.unit_price || 0) <= 0);
      toast.success(needsPrice ? 'Product identified — please check/add the price.' : 'Product identified successfully');
      nav('/app/editor');
    } catch (err) {
      toast.error(err?.response?.data?.detail || 'AI detection failed');
      setScanning(false);
    }
  };

  const openCamera = async () => {
    if (isNative()) {
      try {
        const file = await pickNativeImage({ cameraOnly: true });
        if (file) await processFile(file);
      } catch (err) {
        if (!String(err?.message || err).toLowerCase().includes('cancel')) toast.error('Could not open camera');
      }
      return;
    }
    fileRef.current?.click();
  };

  const onFile = async (e) => {
    const file = e.target.files?.[0];
    if (file) await processFile(file);
    if (fileRef.current) fileRef.current.value = '';
  };

  const goManual = () => {
    sessionStorage.setItem('bill4pe_draft', JSON.stringify({
      category: cat, sub_category: sub, items: [{ name: '', quantity: 1, unit_price: 0 }],
    }));
    nav('/app/editor');
  };

  return (
    <div className="space-y-5">
      <div>
        <div className="text-xs uppercase tracking-[0.25em] text-slate-400 font-semibold">
          {c?.label} / {sub}
        </div>
        <h1 className="font-display text-2xl font-bold text-navy mt-1">Add your expense</h1>
      </div>

      {scanning && preview && (
        <div className="relative aspect-square rounded-2xl overflow-hidden bg-black">
          <img src={preview} alt="captured" className="absolute inset-0 w-full h-full object-cover opacity-70" />
          <div className="scan-laser" />
          <div className="absolute inset-x-0 bottom-0 p-4 bg-gradient-to-t from-black/80 to-transparent">
            <div className="flex items-center gap-2 text-lime">
              <Loader2 className="w-4 h-4 animate-spin" />
              <span className="text-xs uppercase tracking-wider font-semibold">AI is detecting items...</span>
            </div>
          </div>
        </div>
      )}

      {!scanning && (
        <motion.div
          initial="hidden" animate="show"
          variants={{ show: { transition: { staggerChildren: 0.06 } } }}
          className="space-y-3"
        >
          <motion.button
            variants={{ hidden: { opacity: 0, y: 10 }, show: { opacity: 1, y: 0 } }}
            onClick={openCamera}
            data-testid="capture-take-image-btn"
            className="press-down w-full flat-card p-5 text-left hover:border-navy flex items-center gap-4"
          >
            <div className="w-12 h-12 rounded-xl bg-brand text-white grid place-items-center">
              <Camera className="w-6 h-6" />
            </div>
            <div className="flex-1">
              <div className="font-display font-bold text-navy">Take {c?.label} Image</div>
              <div className="text-xs text-slate-500 mt-0.5">AI auto-detects items, quantity & price</div>
            </div>
            <ImagePlus className="w-5 h-5 text-slate-300" />
          </motion.button>

          <motion.button
            variants={{ hidden: { opacity: 0, y: 10 }, show: { opacity: 1, y: 0 } }}
            onClick={goManual}
            data-testid="capture-manual-btn"
            className="press-down w-full flat-card p-5 text-left hover:border-navy flex items-center gap-4"
          >
            <div className="w-12 h-12 rounded-xl bg-navy text-white grid place-items-center">
              <PenLine className="w-6 h-6" />
            </div>
            <div className="flex-1">
              <div className="font-display font-bold text-navy">Manual Entry</div>
              <div className="text-xs text-slate-500 mt-0.5">Type items; AI suggestions are optional</div>
            </div>
          </motion.button>
        </motion.div>
      )}

      <input
        ref={fileRef} type="file" accept="image/*" capture="environment"
        className="hidden" onChange={onFile} data-testid="capture-file-input"
      />
    </div>
  );
}
