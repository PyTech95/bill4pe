import React, { useEffect, useMemo, useState, useRef } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { motion } from 'framer-motion';
import {
  MapPin, Plus, Trash2, ArrowRight, Camera, Loader2, Building2,
  Sparkles, X, RefreshCw, Mic, Square, StickyNote, Star, BookmarkPlus,
} from 'lucide-react';
import { Input } from '@/components/ui/input';
import { AmountInput } from '@/components/AmountInput';
import { Textarea } from '@/components/ui/textarea';
import { Button } from '@/components/ui/button';
import {
  Select, SelectContent, SelectItem, SelectTrigger, SelectValue,
} from '@/components/ui/select';
import { toast } from 'sonner';
import { catByKey } from '@/lib/categories';
import api from '@/lib/api';
import { requestAiConsent, requestLocationLookupConsent, isLocationLookupAllowed } from '@/lib/privacyConsent';
import { getCurrentGeo, isNative, pickNativeImage } from '@/lib/native';

const emptyItem = () => ({ name: '', quantity: 1, unit_price: '' });

// Per-category item placeholder for the manual items table
const ITEM_PLACEHOLDER = {
  food:       'e.g. Roti',
  grocery:    'e.g. Atta 5kg',
  pantry:     'e.g. Nescafé 50g',
  stationery: 'e.g. A4 sheets 500',
  gift:       'e.g. Chocolate Hamper',
  flower:     'e.g. Rose Bouquet',
  cleaning:   'e.g. Surf Excel 1kg',
  hotel:      'e.g. Room charges',
  other:      'e.g. Item name',
};

// Per-category AI hero copy (action + items detected)
const AI_COPY = {
  food:       { title: (s,c) => `Snap your ${(s || c.label).toLowerCase()} photo`, items: 'Dal, Roti, Sabji, Rice', cta: 'food photo' },
  grocery:    { title: () => 'Snap your grocery haul',           items: 'Atta, Rice, Dal, Oil, Spices, Sugar', cta: 'grocery items' },
  pantry:     { title: () => 'Snap the pantry shelf',            items: 'Tea, Coffee, Biscuits, Snacks, Bottled water', cta: 'pantry items' },
  stationery: { title: () => 'Snap the office supplies',         items: 'Pens, Notebooks, A4 sheets, Markers, Files', cta: 'stationery' },
  gift:       { title: () => 'Snap the gift items',              items: 'Chocolates, Hamper boxes, Wrapping, Cards', cta: 'gift items' },
  flower:     { title: () => 'Snap the bouquet / arrangement',   items: 'Roses, Lilies, Carnations, Decor', cta: 'flower items' },
  cleaning:   { title: () => 'Snap the cleaning supplies',       items: 'Surf Excel, Lizol, Phenyl, Wipes', cta: 'cleaning items' },
  other:      { title: (s,c) => `Snap the ${(s || c.label).toLowerCase()} items`, items: 'all visible products with quantity & price', cta: 'items' },
};

// Auto-pick food meal based on current hour.
// 5–11 → Breakfast, 11–16 → Lunch, 16–20 → Snacks, else → Dinner.
const foodMealByHour = (h) => {
  if (h >= 5 && h < 11) return 'Breakfast';
  if (h >= 11 && h < 16) return 'Lunch';
  if (h >= 16 && h < 20) return 'Snacks';
  return 'Dinner';
};

const defaultServiceFor = (cat) => {
  if (cat?.key === 'food') {
    const meal = foodMealByHour(new Date().getHours());
    return (cat.sub || []).includes(meal) ? meal : cat.sub?.[0] || '';
  }
  return cat?.sub?.[0] || '';
};

export default function SubCategory() {
  const { cat } = useParams();
  const nav = useNavigate();
  const c = catByKey(cat);
  const Icon = c?.icon || Building2;

  const [serviceType, setServiceType] = useState(defaultServiceFor(c));
  const [items, setItems] = useState([emptyItem()]);
  const [notes, setNotes] = useState('');
  const [geo, setGeo] = useState({ lat: null, lng: null, status: 'idle' });
  const [aiOpen, setAiOpen] = useState(false);
  const [aiScanning, setAiScanning] = useState(false);
  const [preview, setPreview] = useState(null);

  // Notes voice recording
  const [recording, setRecording] = useState(false);
  const [transcribing, setTranscribing] = useState(false);
  const recorderRef = useRef(null);
  const recChunksRef = useRef([]);
  const recStreamRef = useRef(null);

  const fileRef = useRef(null);

  // Quick Re-stock favourites (only for pantry / grocery)
  const FAV_ENABLED = cat === 'pantry' || cat === 'grocery';
  const [favs, setFavs] = useState([]);
  const [favsLoaded, setFavsLoaded] = useState(false);

  useEffect(() => {
    if (!FAV_ENABLED) return;
    let active = true;
    (async () => {
      try {
        const { data } = await api.get(`/favourites?category=${encodeURIComponent(cat)}`);
        if (active) setFavs(data?.items || []);
      } catch { /* ignore */ }
      finally { if (active) setFavsLoaded(true); }
    })();
    return () => { active = false; };
  }, [cat, FAV_ENABLED]);

  // Add a favourite into the items table (qty default 1)
  const addFavToItems = (fav) => {
    setItems((arr) => {
      // If first row is empty, replace it; otherwise append
      const firstEmpty = arr.length === 1 && !arr[0].name && Number(arr[0].quantity) === 1 && Number(arr[0].unit_price) === 0;
      const next = { name: fav.name, quantity: 1, unit_price: Number(fav.unit_price || 0) };
      return firstEmpty ? [next] : [...arr, next];
    });
    toast.success(`Added ${fav.name}`);
  };

  const removeFav = async (name) => {
    try {
      const { data } = await api.delete(`/favourites?category=${encodeURIComponent(cat)}&name=${encodeURIComponent(name)}`);
      setFavs(data?.items || []);
      toast.success('Removed from favourites');
    } catch (err) {
      toast.error(err?.response?.data?.detail || 'Failed to remove');
    }
  };

  // Save current items list to favourites
  const saveCurrentToFavs = async () => {
    const clean = items
      .filter((i) => i.name?.trim())
      .map((i) => ({ name: i.name.trim(), unit_price: Number(i.unit_price) || 0 }));
    if (!clean.length) { toast.error('No items to save'); return; }
    try {
      const { data } = await api.post('/favourites', { category: cat, items: clean });
      setFavs(data?.items || []);
      toast.success(`Saved ${clean.length} to Quick Re-stock`);
    } catch (err) {
      toast.error(err?.response?.data?.detail || 'Failed to save');
    }
  };

  // Location is collected only after an explicit action and permission.
  const captureLocation = async () => {
    try {
      if (!await requestLocationLookupConsent({ purpose: 'Optional current location for this expense.' })) {
        toast.info('Location sharing is off. You can type the route or address manually.');
        return;
      }
    } catch (error) { toast.error(error.userMessage || error.message); return; }

    setGeo((g) => ({ ...g, status: 'loading' }));
    const p = await getCurrentGeo({ timeout: 10000, maximumAge: 30000 });
    if (!isLocationLookupAllowed()) { setGeo({ lat: null, lng: null, status: 'idle' }); return; }
    if (p) setGeo({ lat: p.lat, lng: p.lng, status: 'ok' });
    else setGeo({ lat: null, lng: null, status: 'denied' });
  };


  // Items helpers
  const updateItem = (idx, patch) =>
    setItems((arr) => arr.map((it, i) => (i === idx ? { ...it, ...patch } : it)));
  const removeItem = (idx) =>
    setItems((arr) => arr.length === 1 ? [emptyItem()] : arr.filter((_, i) => i !== idx));
  const addItem = () => setItems((arr) => [...arr, emptyItem()]);

  const total = useMemo(
    () => items.reduce((s, i) => s + Number(i.quantity || 0) * Number(i.unit_price || 0), 0),
    [items]
  );

  // AI scan
  const processAiFile = async (file) => {
    if (!file) return;
    try {
      if (!await requestAiConsent({ purpose: 'Optional expense item detection from your selected image.' })) {
        toast.info('AI sharing is off. Please enter the items manually.');
        return;
      }
    } catch (error) { toast.error(error.userMessage || error.message); return; }

    setPreview(URL.createObjectURL(file));
    setAiScanning(true);
    setAiOpen(true);
    try {
      const fd = new FormData();
      fd.append('file', file);
      const { data } = await api.post(`/ai/detect-items?category=${encodeURIComponent(cat)}`, fd, {
        headers: { 'Content-Type': 'multipart/form-data' },
      });
      const detected = data?.items || [];
      if (!detected.length) {
        toast.warning('Could not detect items — please enter manually');
      } else {
        setItems(detected);
        toast.success(`${detected.length} items detected`);
      }
    } catch (err) {
      toast.error(err?.response?.data?.detail || 'AI detection failed');
    } finally {
      setAiScanning(false);
      setTimeout(() => setAiOpen(false), 700);
    }
  };

  const openAiCamera = async () => {
    if (isNative()) {
      try {
        const file = await pickNativeImage({ cameraOnly: true });
        if (file) await processAiFile(file);
      } catch (err) {
        if (!String(err?.message || err).toLowerCase().includes('cancel')) toast.error('Could not open camera');
      }
      return;
    }
    fileRef.current?.click();
  };

  const onAiFile = async (e) => {
    const file = e.target.files?.[0];
    if (file) await processAiFile(file);
    if (fileRef.current) fileRef.current.value = '';
  };

  const proceed = () => {
    const cleaned = items
      .filter((i) => i.name?.trim() && Number(i.quantity) > 0)
      .map((i) => ({
        name: i.name.trim(),
        quantity: Number(i.quantity),
        unit_price: Number(i.unit_price) || 0,
      }));
    if (!cleaned.length) { toast.error('Add at least one item'); return; }
    if (total <= 0) { toast.error('Total must be > 0'); return; }

    sessionStorage.setItem('bill4pe_draft', JSON.stringify({
      category: cat,
      sub_category: serviceType,
      items: cleaned,
      notes: notes?.trim() || '',
      prefill_geo: isLocationLookupAllowed() && geo.status === 'ok' ? { lat: geo.lat, lng: geo.lng } : null,
    }));
    nav('/app/pay');
  };

  // -------- Notes voice recording --------
  const startNotesRec = async () => {
    try {
      if (!await requestAiConsent({ purpose: 'Optional voice transcription for your expense notes.' })) {
        toast.info('Voice AI is off. You can type notes manually.');
        return;
      }
    } catch (error) { toast.error(error.userMessage || error.message); return; }

    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === 'undefined') {
      toast.error('Voice recording not supported');
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      recStreamRef.current = stream;
      const mime = MediaRecorder.isTypeSupported('audio/webm;codecs=opus')
        ? 'audio/webm;codecs=opus'
        : (MediaRecorder.isTypeSupported('audio/webm') ? 'audio/webm' : '');
      const rec = mime ? new MediaRecorder(stream, { mimeType: mime }) : new MediaRecorder(stream);
      recorderRef.current = rec;
      recChunksRef.current = [];
      rec.ondataavailable = (e) => { if (e.data?.size) recChunksRef.current.push(e.data); };
      rec.onstop = onNotesRecStop;
      rec.start();
      setRecording(true);
    } catch {
      toast.error('Microphone permission denied');
    }
  };

  const stopNotesRec = () => {
    try { recorderRef.current?.stop(); } catch { /* */ }
  };

  const onNotesRecStop = async () => {
    setRecording(false);
    try { recStreamRef.current?.getTracks().forEach((t) => t.stop()); } catch { /* */ }
    recStreamRef.current = null;
    const chunks = recChunksRef.current;
    recChunksRef.current = [];
    if (!chunks.length) return;
    setTranscribing(true);
    try {
      const blob = new Blob(chunks, { type: chunks[0]?.type || 'audio/webm' });
      const fd = new FormData();
      fd.append('file', blob, 'note.webm');
      const { data } = await api.post('/voice/expense', fd, {
        headers: { 'Content-Type': 'multipart/form-data' },
      });
      const txt = (data?.transcript || '').trim();
      if (txt) {
        setNotes((n) => (n ? `${n} ${txt}` : txt));
        toast.success('Note transcribed');
      } else {
        toast.warning('Could not hear anything');
      }
    } catch (err) {
      toast.error(err?.response?.data?.detail || 'Transcription failed');
    } finally {
      setTranscribing(false);
    }
  };

  if (!c) return <div>Unknown category.</div>;

  return (
    <div className="pb-32 space-y-5">
      {/* Header */}
      <div className="flex items-center gap-3">
        <div className="w-11 h-11 rounded-2xl bg-navy text-white grid place-items-center">
          <Icon className="w-5 h-5" />
        </div>
        <div>
          <div className="text-[10px] uppercase tracking-[0.3em] text-slate-400 font-bold">Category</div>
          <h1 className="font-display text-xl font-bold text-navy leading-tight">{c.label}</h1>
        </div>
      </div>

      {/* Service Type Dropdown */}
      <div>
        <label className="text-[10px] uppercase tracking-[0.25em] text-slate-400 font-bold">
          Pick the service
        </label>
        <Select value={serviceType} onValueChange={setServiceType}>
          <SelectTrigger className="mt-2 h-12 rounded-xl border-soft bg-white" data-testid="service-type-trigger">
            <SelectValue placeholder={`${c.label} type`} />
          </SelectTrigger>
          <SelectContent>
            {c.sub.map((s) => (
              <SelectItem key={s} value={s} data-testid={`service-${s}`}>{s}</SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>

      {/* AI Photo Capture — Hero CTA */}
      <motion.button
        initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }}
        whileHover={{ y: -2 }}
        onClick={openAiCamera}
        data-testid="ai-photo-capture-btn"
        className="press-down relative w-full overflow-hidden rounded-3xl bg-navy text-white p-5 text-left group"
      >
        <div
          className="absolute inset-0 opacity-60 pointer-events-none"
          style={{
            background:
              'radial-gradient(circle at 85% 25%, rgba(31,111,235,0.40), transparent 50%),' +
              'radial-gradient(circle at 10% 90%, rgba(212,255,0,0.10), transparent 50%)',
          }}
        />
        <Camera className="absolute -right-4 -bottom-4 w-36 h-36 text-white/[0.06]" strokeWidth={1} />

        <div className="relative">
          <div className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[10px] font-bold uppercase tracking-[0.25em] bg-lime text-navy">
            <Sparkles className="w-3 h-3" /> AI Magic
          </div>

          <div className="mt-4 flex items-start gap-4">
            <div className="w-14 h-14 rounded-2xl bg-lime text-navy grid place-items-center shrink-0 shadow-lg shadow-lime/20 pulse-brand">
              <Camera className="w-7 h-7" strokeWidth={1.8} />
            </div>
            <div className="flex-1 min-w-0">
              <div className="font-display text-xl font-bold leading-tight">
                {(AI_COPY[cat] || AI_COPY.other).title(serviceType, c)}
              </div>
              <div className="text-xs text-white/60 mt-1.5 leading-relaxed">
                AI detects <span className="text-lime font-semibold">{(AI_COPY[cat] || AI_COPY.other).items}</span> & estimates
                quantities + prices — bill auto-fills in seconds.
              </div>
            </div>
          </div>

          <div className="mt-4 flex items-center gap-2">
            <div className="flex-1 inline-flex items-center justify-center gap-2 h-11 bg-brand hover:bg-[#1858CC] rounded-full text-white font-semibold text-sm transition-colors">
              <Camera className="w-4 h-4" /> Capture {(AI_COPY[cat] || AI_COPY.other).cta}
            </div>
          </div>

          <div className="mt-3 text-[10px] text-white/40 text-center">
            or fill items manually below ↓
          </div>
        </div>
      </motion.button>

      {/* Quick Re-stock favourites (pantry / grocery only) */}
      {FAV_ENABLED && favsLoaded && favs.length > 0 && (
        <div data-testid="quick-restock-section">
          <div className="flex items-center justify-between mb-2">
            <label className="text-[10px] uppercase tracking-[0.25em] text-slate-400 font-bold inline-flex items-center gap-1.5">
              <Star className="w-3 h-3 text-lime fill-lime" /> Quick Re-stock
            </label>
            <span className="text-[10px] text-slate-400">tap to add</span>
          </div>
          <div className="flex flex-wrap gap-2">
            {favs.map((f) => (
              <div
                key={f.name}
                data-testid={`fav-chip-${f.name}`}
                className="press-down group inline-flex items-center gap-1.5 pl-3 pr-1.5 py-1.5 rounded-full bg-white border border-soft hover:border-navy/30 hover:shadow-sm transition"
              >
                <button
                  type="button"
                  onClick={() => addFavToItems(f)}
                  className="inline-flex items-center gap-1.5 text-xs font-semibold text-navy"
                  data-testid={`fav-add-${f.name}`}
                >
                  <Plus className="w-3 h-3" />
                  <span className="truncate max-w-[140px]">{f.name}</span>
                  {f.unit_price > 0 && (
                    <span className="font-mono text-[10px] text-slate-500">₹{Number(f.unit_price).toFixed(0)}</span>
                  )}
                </button>
                <button
                  type="button"
                  onClick={() => removeFav(f.name)}
                  className="p-1 rounded-full text-slate-300 hover:text-red-500"
                  data-testid={`fav-remove-${f.name}`}
                  aria-label={`Remove ${f.name} from favourites`}
                >
                  <X className="w-3 h-3" />
                </button>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Items table */}
      <div>
        <div className="flex items-center justify-between mb-2">
          <label className="text-[10px] uppercase tracking-[0.25em] text-slate-400 font-bold">Items (manual)</label>
          <div className="flex items-center gap-2">
            {FAV_ENABLED && (
              <button
                onClick={saveCurrentToFavs}
                data-testid="save-to-favs-btn"
                className="press-down inline-flex items-center gap-1 text-[10px] font-bold uppercase tracking-wider bg-navy text-lime px-2 py-1 rounded-full"
              >
                <BookmarkPlus className="w-3 h-3" /> Save
              </button>
            )}
            <button
              onClick={openAiCamera}
              data-testid="ai-scan-btn"
              className="press-down inline-flex items-center gap-1 text-[10px] font-bold uppercase tracking-wider bg-lime text-navy px-2 py-1 rounded-full"
            >
              <Sparkles className="w-3 h-3" /> Re-scan
            </button>
          </div>
        </div>

        <div className="flat-card overflow-hidden">
          {/* table header */}
          <div className="grid grid-cols-12 gap-2 px-3 py-2 bg-[#F4F5F7] border-b border-soft text-[10px] uppercase tracking-wider font-bold text-slate-500">
            <div className="col-span-6">Particular</div>
            <div className="col-span-2 text-center">Qty</div>
            <div className="col-span-3 text-right">Amount (₹)</div>
            <div className="col-span-1"></div>
          </div>

          {items.map((it, idx) => (
            <div key={idx} className="grid grid-cols-12 gap-2 px-2 py-2 border-b border-soft last:border-0" data-testid={`item-row-${idx}`}>
              <div className="col-span-6">
                <Input
                  placeholder={ITEM_PLACEHOLDER[cat] || ITEM_PLACEHOLDER.other}
                  value={it.name}
                  onChange={(e) => updateItem(idx, { name: e.target.value })}
                  className="h-9 rounded-md border-soft text-sm"
                  data-testid={`item-name-input-${idx}`}
                />
              </div>
              <div className="col-span-2">
                <Input
                  type="number" min="0" step="1"
                  value={it.quantity}
                  onChange={(e) => updateItem(idx, { quantity: e.target.value })}
                  className="h-9 rounded-md border-soft text-sm font-mono text-center px-1"
                  data-testid={`item-qty-${idx}`}
                />
              </div>
              <div className="col-span-3">
                <AmountInput
                  type="number" min="0" step="0.01"
                  value={it.unit_price}
                  onChange={(e) => updateItem(idx, { unit_price: e.target.value })}
                  className="h-9 rounded-md border-soft text-sm font-mono text-right"
                  data-testid={`item-price-${idx}`}
                />
              </div>
              <div className="col-span-1 flex items-center justify-center">
                <button
                  onClick={() => removeItem(idx)}
                  className="press-down p-1.5 text-slate-300 hover:text-red-500"
                  data-testid={`item-remove-${idx}`}
                >
                  <Trash2 className="w-3.5 h-3.5" />
                </button>
              </div>
            </div>
          ))}

          {/* add row */}
          <button
            onClick={addItem}
            data-testid="add-item-btn"
            className="press-down w-full py-2.5 text-xs font-semibold text-navy hover:bg-slate-50 inline-flex items-center justify-center gap-1.5"
          >
            <Plus className="w-3.5 h-3.5" /> Add item
          </button>

          {/* total */}
          <div className="bg-navy text-white px-3 py-2.5 flex items-center justify-between">
            <span className="text-[10px] uppercase tracking-wider font-bold text-brand">Total</span>
            <span className="font-mono font-bold text-lg" data-testid="bill-total">₹ {total.toFixed(2)}</span>
          </div>
        </div>

        <input
          ref={fileRef} type="file" accept="image/*" capture="environment"
          className="hidden" onChange={onAiFile}
          data-testid="ai-file-input"
        />
      </div>

      {/* Notes (with voice mic) */}
      <div className="flat-card p-4">
        <div className="flex items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <StickyNote className="w-4 h-4 text-navy" />
            <div className="text-[10px] uppercase tracking-[0.25em] text-slate-400 font-bold">
              Notes (optional)
            </div>
          </div>
          {!recording && !transcribing && (
            <button
              type="button"
              onClick={startNotesRec}
              data-testid="notes-mic-btn"
              className="press-down inline-flex items-center gap-1.5 h-9 px-3 rounded-full bg-navy text-lime text-xs font-bold hover:bg-[#152042]"
            >
              <Mic className="w-3.5 h-3.5" /> Speak
            </button>
          )}
          {recording && (
            <button
              type="button"
              onClick={stopNotesRec}
              data-testid="notes-stop-btn"
              className="press-down inline-flex items-center gap-1.5 h-9 px-3 rounded-full bg-red-500 text-white text-xs font-bold animate-pulse"
            >
              <Square className="w-3 h-3 fill-current" /> Stop
            </button>
          )}
          {transcribing && (
            <div className="inline-flex items-center gap-1.5 h-9 px-3 rounded-full bg-brand/10 text-brand text-xs font-bold">
              <Loader2 className="w-3.5 h-3.5 animate-spin" /> Transcribing
            </div>
          )}
        </div>
        <Textarea
          placeholder='Add context (optional) — or tap "Speak" and dictate...'
          value={notes}
          onChange={(e) => setNotes(e.target.value)}
          className="mt-3 rounded-lg border-soft min-h-[72px] text-sm"
          data-testid="notes-textarea"
          maxLength={500}
        />
        <div className="mt-1 text-[10px] text-slate-400 text-right font-mono">
          {notes.length}/500
        </div>
      </div>

      {/* Location */}
      <div className={`flat-card p-4 flex items-center gap-3 ${geo.status === 'denied' ? 'border-red-200 bg-red-50' : geo.status === 'ok' ? 'border-emerald-200' : ''}`}>
        <div className={`w-9 h-9 rounded-lg grid place-items-center shrink-0 ${
          geo.status === 'ok' ? 'bg-emerald-500/10 text-emerald-600' :
          geo.status === 'denied' ? 'bg-red-500/10 text-red-500' :
          'bg-[#0A1128]/5 text-navy'
        }`}>
          <MapPin className="w-4 h-4" />
        </div>
        <div className="flex-1 min-w-0">
          <div className="text-[10px] uppercase tracking-wider text-slate-400 font-bold">
            GPS Location
          </div>
          {geo.status === 'ok' && geo.lat ? (
            <div className="font-mono text-xs text-navy mt-0.5">
              {geo.lat.toFixed(5)}, {geo.lng.toFixed(5)}{' '}
              <span className="text-emerald-600 font-semibold">· captured</span>
            </div>
          ) : geo.status === 'loading' ? (
            <div className="text-xs text-slate-500 mt-0.5 flex items-center gap-1">
              <Loader2 className="w-3 h-3 animate-spin" /> Getting your location...
            </div>
          ) : geo.status === 'denied' ? (
            <div className="text-xs text-red-600 mt-0.5">
              Permission denied. Enable in browser settings.
            </div>
          ) : geo.status === 'unsupported' ? (
            <div className="text-xs text-slate-500 mt-0.5">
              Your browser doesn't support location.
            </div>
          ) : (
            <div className="text-xs text-slate-500 mt-0.5">
              Tap to attach location to bill
            </div>
          )}
        </div>
        {(geo.status === 'denied' || geo.status === 'error' || geo.status === 'idle') && (
          <button
            onClick={captureLocation}
            data-testid="enable-gps-btn"
            className="press-down h-9 px-3 rounded-full bg-brand text-white text-xs font-semibold hover:bg-[#1858CC]"
          >
            Use current location
          </button>
        )}
        {geo.status === 'ok' && (
          <button
            onClick={captureLocation}
            data-testid="refresh-gps-btn"
            className="press-down h-9 w-9 grid place-items-center rounded-full border border-soft hover:border-navy"
            title="Use current location" aria-label="Use current location"
          >
            <RefreshCw className="w-3.5 h-3.5 text-slate-500" />
          </button>
        )}
      </div>

      {/* Sticky pay-now bar */}
      <div className="fixed bottom-14 left-0 right-0 z-20 backdrop-blur-xl bg-white/95 border-t border-soft">
        <div className="max-w-screen-sm mx-auto px-4 py-3 flex items-center justify-between gap-3">
          <div>
            <div className="text-[10px] uppercase tracking-[0.25em] text-slate-400 font-bold">Total</div>
            <div className="font-mono text-xl font-bold text-navy" data-testid="bottom-bar-total">₹ {total.toFixed(2)}</div>
          </div>
          <Button
            onClick={proceed} disabled={total <= 0}
            className="press-down h-12 px-6 bg-brand text-white hover:bg-[#1858CC] rounded-full font-semibold"
            data-testid="proceed-to-pay-btn"
          >
            Pay Now <ArrowRight className="w-4 h-4 ml-1" />
          </Button>
        </div>
      </div>

      {/* AI scanning overlay */}
      {aiOpen && (
        <div className="fixed inset-0 z-50 bg-black/80 backdrop-blur-sm grid place-items-center px-6">
          <div className="relative w-full max-w-sm aspect-square rounded-3xl overflow-hidden bg-black">
            {preview && <img src={preview} alt="scan" className="absolute inset-0 w-full h-full object-cover opacity-70" />}
            {aiScanning && <div className="scan-laser" />}
            <button
              onClick={() => { setAiOpen(false); setAiScanning(false); }}
              className="absolute top-3 right-3 w-9 h-9 grid place-items-center bg-white/10 backdrop-blur rounded-full text-white"
              data-testid="close-ai-scan"
            >
              <X className="w-4 h-4" />
            </button>
            <div className="absolute inset-x-0 bottom-0 p-4 bg-gradient-to-t from-black/80 to-transparent text-white">
              <div className="flex items-center gap-2 text-brand text-xs uppercase tracking-wider font-bold">
                {aiScanning && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
                {aiScanning ? 'AI detecting items...' : 'Done'}
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
